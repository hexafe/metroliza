import json
import os
import subprocess
import sys
import textwrap
import unittest
from pathlib import Path


class TestFilterDialogLayout(unittest.TestCase):
    def _run_probe(self, script):
        env = os.environ.copy()
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["QT_STYLE_OVERRIDE"] = "Fusion"

        try:
            result = subprocess.run(
                [sys.executable, "-c", textwrap.dedent(script)],
                cwd=Path(__file__).resolve().parents[1],
                env=env,
                capture_output=True,
                text=True,
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            stderr = (exc.stderr or "").strip()
            headless_runtime_markers = (
                "libGL.so.1",
                "libEGL.so.1",
                "Could not load the Qt platform plugin",
                "no Qt platform plugin could be initialized",
                "qt.qpa.plugin",
            )
            if any(marker in stderr for marker in headless_runtime_markers):
                self.skipTest(f"PyQt runtime dependency missing in test environment: {stderr}")
            self.fail(
                "FilterDialog probe subprocess failed unexpectedly.\n"
                f"Return code: {exc.returncode}\n"
                f"STDOUT:\n{(exc.stdout or '').strip()}\n"
                f"STDERR:\n{stderr}"
            )

        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_default_layout_fits_screen_and_uses_tabs(self):
        payload = self._run_probe(
            """
            import json
            from PyQt6.QtWidgets import QApplication
            from metroliza.ui.filter_dialog import FilterDialog

            FilterDialog.populate_list_widgets = lambda self: None

            app = QApplication.instance() or QApplication([])
            dialog = FilterDialog(parent=None, db_file="")
            dialog.show()
            app.processEvents()

            available = app.primaryScreen().availableGeometry()
            sections = [name for name, _fields in dialog._build_filter_sections()]
            print(json.dumps({
                "dialog_size": [dialog.width(), dialog.height()],
                "available": [available.width(), available.height()],
                "has_filter_tabs": hasattr(dialog, "filter_tabs"),
                "has_filter_summary": hasattr(dialog, "filter_summary_label"),
                "filter_summary_text": dialog.filter_summary_label.text() if hasattr(dialog, "filter_summary_label") else "",
                "apply_visible": dialog.apply_button.isVisible(),
                "nok_visible": dialog.has_nok_button.isVisible(),
                "date_from_visible": dialog.date_from_calendar.isVisible(),
                "date_to_visible": dialog.date_to_calendar.isVisible(),
                "sections": sections,
                "tab_count": dialog.filter_tabs.count(),
                "tab_titles": [dialog.filter_tabs.tabText(index) for index in range(dialog.filter_tabs.count())],
                "max_section_fields": max(len(fields) for _name, fields in dialog._build_filter_sections()),
            }, sort_keys=True))
            dialog.close()
            app.processEvents()
            """
        )

        self.assertLessEqual(payload["dialog_size"][0], payload["available"][0])
        self.assertLessEqual(payload["dialog_size"][1], payload["available"][1])
        self.assertLessEqual(payload["dialog_size"][0], 820)
        self.assertLessEqual(payload["dialog_size"][1], 620)
        self.assertTrue(payload["has_filter_tabs"])
        self.assertTrue(payload["has_filter_summary"])
        self.assertIn("active", payload["filter_summary_text"].lower())
        self.assertTrue(payload["apply_visible"])
        self.assertTrue(payload["nok_visible"])
        self.assertTrue(payload["date_from_visible"])
        self.assertTrue(payload["date_to_visible"])
        self.assertEqual(payload["sections"], ["Measurement", "Report metadata", "Source"])
        self.assertEqual(payload["tab_count"], 3)
        self.assertEqual(payload["tab_titles"], ["Measurement", "Report metadata", "Source"])
        self.assertGreater(payload["max_section_fields"], 3)


if __name__ == "__main__":
    unittest.main()
