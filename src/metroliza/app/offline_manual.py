"""Read the manual resources staged alongside the packaged build provenance."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re

from metroliza.app.build_provenance import BuildProvenance, load_build_provenance, runtime_mode
from metroliza.shared.path_checks import path_is_dir, path_is_file


MANUAL_DIRECTORY = "offline_manual"
MANUAL_MANIFEST = "manifest.json"
MANUAL_INDEX = "README.md"
MAX_MANUAL_FILES = 100
MAX_MANUAL_BYTES = 2 * 1024 * 1024
_MAX_MANIFEST_BYTES = 32 * 1024
_MANUAL_PATH = re.compile(r"(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.md")
_DIGEST = re.compile(r"[0-9a-f]{64}")


def manual_resource_path(value: str) -> bool:
    return len(value) <= 180 and _MANUAL_PATH.fullmatch(value) is not None


def manual_identity(provenance: BuildProvenance) -> dict[str, object]:
    return {
        "release_label": provenance.release_label,
        "git_sha": provenance.git_sha,
        "dirty": provenance.dirty,
    }


def read_manual_bytes(root: Path, relative: str, limit: int) -> bytes:
    if relative != MANUAL_MANIFEST and not manual_resource_path(relative):
        raise ValueError("Invalid offline manual resource path")
    path = root / relative
    if path.resolve(strict=True) != path or not path_is_file(path):
        raise ValueError("Offline manual resource must be a regular bundled file")
    with path.open("rb") as stream:
        contents = stream.read(limit + 1)
    if len(contents) > limit:
        raise ValueError("Offline manual resource exceeds its size bound")
    return contents


@dataclass(frozen=True)
class OfflineManual:
    root: Path
    provenance: BuildProvenance
    hashes: dict[str, str]

    def markdown(self, relative: str) -> str:
        if relative not in self.hashes or not relative.endswith(".md"):
            raise ValueError("Page unavailable in the offline manual")
        contents = read_manual_bytes(self.root, relative, MAX_MANUAL_BYTES)
        if sha256(contents).hexdigest() != self.hashes[relative]:
            raise ValueError("Offline manual resource hash mismatch")
        return contents.decode("utf-8")


def packaged_offline_manual() -> OfflineManual | None:
    if runtime_mode() != "frozen":
        return None
    try:
        provenance = load_build_provenance()
        if provenance.packager != "pyinstaller" or provenance.dirty is None:
            return None
        root = Path(__file__).resolve().with_name(MANUAL_DIRECTORY)
        manifest = json.loads(read_manual_bytes(root, MANUAL_MANIFEST, _MAX_MANIFEST_BYTES))
        if (not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int
                or manifest["schema_version"] != 1):
            return None
        identity = manifest.get("build")
        if (not isinstance(identity, dict) or type(identity.get("dirty")) is not bool
                or identity != manual_identity(provenance)):
            return None
        hashes = manifest.get("files")
        if (not isinstance(hashes, dict) or len(hashes) > MAX_MANUAL_FILES
                or MANUAL_INDEX not in hashes or len({name.casefold() for name in hashes}) != len(hashes)
                or not all(manual_resource_path(name) and isinstance(digest, str) and _DIGEST.fullmatch(digest)
                           for name, digest in hashes.items())):
            return None
        manual = OfflineManual(root, provenance, hashes)
        manual.markdown(MANUAL_INDEX)
        return manual
    except (OSError, ValueError, RuntimeError):
        return None


@dataclass(frozen=True)
class SourceManual:
    """Only source runs may read the neighbouring checkout's Markdown."""

    root: Path
    provenance: BuildProvenance

    def markdown(self, relative: str) -> str:
        if not manual_resource_path(relative):
            raise ValueError("Invalid manual page")
        return read_manual_bytes(self.root, relative, MAX_MANUAL_BYTES).decode("utf-8")


def local_manual() -> OfflineManual | SourceManual | None:
    if runtime_mode() == "frozen":
        return packaged_offline_manual()
    root = Path(__file__).resolve().parents[3] / "docs" / "user_manual"
    return SourceManual(root, load_build_provenance()) if path_is_dir(root) else None


def manual_link_options(
    identity: BuildProvenance | None = None, *, source_ref: str | None = None,
) -> dict[str, str | None]:
    """Prefer the packaged commit. Source runs retain the reviewed documentation pin."""
    identity = identity or load_build_provenance()
    return {
        "ref": identity.git_sha if identity.packager != "source" else source_ref,
        "version": identity.release_label,
    }
