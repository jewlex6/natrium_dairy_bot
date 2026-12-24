"""Build and verify a local pilot candidate using only the Python standard library."""

import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib


REQUIRED_SOURCE = (
    ".dockerignore",
    "Dockerfile",
    "README.md",
    "alembic.ini",
    "development-plan/RUNBOOK.md",
    "docker-compose.demo.yml",
    "docker-compose.yml",
    "miniapp/index.html",
    "miniapp/package-lock.json",
    "miniapp/package.json",
    "miniapp/tsconfig.json",
    "miniapp/vite.config.ts",
    "pyproject.toml",
    "requirements.lock",
    "tools/release_package.py",
)
SOURCE_TREES = {
    "natrium": {".py"},
    "natrium/admin/templates": {".html"},
    "natrium/admin/static": {".css", ".js", ".svg", ".woff2"},
    "natrium/assets/fonts": {".ttf", ".txt"},
    "natrium/migrations": {".mako"},
    "miniapp/src": {".ts", ".tsx", ".css", ".svg", ".webp", ".woff"},
    "docs/pilot": {".md"},
}
IGNORED_DIRS = {
    "__pycache__", "node_modules", "dist", "build", "backups", "dumps",
    "secrets", "logs", "tmp",
}
SAFE_COMPONENT = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*")
ASSET = re.compile(r"[a-zA-Z0-9_.-]+-[a-zA-Z0-9_-]{8,}\.(?:js|css|woff2?|webp|png|svg)")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
MANIFEST = "manifest.json"
STATIC = "miniapp/dist"
STATUS = "local-candidate-not-a-release"


def regular_file(root, relative):
    path = root
    for component in Path(relative).parts:
        path = path / component
        if path.is_symlink():
            raise ValueError(f"symlink is forbidden: {relative}")
    if not path.is_file():
        raise ValueError(f"required regular file missing: {relative}")
    return path


def source_files(root):
    files = set(REQUIRED_SOURCE)
    for directory, extensions in SOURCE_TREES.items():
        tree = root
        for component in Path(directory).parts:
            tree = tree / component
            if tree.is_symlink():
                raise ValueError(f"symlink is forbidden: {directory}")
        for path in tree.rglob("*"):
            parts = path.relative_to(tree).parts
            if any(part in IGNORED_DIRS or not SAFE_COMPONENT.fullmatch(part) for part in parts):
                continue
            if path.name.endswith(".local.py"):
                continue
            is_admin_font_license = directory == "natrium/admin/static" and parts in {
                ("manrope-LICENSE.txt",), ("unbounded-LICENSE.txt",),
            }
            if (path.suffix in extensions or is_admin_font_license) and (path.is_file() or path.is_symlink()):
                files.add(path.relative_to(root).as_posix())
    if not any(name.startswith("docs/pilot/") for name in files):
        raise ValueError("docs/pilot must contain pilot instructions in Markdown")
    return sorted(files)


def static_files(dist):
    if dist.is_symlink() or not dist.is_dir():
        raise ValueError("dist must be a real directory")
    if {path.name for path in dist.iterdir()} != {"index.html", "assets"}:
        raise ValueError("expected a clean Vite build with index.html and assets/")
    assets = dist / "assets"
    if assets.is_symlink() or not assets.is_dir():
        raise ValueError("dist assets must be a real directory")
    names = sorted(path.name for path in assets.iterdir())
    if not names or any(not ASSET.fullmatch(name) for name in names):
        raise ValueError("unexpected or missing hashed Vite assets")
    html = regular_file(dist, "index.html").read_text(encoding="utf-8")
    entrypoints = set(re.findall(r'\b(?:src|href)="\./assets/([^"]+)"', html))
    if not any(name.endswith(".js") for name in entrypoints) or entrypoints != set(names):
        raise ValueError("dist must contain exactly the hashed assets referenced by index.html")
    return ["index.html", *(f"assets/{name}" for name in names)]


def migration_head(root, paths):
    revisions = set()
    parents = set()
    for name in paths:
        if not name.startswith("natrium/migrations/versions/"):
            continue
        tree = ast.parse((root / name).read_text(encoding="utf-8"), filename=name)
        values = {}
        for node in tree.body:
            targets = node.targets if isinstance(node, ast.Assign) else []
            if isinstance(node, ast.AnnAssign):
                targets = [node.target]
            for target in targets:
                if isinstance(target, ast.Name) and target.id in {"revision", "down_revision"}:
                    values[target.id] = ast.literal_eval(node.value)
        revision = values["revision"]
        if revision in revisions:
            raise ValueError(f"duplicate migration revision: {revision}")
        revisions.add(revision)
        parent = values["down_revision"]
        if parent is not None:
            parents.update((parent,) if isinstance(parent, str) else parent)
    heads = revisions - parents
    if len(heads) != 1 or parents - revisions:
        raise ValueError("expected one Alembic head with all parent revisions present")
    return heads.pop()


