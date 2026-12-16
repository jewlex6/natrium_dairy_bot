"""Run with python -m tools.ai_eval from the checkout root."""

import argparse
import asyncio
import hashlib
import inspect
import json
import math
import statistics
import time
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from unittest.mock import patch

import aiohttp
from pydantic import SecretStr

from natrium.config import Settings
from natrium.services import diary_ai

from . import _baseline
from .fixtures import YOGURT, Case, make_cases
from .provider import Provider


def input_manifest(case: Case) -> dict:
    return {
        "text": case.text,
        "photo_sha256": [hashlib.sha256(photo).hexdigest() for photo in case.photos],
        "voice_sha256": hashlib.sha256(case.voice).hexdigest() if case.voice else None,
        "expected": [asdict(portion) for portion in case.expected],
    }


def score(case: Case, items: list[dict]) -> dict:
    expected = Counter(portion.name for portion in case.expected)
    observed = Counter(item["name"] for item in items)
    result = {
        "missing": sum((expected - observed).values()),
        "duplicates": sum(max(0, count - max(1, expected[name])) for name, count in observed.items()),
        "unexpected": sum(count for name, count in observed.items() if name not in expected),
        "observed": dict(observed),
    }
    if case.name == "label":
        result["label_matches"] = len(items) == 1 and (
            items[0]["name"] == YOGURT.name
            and math.isclose(items[0]["grams"], YOGURT.grams)
            and items[0]["estimated"] == YOGURT.estimated
            and all(
                math.isclose(items[0]["per100"][key] * YOGURT.grams / 100, getattr(YOGURT, key))
                for key in ("kcal", "protein", "fat", "carbs")
            )
        )
    return result


async def measure(analyze, settings: Settings, case: Case, policy: str) -> dict:
    common = {"text": case.text, "voice": case.voice}
    if policy == "after" and len(case.photos) > 1:
        requests = [dict(common, photos=case.photos)]
    elif policy == "before_split":
        requests = [dict(common, photo=case.photos[0])]
        requests.extend({"photo": photo} for photo in case.photos[1:])
    else:
        requests = [dict(common, photo=next(iter(case.photos), None))]

    provider = Provider()
    items = []
    errors = []
    with patch.object(aiohttp.ClientSession, "_request", provider.request):
        start = time.perf_counter_ns()
        for request in requests:
            try:
                result = await analyze(settings, **request)
            except (ValueError, RuntimeError) as exc:
                errors.append(f"{type(exc).__name__}: {exc}")
            else:
                items.extend(result["items"])
        elapsed = time.perf_counter_ns() - start

    return {
        **score(case, items),
        "analyze_calls": len(requests),
        "provider_calls": dict(provider.calls),
        "paid_calls": 0,
        "request_body_bytes": provider.request_body_bytes,
        "photos_sent": provider.photo_count,
        "photo_bytes_sent": provider.photo_bytes,
        "voice_bytes_sent": provider.voice_bytes,
        "photos_withheld_by_policy": len(case.photos) - 1 if policy == "before" and case.photos else 0,
        "errors": errors,
        "latency_ms": elapsed / 1_000_000,
    }


async def run(policies, repeats: int) -> dict:
    cases = make_cases()
    settings = Settings.model_construct(
        openai_api_key=SecretStr("offline-ai-eval"),
        openai_model="offline-recognition",
        openai_transcribe_model="offline-transcription",
    )
    report = {"fixtures": {case.name: input_manifest(case) for case in cases}, "runs": {}}
    for policy, module in policies:
        results = {}
        for case in cases:
            if policy == "before_split" and len(case.photos) < 2:
                continue
            timings = []
            samples = []
            for _ in range(repeats):
                sample = await measure(module.analyze, settings, case, policy)
                timings.append(sample.pop("latency_ms"))
                samples.append(sample)
            if any(sample != samples[0] for sample in samples[1:]):
                raise RuntimeError(f"Inconsistent observations for {policy}/{case.name}")
            results[case.name] = {
                **samples[0],
                "latency_ms_median": round(statistics.median(timings), 3),
                "samples": repeats,
            }
        report["runs"][policy] = {
            "analyzer_sha256": hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest(),
            "cases": results,
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("before", "after", "compare"), required=True)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    policies = []
    if args.mode in {"before", "compare"}:
        policies.extend((("before", _baseline), ("before_split", _baseline)))
    if args.mode in {"after", "compare"}:
        if "photos" not in inspect.signature(diary_ai.analyze).parameters:
            parser.error("Current diary_ai.analyze has no photos parameter")
        policies.append(("after", diary_ai))
    print(json.dumps(asyncio.run(run(policies, args.repeats)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
