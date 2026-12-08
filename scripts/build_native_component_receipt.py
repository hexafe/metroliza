"""Record or verify the product version and exact native bytes of a frozen onedir."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
from importlib.machinery import EXTENSION_SUFFIXES, ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import re

from scripts.build_provenance import (
    BuildProvenance,
    ONEDIR_MANIFEST,
    _write_json,
    sha256_file,
    validate_active_pyinstaller_provenance,
)


RECEIPT = ONEDIR_MANIFEST.with_name("native_component_receipt.json")
_CANDIDATE_MODULES = (
    "_metroliza_chart_native",
    "_metroliza_cmm_native",
    "_metroliza_comparison_stats_native",
    "_metroliza_distribution_fit_native",
    "_metroliza_group_stats_native",
)


def _extension_path(internal: Path, name: str) -> Path:
    # Maturin can install a compiled child in a same-named Python package.
    paths = [
        candidate
        for directory in (internal, internal / name)
        for suffix in EXTENSION_SUFFIXES
        if (candidate := directory / f"{name}{suffix}").is_file()
    ]
    if len(paths) != 1 or paths[0].resolve() != paths[0]:
        raise ValueError(f"Expected a unique packaged extension for {name}")
    return paths[0]


def _product_version(name: str, extension: Path) -> str | None:
    spec = spec_from_file_location(name, extension)
    if spec is None or not isinstance(spec.loader, ExtensionFileLoader):
        raise ValueError(f"Cannot load packaged native extension {name}")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, "METROLIZA_PRODUCT_VERSION", None)


def _check_versions(internal: Path, paths: dict[str, Path], release_label: str) -> None:
    with os.add_dll_directory(str(internal)) if os.name == "nt" else nullcontext():
        for name, path in paths.items():
            if _product_version(name, path) != release_label:
                raise ValueError(f"Packaged native extension {name} has a different or missing product version")


def _receipt_data(onedir: Path, provenance: BuildProvenance, paths: dict[str, Path]) -> dict[str, object]:
    return {
        "schema_version": 1,
        "git_sha": provenance.git_sha,
        "product_version": provenance.release_label,
        "components": {
            name: {"path": path.relative_to(onedir).as_posix(), "sha256": sha256_file(path)}
            for name, path in paths.items()
        },
    }


def write_receipt(onedir: Path, module_names: list[str]) -> Path:
    """Verify native modules from their packaged paths before hashing the payload."""
    if not module_names or len(set(module_names)) != len(module_names) or any(
        re.fullmatch(r"_metroliza_[a-z_]+_native", name) is None for name in module_names
    ):
        raise ValueError("Expected unique Metroliza native extension names")
    onedir = onedir.resolve()
    provenance = validate_active_pyinstaller_provenance(onedir / ONEDIR_MANIFEST)
    internal = onedir / "_internal"
    paths = {name: _extension_path(internal, name) for name in module_names}
    _check_versions(internal, paths, provenance.release_label)
    return _write_json(onedir / RECEIPT, _receipt_data(onedir, provenance, paths))


def verify_receipt(onedir: Path) -> Path:
    """Check all five candidate extensions against the existing package receipt."""
    onedir = onedir.resolve()
    # Qualification runs after the builder has restored its attempt timestamp.
    provenance = validate_active_pyinstaller_provenance(onedir / ONEDIR_MANIFEST, require_attempt=False)
    existing = onedir / RECEIPT
    if not existing.is_file() or existing.resolve() != existing:
        raise ValueError("Expected a regular packaged native component receipt")
    internal = onedir / "_internal"
    paths = {name: _extension_path(internal, name) for name in _CANDIDATE_MODULES}
    expected = json.dumps(_receipt_data(onedir, provenance, paths), indent=2, sort_keys=True) + "\n"
    # Use the builder's canonical JSON and check hashes before loading packaged code.
    with existing.open(encoding="utf-8") as stream:
        if stream.read(len(expected) + 1) != expected:
            raise ValueError("Packaged native component receipt does not match the candidate")
    _check_versions(internal, paths, provenance.release_label)
    return existing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--onedir", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--module", action="append")
    mode.add_argument("--verify", action="store_true", help="Verify the existing all-five candidate receipt")
    args = parser.parse_args(argv)
    path = verify_receipt(args.onedir) if args.verify else write_receipt(args.onedir, args.module)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
