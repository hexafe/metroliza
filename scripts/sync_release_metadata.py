#!/usr/bin/env python3
"""Sync package release metadata into user-facing docs."""

from __future__ import annotations

import argparse
import importlib.util
import os
import pathlib
import re
import sys
from dataclasses import dataclass

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
for import_root in (REPO_ROOT, REPO_ROOT / "src"):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))
from metroliza.app.release_identity import ReleaseIdentity  # noqa: E402
from scripts.third_party_inventory_contract import INVENTORY_PATH, validate_inventory  # noqa: E402

VERSION_MODULE = REPO_ROOT / "src" / "metroliza" / "app" / "version.py"
README_PATH = REPO_ROOT / "README.md"
CHANGELOG_PATH = REPO_ROOT / "CHANGELOG.md"


@dataclass(frozen=True)
class ReleaseMetadata:
    release_version: str
    build: str
    version_label: str
    public_version_label: str
    highlight: str


@dataclass(frozen=True)
class UpdateResult:
    path: pathlib.Path
    changed: bool


def load_metadata() -> ReleaseMetadata:
    spec = importlib.util.spec_from_file_location("VersionDate", VERSION_MODULE)
    if spec is None or spec.loader is None:
        raise RuntimeError("Unable to load package release metadata")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    missing = [
        name
        for name in ("RELEASE_VERSION", "CURRENT_RELEASE_HIGHLIGHT")
        if not hasattr(module, name)
    ]
    if missing:
        names = ", ".join(missing)
        raise RuntimeError(f"Package release metadata missing required fields: {names}")

    release_version = ReleaseIdentity.parse(module.RELEASE_VERSION).label
    return ReleaseMetadata(
        release_version=release_version,
        build="",  # Deprecated API field; actual build date belongs to provenance.
        version_label=release_version,
        public_version_label=release_version,
        highlight=str(module.CURRENT_RELEASE_HIGHLIGHT).strip(),
    )


def _replace_one(text: str, pattern: str, replacement: str, path: pathlib.Path) -> str:
    updated, count = re.subn(pattern, replacement, text, count=1, flags=re.MULTILINE)
    if count != 1:
        raise RuntimeError(f"Expected one match for pattern in {path}: {pattern}")
    return updated


def sync_readme(meta: ReleaseMetadata, apply: bool) -> UpdateResult:
    text = README_PATH.read_text(encoding="utf-8")
    updated = _replace_one(
        text,
        r"^Current release highlight \(`[^`]+`(?:, build `\d+`)?\): .*$",
        f"Current release highlight (`{meta.public_version_label}`): {meta.highlight}",
        README_PATH,
    )
    updated = _replace_one(
        updated,
        r"^### Changelog highlights \(release `[^`]+`(?:, build `\d+`)?\)$",
        f"### Changelog highlights (release `{meta.public_version_label}`)",
        README_PATH,
    )

    changed = updated != text
    if apply and changed:
        README_PATH.write_text(updated, encoding="utf-8")
    return UpdateResult(path=README_PATH, changed=changed)


def sync_changelog(meta: ReleaseMetadata, apply: bool) -> UpdateResult:
    text = CHANGELOG_PATH.read_text(encoding="utf-8")
    updated = _replace_one(
        text,
        r"^## .+ — current version$",
        f"## {meta.public_version_label} — current version",
        CHANGELOG_PATH,
    )

    changed = updated != text
    if apply and changed:
        CHANGELOG_PATH.write_text(updated, encoding="utf-8")
    return UpdateResult(path=CHANGELOG_PATH, changed=changed)


def run_sync(apply: bool) -> int:
    metadata = load_metadata()
    results = [sync_readme(metadata, apply=apply), sync_changelog(metadata, apply=apply)]

    changed_files = [result.path for result in results if result.changed]
    mode = "Updated" if apply else "Out-of-sync"

    if changed_files:
        print(f"{mode} release metadata for:")
        for path in changed_files:
            print(f" - {path.relative_to(REPO_ROOT)}")
        return 1 if not apply else 0

    print("Release metadata is already in sync.")
    return 0


def check_release_ref(version: str, *, candidate: bool) -> None:
    """Check real GitHub refs, including both sides hidden behind a PR merge ref."""
    identity = ReleaseIdentity.parse(version)
    ref = os.environ.get("GITHUB_REF", "")
    branches = [os.getenv("GITHUB_HEAD_REF", ""), os.getenv("GITHUB_BASE_REF", "")]
    if ref.startswith("refs/heads/"):
        branches.append(ref.removeprefix("refs/heads/"))
    # Keep the protected #960 integration ref and ordinary Issue branches usable.
    for branch in branches:
        if re.fullmatch(r"(?:release[/-](?:.*[./_0-9-])?)?rc[./_-]?[0-9]+(?:[./_-].*)?",
                        branch, re.IGNORECASE):
            raise ValueError("Numbered RC branches are retired. Use an immutable candidate tag.")
    expected = f"refs/tags/v{identity.label}"
    if ref.startswith("refs/tags/") or (candidate and identity.channel == "rc"):
        if ref != expected:
            raise ValueError(f"Release qualification requires {expected} for this version.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check consistency without writing files (fails if drift is detected).",
    )
    parser.add_argument("--candidate", action="store_true", help="Require a matching tag for RC qualification.")
    args = parser.parse_args()
    if args.candidate and not args.check:
        parser.error("--candidate requires --check")
    if args.check:
        try:
            check_release_ref(load_metadata().release_version, candidate=args.candidate)
            validate_inventory(REPO_ROOT / INVENTORY_PATH, REPO_ROOT)
        except (OSError, ValueError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
    return run_sync(apply=not args.check)


if __name__ == "__main__":
    sys.exit(main())
