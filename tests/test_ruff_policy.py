from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import pytest


REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        pytest.param(
            "import sys\nimport os\nprint(sys.version, os.name)\n", [], id="no-import-sorting"
        ),
        pytest.param("print(missing_name)\n", ["F821"], id="undefined-name"),
        pytest.param(
            "threshold = object()\nimport sys\nprint(sys.version, threshold)\n",
            ["E402"],
            id="late-import",
        ),
        pytest.param("def sample():\n    _ż = 1\n", ["F841"], id="dummy-name-convention"),
    ],
)
def test_ruff_preserves_the_lint_policy(source: str, expected: list[str]) -> None:
    result = subprocess.run(
        [
            sys.executable, "-m", "ruff", "check", "--no-cache", "--output-format", "json",
            "--stdin-filename", "tests/ruff_policy_probe.py", "-",
        ],
        input=source,
        cwd=REPO_ROOT,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )

    assert result.returncode == (1 if expected else 0), result.stderr or result.stdout
    assert [finding["code"] for finding in json.loads(result.stdout)] == expected
