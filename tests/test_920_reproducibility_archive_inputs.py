"""The clean CMM rebuild must archive every file the crate's build script reads (#920, #908)."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ci.yml"
CRATE = "src/metroliza/native/cmm_parser"


def _archive_command() -> str:
    text = WORKFLOW.read_text(encoding="utf-8")
    step = text.split("name: Verify CMM extension reproducibility", 1)[1]
    return next(line for line in step.splitlines() if "git archive" in line)


def _build_script_inputs() -> set[str]:
    cargo = (ROOT / CRATE / "Cargo.toml").read_text(encoding="utf-8")
    build = re.search(r'^build\s*=\s*"([^"]+)"', cargo, flags=re.MULTILINE)
    if build is None:
        return set()
    script = (ROOT / CRATE / build.group(1)).resolve()
    inputs = {script.relative_to(ROOT).as_posix()}
    for relative in re.findall(r'"(\.\./[^"]+)"', script.read_text(encoding="utf-8")):
        target = (ROOT / CRATE / relative).resolve()
        if target.is_file():
            inputs.add(target.relative_to(ROOT).as_posix())
    return inputs


def test_clean_rebuild_archive_contains_build_script_inputs():
    command = _archive_command()
    missing = sorted(path for path in _build_script_inputs() if path not in command)
    assert not missing, f"git archive omits build-script inputs: {missing}"
