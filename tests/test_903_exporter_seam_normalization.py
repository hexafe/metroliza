"""Negative controls for the #903 workbook characterization."""

import pytest
from openpyxl import Workbook
from openpyxl.styles import Font

from tests.test_903_exporter_seam_characterization import _describe_tables


def test_exporter_seam_rejects_unrecognized_header_led_block():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Date", "Sample #", "Reading"])
    sheet.append(["2026-05-01", 1, 10.01])
    sheet.append([])
    sheet.append(["Measured on", "Sample #", "Reading"])
    sheet.append(["2026-05-02", 2, 10.07])
    for row in (1, 4):
        for cell in sheet[row]:
            cell.font = Font(bold=True)

    with pytest.raises(AssertionError, match=r"Unrecognized table header at Sheet!A4"):
        _describe_tables(sheet)


def test_exporter_seam_rejects_unstyled_block_beside_known_table():
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(["Date", "Sample #", "Reading", None, "Batch", "Value"])
    sheet.append(["2026-05-01", 1, 10.01, None, "Batch A", 10.02])

    with pytest.raises(AssertionError, match=r"Unrecognized table header at Sheet!E1"):
        _describe_tables(sheet)
