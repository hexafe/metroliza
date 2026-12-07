"""Record the compiled product version and exact native extension bytes in a frozen onedir."""

from __future__ import annotations

import argparse
from contextlib import nullcontext
from importlib.machinery import EXTENSION_SUFFIXES, ExtensionFileLoader
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import re

from scripts.build_provenance import (
    ONEDIR_MANIFEST,
    _write_json,
    sha256_file,
    validate_active_pyinstaller_provenance,
)


RECEIPT = ONEDIR_MANIFEST.with_name("native_component_receipt.json")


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


def write_receipt(onedir: Path, module_names: list[str]) -> Path:
    """Verify native modules from their packaged paths before hashing the payload."""
    if not module_names or len(set(module_names)) != len(module_names) or any(
        re.fullmatch(r"_metroliza_[a-z_]+_native", name) is None for name in module_names
    ):
        raise ValueError("Expected unique Metroliza native extension names")
    onedir = onedir.resolve()
    provenance = validate_active_pyinstaller_provenance(onedir / ONEDIR_MANIFEST)
    internal = onedir / "_internal"
    components = {}
    with os.add_dll_directory(str(internal)) if os.name == "nt" else nullcontext():
        for name in module_names:
            path = _extension_path(internal, name)
            if _product_version(name, path) != provenance.release_label:
                raise ValueError(f"Packaged native extension {name} has a different or missing product version")
            components[name] = {"path": path.relative_to(onedir).as_posix(), "sha256": sha256_file(path)}
    return _write_json(onedir / RECEIPT, {
        "schema_version": 1,
        "git_sha": provenance.git_sha,
        "product_version": provenance.release_label,
        "components": components,
    })


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--onedir", type=Path, required=True)
    parser.add_argument("--module", action="append", required=True)
    args = parser.parse_args(argv)
    print(write_receipt(args.onedir, args.module))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
