import json
from pathlib import Path
import shutil

import pytest

from tools import release_package as release


IMAGE = {
    "reference": "natrium-app:pilot-fixture",
    "id": "sha256:" + "a" * 64,
    "platform": "linux/amd64",
}
ROOT = Path(__file__).resolve().parents[1]


def write(root, name, contents="synthetic fixture"):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(contents, encoding="utf-8")


@pytest.fixture
def candidate_inputs(tmp_path):
    source = tmp_path / "source"
    dist = tmp_path / "dist"
    for name in release.REQUIRED_SOURCE:
        target = source / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, target)
    write(source, "natrium/migrations/versions/0001_base.py", 'revision = "0001"\ndown_revision = None')
    write(source, "natrium/migrations/versions/0002_next.py", 'revision: str = "0002"\ndown_revision = "0001"')
    write(source, "docs/pilot/operations.md")
    write(source, "miniapp/src/main.tsx")
    write(dist, "index.html", '<script src="./assets/index-12345678.js"></script>')
    write(dist, "assets/index-12345678.js")
    return source, dist


def test_candidate_is_reproducible_without_git_and_excludes_local_files(tmp_path, candidate_inputs):
    source, dist = candidate_inputs
    for name in (
        ".env", ".env.example", ".git/index", "natrium/.env",
        "natrium/restore.sql", "natrium/config.local.py", "natrium/__pycache__/local.py",
        "miniapp/dist/index.html", "miniapp/node_modules/pkg/package.json",
        "docs/pilot/export.dump", "docs/pilot/.private/notes.md",
        "docs/pilot/backups/notes.md", "development-plan/handoff/local.md",
    ):
        write(source, name)
    first, second = tmp_path / "first", tmp_path / "second"
    release.create(source, dist, first, IMAGE)
    release.create(source, dist, second, IMAGE)
    release.verify(first)
    release.verify(second)
    assert (first / release.MANIFEST).read_bytes() == (second / release.MANIFEST).read_bytes()
    manifest = json.loads((first / release.MANIFEST).read_bytes())
    assert manifest["alembic_head"] == "0002"
    assert manifest["status"] == "local-candidate-not-a-release"
    assert manifest["application_image"] == IMAGE
    assert manifest["application_version"] and manifest["miniapp_version"]
    assert manifest["postgres_image"].startswith("postgres:16.")
    assert set(manifest["sha256"]) == {
        *release.REQUIRED_SOURCE,
        "docs/pilot/operations.md",
        "miniapp/dist/assets/index-12345678.js",
        "miniapp/dist/index.html",
        "miniapp/src/main.tsx",
        "natrium/migrations/versions/0001_base.py",
        "natrium/migrations/versions/0002_next.py",
    }


def test_source_files_includes_admin_assets_and_only_named_licenses(candidate_inputs):
    source, _ = candidate_inputs
    expected = {
        "natrium/admin/static/logo.svg",
        "natrium/admin/static/manrope-latin-wght-normal.woff2",
        "natrium/admin/static/manrope-LICENSE.txt",
        "natrium/admin/static/unbounded-LICENSE.txt",
    }
    for name in expected:
        write(source, name)
    write(source, "natrium/admin/static/notes.txt")

    files = set(release.source_files(source))

    assert expected <= files
    assert "natrium/admin/static/notes.txt" not in files


@pytest.mark.parametrize("mutation", ["change", "delete", "add", "symlink"])
def test_verify_rejects_changed_contents(tmp_path, candidate_inputs, mutation):
    output = tmp_path / "candidate"
    release.create(*candidate_inputs, output, IMAGE)
    path = output / "docs/pilot/operations.md"
    if mutation == "change":
        path.write_text("changed", encoding="utf-8")
    elif mutation == "delete":
        path.unlink()
    elif mutation == "add":
        write(output, ".env")
    else:
        path.unlink()
        path.symlink_to(output / "README.md")
    with pytest.raises(ValueError):
        release.verify(output)


def test_verify_detects_retagged_image(tmp_path, candidate_inputs, monkeypatch):
    output = tmp_path / "candidate"
    release.create(*candidate_inputs, output, IMAGE)
    monkeypatch.setattr(release, "image_identity", lambda ref: {**IMAGE, "reference": ref})
    release.verify(output, check_image=True)
    monkeypatch.setattr(release, "image_identity", lambda ref: {**IMAGE, "id": "sha256:" + "b" * 64})
    with pytest.raises(ValueError, match="local application image differs"):
        release.verify(output, check_image=True)


@pytest.mark.parametrize("name", ["debug.js.map", ".env", "index-old12345.js"])
def test_create_rejects_unclean_dist(tmp_path, candidate_inputs, name):
    source, dist = candidate_inputs
    write(dist, f"assets/{name}")
    output = tmp_path / "candidate"
    with pytest.raises(ValueError):
        release.create(source, dist, output, IMAGE)
    assert not output.exists()


def test_create_requires_pilot_docs_and_refuses_to_overwrite(tmp_path, candidate_inputs):
    source, dist = candidate_inputs
    output = tmp_path / "candidate"
    (source / "docs/pilot/operations.md").unlink()
    with pytest.raises(ValueError, match="docs/pilot"):
        release.create(source, dist, output, IMAGE)
    write(output, "marker")
    with pytest.raises(ValueError, match="output already exists"):
        release.create(source, dist, output, IMAGE)
    assert (output / "marker").is_file()
