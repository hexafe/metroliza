"""Stage offline manual resources for the PyInstaller onedir spec."""

from hashlib import sha256
import json
from pathlib import Path
import subprocess

from metroliza.app.offline_manual import (
    MANUAL_DIRECTORY, MANUAL_INDEX, MANUAL_MANIFEST, MAX_MANUAL_BYTES, MAX_MANUAL_FILES,
    manual_identity, manual_resource_path, read_manual_bytes,
)
from scripts.build_provenance import validate_build_provenance_manifest


def _manual_names(repo_root: Path, manual_root: Path) -> list[str]:
    if (repo_root / ".git").exists():
        prefix = "docs/user_manual/"
        tracked = subprocess.check_output(
            ["git", "ls-files", "-z", "--", prefix], cwd=repo_root,
        ).decode("utf-8")
        return sorted(name.removeprefix(prefix) for name in tracked.split("\0") if name)
    # The existing build provenance validator admits exact, Git-free source snapshots.
    return sorted(path.relative_to(manual_root).as_posix() for path in manual_root.rglob("*") if path.is_file())


def collect_offline_manual(repo_root: Path, staging: Path, provenance_path: str) -> list[tuple[str, str]]:
    provenance = validate_build_provenance_manifest(provenance_path, expected_packager="pyinstaller")
    manual_root = repo_root.resolve() / "docs" / "user_manual"
    names = [name for name in _manual_names(repo_root, manual_root) if name.endswith(".md")]
    if (MANUAL_INDEX not in names or len(names) > MAX_MANUAL_FILES
            or len({name.casefold() for name in names}) != len(names)
            or not all(manual_resource_path(name) for name in names)):
        raise ValueError("Invalid offline manual resource list")

    hashes = {}
    datas = []
    remaining = MAX_MANUAL_BYTES
    destination = Path("metroliza/app") / MANUAL_DIRECTORY
    for name in names:
        contents = read_manual_bytes(manual_root, name, remaining)
        remaining -= len(contents)
        hashes[name] = sha256(contents).hexdigest()
        staged = staging / name
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(contents)
        datas.append((str(staged), (destination / name).parent.as_posix()))

    manifest = staging / MANUAL_MANIFEST
    manifest.write_text(json.dumps({
        "schema_version": 1,
        "build": manual_identity(provenance),
        "files": hashes,
    }, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    datas.append((str(manifest), destination.as_posix()))
    return datas
