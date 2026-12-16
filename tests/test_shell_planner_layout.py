"""Compact Reports must fit the planner and the last database switch together."""

import os
from pathlib import Path
import subprocess
import sys
import textwrap


def test_compact_planner_with_tall_font_metrics(tmp_path):
    probe = textwrap.dedent("""
        import sys
        from PyQt6.QtGui import QFont, QFontDatabase
        from metroliza.app.bootstrap import get_or_create_qapplication
        from metroliza.app.qt_teardown import shutdown_qt
        from metroliza.app.windows_candidate_shell_checks import run_shell_checks

        app = get_or_create_qapplication()
        try:
            # Exercise the vertical limit without overflowing the 704 px toolbar.
            if "Noto Sans" in QFontDatabase.families():
                font = QFont("Noto Sans")
                font.setPixelSize(12)
            else:
                font = QFont("DejaVu Sans")
                font.setPixelSize(14)
                font.setStretch(80)
            app.setFont(font)
            result = run_shell_checks(sys.argv[1], "tests/fixtures/windows_candidate/reports")
        finally:
            if not shutdown_qt(app):
                raise RuntimeError("Could not release the shell probe's QApplication")

        if result["error_codes"] or result["status"] != "partial":
            raise AssertionError((result["status"], result["error_codes"]))
    """)
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen", QT_STYLE_OVERRIDE="Fusion", QT_FONT_DPI="96")
    env.pop("QT_QPA_PLATFORMTHEME", None)
    completed = subprocess.run(
        [sys.executable, "-c", probe, str(tmp_path)],
        cwd=Path(__file__).resolve().parents[1],
        env=env, capture_output=True, text=True, timeout=90,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