def image_identity(reference):
    result = subprocess.run(
        ["docker", "image", "inspect", "--", reference],
        check=True, capture_output=True, text=True,
    )
    image, = json.loads(result.stdout)
    return {
        "reference": reference,
        "id": image["Id"],
        "platform": f'{image["Os"]}/{image["Architecture"]}',
    }


def pinned_image(path, pattern):
    refs = set(re.findall(pattern, path.read_text(encoding="utf-8"), re.MULTILINE))
    if len(refs) != 1:
        raise ValueError(f"expected one pinned base image in {path.name}")
    return refs.pop()


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def describe(root, image):
    if (
        set(image) != {"reference", "id", "platform"}
        or not DIGEST.fullmatch(image["id"])
        or image["platform"] != "linux/amd64"
        or not image["reference"]
    ):
        raise ValueError("expected a local linux/amd64 application image identity")
    source = source_files(root)
    static = [f"{STATIC}/{name}" for name in static_files(root / STATIC)]
    hashes = {name: checksum(regular_file(root, name)) for name in source + static}
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    frontend = json.loads((root / "miniapp/package-lock.json").read_text(encoding="utf-8"))
    postgres_pattern = r"^\s+image: (postgres:16\.[^\s]+@sha256:[a-f0-9]{64})$"
    postgres = pinned_image(root / "docker-compose.yml", postgres_pattern)
    if postgres != pinned_image(root / "docker-compose.demo.yml", postgres_pattern):
        raise ValueError("Compose and demo must pin the same PostgreSQL image")
    return {
        "format": 1,
        "status": STATUS,
        "application_image": image,
        "python_image": pinned_image(root / "Dockerfile", r"^FROM (python:[^\s]+@sha256:[a-f0-9]{64})$"),
        "postgres_image": postgres,
        "application_version": project["project"]["version"],
        "miniapp_version": frontend["version"],
        "vite_version": frontend["packages"]["node_modules/vite"]["version"],
        "alembic_head": migration_head(root, source),
        "sha256": hashes,
    }


def stage_file(source, relative, destination):
    target = destination / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(regular_file(source, relative), target)
    target.chmod(0o644)


def create(root, dist, output, image):
    if output.exists() or output.is_symlink():
        raise ValueError("output already exists")
    if dist.resolve() == (root / STATIC).resolve():
        raise ValueError("use a separately built dist directory")
    if output.resolve().is_relative_to(root.resolve()) or output.resolve().is_relative_to(dist.resolve()):
        raise ValueError("output must be outside the source checkout and dist")
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".natrium-candidate-") as temporary:
        staging = Path(temporary) / "package"
        for name in source_files(root):
            stage_file(root, name, staging)
        for name in static_files(dist):
            stage_file(dist, name, staging / STATIC)
        manifest = describe(staging, image)
        (staging / MANIFEST).write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8",
        )
        staging.rename(output)


def verify(root, check_image=False):
    recorded = json.loads(regular_file(root, MANIFEST).read_text(encoding="utf-8"))
    actual = describe(root, recorded["application_image"])
    paths = list(root.rglob("*"))
    if any(path.is_symlink() or not (path.is_file() or path.is_dir()) for path in paths):
        raise ValueError("candidate contains a symlink or a special file")
    files = {path.relative_to(root).as_posix() for path in paths if path.is_file()}
    if recorded != actual or files != {MANIFEST, *actual["sha256"]}:
        raise ValueError("candidate contents differ from manifest or file allowlist")
    if check_image and image_identity(actual["application_image"]["reference"]) != actual["application_image"]:
        raise ValueError("local application image differs from manifest")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    build = subcommands.add_parser("create")
    build.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    build.add_argument("--dist", required=True, type=Path)
    build.add_argument("--image", required=True)
    build.add_argument("--output", required=True, type=Path)
    check = subcommands.add_parser("verify")
    check.add_argument("package", type=Path)
    check.add_argument("--check-image", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "create":
            create(args.root, args.dist, args.output, image_identity(args.image))
            print(f"{STATUS}: {args.output}")
        else:
            verify(args.package, args.check_image)
            print(f"verified {STATUS}: {args.package}")
    except (OSError, ValueError, KeyError, TypeError, SyntaxError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{parser.prog}: {error}\n")


if __name__ == "__main__":
    main()
