"""Shared synthetic Reports fixtures for the desktop and headless #912 journeys."""

import json
from pathlib import Path

from metroliza.app import release_smoke
from metroliza.app.release_smoke import (
    persist_typed_value_controls as persist_typed_value_controls,
    write_reference_pdf as write_reference_pdf,
)


def _reports():
    fixture = Path(__file__).parent / "fixtures/reports/reference_reports.json"
    return json.loads(fixture.read_text(encoding="utf-8"))


def write_reference_pdfs(source):
    return release_smoke.write_reference_pdfs(source, _reports())


def build_headless_report_analysis_fixture(root):
    return release_smoke.build_headless_report_analysis_fixture(root, _reports())
