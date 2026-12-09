"""Neutral recipe identity constants shared by recipes and Reports export contracts.

The recipe package re-exports these objects unchanged. Export contracts read them here
so that the exporting package does not depend on the recipes package.
"""
from __future__ import annotations

RECIPE_FORMAT_VERSION = 1
RECIPE_METHOD_VERSION = 1
BUILTIN_RECIPE_IDS = frozenset({"reports_excel_main", "reports_dashboard_html", "reports_append_excel_main"})
