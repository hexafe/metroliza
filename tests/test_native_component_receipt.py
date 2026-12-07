from hashlib import sha256
import json

import pytest

from scripts import build_native_component_receipt as receipt
from scripts.build_provenance import ONEDIR_MANIFEST, generate_build_provenance


@pytest.fixture
def packaged_extensions(tmp_path, monkeypatch):
    monkeypatch.setenv("METROLIZA_BUILD_TIMESTAMP_UTC", "2026-12-07T12:00:00Z")
    onedir = tmp_path / "onedir"
    manifest_path = generate_build_provenance(onedir / ONEDIR_MANIFEST, packager="pyinstaller")
    provenance = json.loads(manifest_path.read_text(encoding="utf-8"))
    internal = onedir / "_internal"
    flat = internal / "_metroliza_chart_native.pyd"
    nested = internal / "_metroliza_cmm_native" / "_metroliza_cmm_native.pyd"
    nested.parent.mkdir()
    flat.write_bytes(b"first synthetic packaged extension")
    nested.write_bytes(b"second synthetic packaged extension")
    monkeypatch.setattr(receipt, "EXTENSION_SUFFIXES", [".pyd"])
    return onedir, flat, nested, provenance


def test_native_product_version_receipt_records_packaged_paths_and_hashes(packaged_extensions, monkeypatch):
    onedir, flat, nested, provenance = packaged_extensions
    observed = {}

    def product_version(name, path):
        observed[name] = path
        return provenance["release_label"]

    monkeypatch.setattr(receipt, "_product_version", product_version)
    assert receipt.main(["--onedir", str(onedir), "--module", flat.stem, "--module", nested.stem]) == 0
    recorded = json.loads((onedir / receipt.RECEIPT).read_text(encoding="utf-8"))
    assert observed == {flat.stem: flat, nested.stem: nested}
    assert recorded["product_version"] == provenance["release_label"]
    assert recorded["git_sha"] == provenance["git_sha"]
    assert recorded["components"] == {
        path.stem: {"path": path.relative_to(onedir).as_posix(), "sha256": sha256(path.read_bytes()).hexdigest()}
        for path in (flat, nested)
    }


@pytest.mark.parametrize("problem", ["absent", "duplicate", "stale", "unstamped"])
def test_native_product_version_receipt_rejects_bad_component(packaged_extensions, monkeypatch, problem):
    onedir, flat, nested, provenance = packaged_extensions
    if problem == "absent":
        nested.unlink()
    if problem == "duplicate":
        (flat.parent / nested.name).write_bytes(nested.read_bytes())
    invalid_version = "0.0.1" if problem == "stale" else None
    monkeypatch.setattr(receipt, "_product_version", lambda name, path: (
        invalid_version if path == nested else provenance["release_label"]
    ))
    with pytest.raises(ValueError, match=nested.stem):
        receipt.main(["--onedir", str(onedir), "--module", flat.stem, "--module", nested.stem])
    assert not (onedir / receipt.RECEIPT).exists()


def test_native_product_version_receipt_rejects_stale_provenance_before_loading(packaged_extensions, monkeypatch):
    onedir, flat, _, provenance = packaged_extensions
    provenance["release_label"] = "0.0.1"
    (onedir / ONEDIR_MANIFEST).write_text(json.dumps(provenance), encoding="utf-8")
    monkeypatch.setattr(receipt, "_product_version", lambda *args: pytest.fail("stale build was loaded"))
    with pytest.raises(ValueError, match="release mismatch"):
        receipt.main(["--onedir", str(onedir), "--module", flat.stem])
    assert not (onedir / receipt.RECEIPT).exists()
