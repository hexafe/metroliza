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


@pytest.fixture
def candidate_receipt(packaged_extensions, monkeypatch):
    onedir, flat, _, provenance = packaged_extensions
    for name in (
        "_metroliza_comparison_stats_native",
        "_metroliza_distribution_fit_native",
        "_metroliza_group_stats_native",
    ):
        (flat.parent / f"{name}.pyd").write_bytes(b"MZ" + name.encode("ascii"))
    paths = sorted(flat.parent.rglob("*.pyd"))
    monkeypatch.setattr(receipt, "_product_version", lambda *args: provenance["release_label"])
    path = receipt.write_receipt(onedir, [extension.stem for extension in paths])
    monkeypatch.delenv("METROLIZA_BUILD_TIMESTAMP_UTC")
    return onedir, path, paths, provenance


def test_verify_native_component_receipt_reads_all_five_without_writing(candidate_receipt, monkeypatch):
    onedir, path, paths, provenance = candidate_receipt
    # Windows text-mode writes use CRLF.
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    originals = [(file, file.read_bytes(), file.stat().st_mtime_ns) for file in (*paths, path, onedir / ONEDIR_MANIFEST)]
    load_calls = {}

    def product_version(name, extension):
        load_calls[name] = extension
        return provenance["release_label"]

    monkeypatch.setattr(receipt, "_product_version", product_version)
    assert receipt.main(["--onedir", str(onedir), "--verify"]) == 0
    assert load_calls == {extension.stem: extension for extension in paths}
    for file, contents, mtime in originals:
        assert file.read_bytes() == contents
        assert file.stat().st_mtime_ns == mtime


def test_verify_native_component_receipt_rejects_missing_receipt(candidate_receipt, monkeypatch):
    onedir, path, _, _ = candidate_receipt
    path.unlink()
    monkeypatch.setattr(receipt, "_product_version", lambda *args: pytest.fail("unvalidated package was loaded"))
    with pytest.raises(ValueError, match="Expected a regular packaged native component receipt"):
        receipt.verify_receipt(onedir)
    assert not path.exists()


@pytest.mark.parametrize("problem", [
    "schema", "source", "release", "missing_module", "extra_module", "changed_path", "changed_bytes",
])
def test_verify_native_component_receipt_rejects_mismatches_before_loading(candidate_receipt, monkeypatch, problem):
    onedir, path, paths, _ = candidate_receipt
    payload = json.loads(path.read_text(encoding="utf-8"))
    module = paths[0].stem
    if problem == "schema":
        payload["schema_version"] = True
    elif problem == "source":
        payload["git_sha"] = "0" * 40
    elif problem == "release":
        payload["product_version"] = "0.0.1"
    elif problem == "missing_module":
        del payload["components"][module]
    elif problem == "extra_module":
        payload["components"]["additional_module"] = payload["components"][module]
    elif problem == "changed_path":
        payload["components"][module]["path"] = "unrelated.pyd"
    else:
        paths[0].write_bytes(b"MZ changed synthetic extension")
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    before = path.read_bytes()
    monkeypatch.setattr(receipt, "_product_version", lambda *args: pytest.fail("unvalidated extension was loaded"))
    with pytest.raises(ValueError, match="receipt does not match"):
        receipt.verify_receipt(onedir)
    assert path.read_bytes() == before


def test_verify_native_component_receipt_rejects_stale_embedded_provenance(candidate_receipt, monkeypatch):
    onedir, path, _, provenance = candidate_receipt
    before = path.read_bytes()
    provenance["git_sha"] = "0" * 40
    (onedir / ONEDIR_MANIFEST).write_text(json.dumps(provenance), encoding="utf-8")
    monkeypatch.setattr(receipt, "_product_version", lambda *args: pytest.fail("stale package was loaded"))
    with pytest.raises(ValueError, match="Git SHA mismatch"):
        receipt.verify_receipt(onedir)
    assert path.read_bytes() == before


def test_verify_native_component_receipt_rechecks_compiled_version(candidate_receipt, monkeypatch):
    onedir, path, paths, provenance = candidate_receipt
    before = path.read_bytes()
    monkeypatch.setattr(receipt, "_product_version", lambda name, extension: (
        None if extension == paths[-1] else provenance["release_label"]
    ))
    with pytest.raises(ValueError, match="different or missing product version"):
        receipt.verify_receipt(onedir)
    assert path.read_bytes() == before


def test_verify_native_component_receipt_cannot_be_narrowed(candidate_receipt):
    onedir, _, paths, _ = candidate_receipt
    with pytest.raises(SystemExit) as error:
        receipt.main(["--onedir", str(onedir), "--verify", "--module", paths[0].stem])
    assert error.value.code == 2
