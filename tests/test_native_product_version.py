"""Verify the product identity exposed by native builds and Reports exports."""

import importlib
import os
from pathlib import Path
import tomllib

import pytest

from metroliza.app.version import RELEASE_VERSION


NATIVE_ROOT = Path(__file__).resolve().parents[1] / "src" / "metroliza" / "native"


@pytest.mark.skipif(
    os.environ.get("METROLIZA_REQUIRE_NATIVE_VERSION_STAMP") != "1",
    reason="requires locally built extensions or installed native wheels",
)
@pytest.mark.parametrize(
    "manifest", sorted(NATIVE_ROOT.glob("*/Cargo.toml")), ids=lambda path: path.parent.name,
)
def test_native_product_version_stamp(manifest):
    crate = tomllib.loads(manifest.read_text(encoding="utf-8"))
    name = crate["lib"]["name"]
    extension = importlib.import_module(name)
    stamp = getattr(extension, "METROLIZA_PRODUCT_VERSION", None)
    # The wheel uses the crate's component version. Only the stamp binds it to the product.
    assert stamp == RELEASE_VERSION, (
        f"{name} (component {crate['package']['version']}) has product stamp {stamp!r}, "
        f"expected {RELEASE_VERSION!r}"
    )


def test_reports_metadata_uses_product_version(qapplication_session, monkeypatch, tmp_path):
    from metroliza.exporting.report_export_context import freeze_report_export_scope
    from metroliza.reports.report_schema import ensure_report_schema
    from tests.test_export_dialog_behavior import _build_dialog

    database = tmp_path / "synthetic.sqlite"
    ensure_report_schema(str(database))
    dialog = _build_dialog(monkeypatch, tmp_path, db_file=str(database))
    try:
        dialog._set_output_path(tmp_path / "reports.xlsx")
        request = dialog._build_export_request()
        scope = freeze_report_export_scope(
            request, {}, measurement_rows=0, effective_group_scope=None,
        )
    finally:
        dialog.close()

    assert dict(scope.entries)["Metroliza version"] == RELEASE_VERSION
