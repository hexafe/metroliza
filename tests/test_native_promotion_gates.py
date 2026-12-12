"""Issue #908 source contracts for native rollout and locked builds."""

import ast
import re
import shlex
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock
from zipfile import ZipFile

import pytest
import yaml

from metroliza.native_bridges import (
    cmm_native_parser as cmm,
    comparison_stats_native as comparison,
    distribution_fit_candidate_native as candidate,
    distribution_fit_native as fit,
    group_stats_native as group,
)

ROOT = Path(__file__).resolve().parents[1]
CI = ROOT / ".github/workflows/ci.yml"


@pytest.mark.parametrize(
    ("bridge", "symbol", "env", "resolve"),
    [
        (cmm, "_native_normalize_measurement_rows", "CMM_PERSIST_BACKEND", cmm.resolve_cmm_normalization_backend),
        (group, "_native_coerce_sequence_to_float64", "GROUP_STATS_BACKEND", group._runtime_backend_choice),
        (comparison, "_native_pairwise_stats", "COMPARISON_STATS_BACKEND", comparison._runtime_pairwise_backend_choice),
        (comparison, "_native_bootstrap_percentile_ci", "COMPARISON_STATS_CI_BACKEND", comparison._runtime_backend_choice),
        (candidate, "_native_compute_candidate_metrics", "DISTRIBUTION_FIT_KERNEL", candidate.resolve_kernel_mode),
    ],
    ids=["cmm-normalize", "group-coercion", "pairwise", "bootstrap", "distribution-candidate"],
)
@pytest.mark.parametrize("configured", [None, "auto"])
def test_experimental_backend_requires_native_opt_in(monkeypatch, bridge, symbol, env, resolve, configured):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setenv("METROLIZA_ENABLE_NATIVE_IN_FROZEN", "1")
    monkeypatch.setattr(bridge, symbol, Mock())
    key = f"METROLIZA_{env}"
    monkeypatch.delenv(key, raising=False)
    if configured is not None:
        monkeypatch.setenv(key, configured)
    assert resolve() == "python"
    monkeypatch.setenv(key, "native")
    assert resolve() == "native"


@pytest.mark.parametrize(
    ("symbol", "invoke"),
    [
        ("_native_compute_ad_ks_statistics", lambda: fit.compute_ad_ks_statistics_native(
            distribution="norm", fitted_params=[0., 1.], sample_values=[0., 1.],
        )),
        ("_native_estimate_ad_pvalue_monte_carlo", lambda: fit.estimate_ad_pvalue_monte_carlo_native(
            distribution="norm", fitted_params=[0., 1.], sample_size=20, observed_stat=0.5, iterations=10, seed=1,
        )),
    ],
)
def test_distribution_ad_ks_and_monte_carlo_respect_opt_in(monkeypatch, symbol, invoke):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.setenv("METROLIZA_DISTRIBUTION_FIT_KERNEL", "auto")
    native = Mock(return_value=(0.5, 10))
    monkeypatch.setattr(fit, symbol, native)
    assert invoke() is None
    native.assert_not_called()
    monkeypatch.setenv("METROLIZA_DISTRIBUTION_FIT_KERNEL", "native")
    assert invoke() == (0.5, 10)
    native.assert_called_once()


def test_native_ci_requires_clean_binary_rebuild():
    workflow = yaml.load(CI.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    job = workflow["jobs"]["native-artifacts"]
    steps = job["steps"]
    rebuild = next((step for step in steps if step.get("id") == "cmm-reproducibility"), None)
    assert rebuild is not None, "native-artifacts must verify a clean CMM extension rebuild"
    assert "continue-on-error" not in job and "continue-on-error" not in rebuild
    assert "if" not in rebuild
    script = rebuild["run"]
    live_lines = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    for requirement in ("git archive", "SOURCE_DATE_EPOCH", "CARGO_TARGET_DIR", "hashlib.sha256"):
        assert any(requirement in line for line in live_lines)
    assert steps.index(rebuild) < next(i for i, step in enumerate(steps) if "pip install dist/native/" in step.get("run", ""))

    comparison = re.search(r"""^python - "\$build_root" <<'(\w+)'\n(.*?)^\1$""", script, re.MULTILINE | re.DOTALL)
    assert comparison is not None, "CMM rebuild must invoke the Python comparison"
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for attempt in ("first", "second"):
            (root / attempt).mkdir()
            with ZipFile(root / attempt / "synthetic.whl", "w") as wheel:
                wheel.writestr("_metroliza_cmm_native.synthetic.so", b"original bytes")

        command = [sys.executable, "-c", comparison[2], str(root)]
        match = subprocess.run(command, capture_output=True, text=True, timeout=10)
        assert match.returncode == 0, match.stderr

        with ZipFile(root / "second/synthetic.whl", "w") as wheel:
            wheel.writestr("_metroliza_cmm_native.synthetic.so", b"different bytes")
        mismatch = subprocess.run(command, capture_output=True, text=True, timeout=10)
        assert mismatch.returncode != 0, "CMM rebuild must fail on an extension mismatch"
        assert "CMM extension differs between clean builds" in mismatch.stderr


def _build_commands(path, source):
    # Shell commands, PowerShell argv arrays and Python subprocess argv lists.
    if path.suffix == ".py":
        if not re.search(r"""['"](?:cargo|maturin)['"]""", source):
            return
        for node in ast.walk(ast.parse(source)):
            if isinstance(node, (ast.List, ast.Tuple)):
                argv = [item.value if isinstance(item, ast.Constant) else None for item in node.elts]
                if argv[:1] == ["cargo"] or argv[:1] == ["maturin"] or argv[1:3] == ["-m", "maturin"]:
                    yield argv[2:] if argv[1:3] == ["-m", "maturin"] else argv
        return

    source = re.sub(r"[\\`]\r?\n", " ", source)
    for command in re.findall(r"^\s*(?:run:\s*)?((?:python\s+-m\s+)?(?:cargo|maturin)\s+[^\n;&|]+)", source, re.M):
        argv = shlex.split(command, comments=True, posix=False)
        yield argv[2:] if argv[:2] == ["python", "-m"] else argv
    for args in re.findall(r"-Executable\s+'(cargo|maturin)'\s+-Arguments\s+@\(([^)]*)\)", source):
        yield [args[0], *re.findall(r"'([^']+)'", args[1])]
    for args in re.findall(r"-Arguments\s+@\('-m',\s*'maturin',\s*([^)]*)\)", source):
        yield ["maturin", *re.findall(r"'([^']+)'", args)]


def _workflow_build_commands(path):
    workflow = yaml.load(path.read_text(encoding="utf-8-sig"), Loader=yaml.BaseLoader)
    for job in workflow["jobs"].values():
        for step in job.get("steps", []):
            yield from _build_commands(path, step.get("run", ""))


def test_tracked_crates_and_dependency_resolving_commands_are_locked():
    tracked = set(subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT, text=True).split("\0"))
    manifests = {name for name in tracked if Path(name).name == "Cargo.toml"}
    assert manifests
    locks = {(Path(name).parent / "Cargo.lock").as_posix() for name in manifests}
    assert not locks - tracked, sorted(locks - tracked)

    scripts = {ROOT / name for name in tracked if Path(name).suffix in {".sh", ".bat", ".cmd", ".ps1", ".py"}
               and not name.startswith("tests/")}
    workflows = (ROOT / ".github/workflows").iterdir()
    commands = [
        (path.relative_to(ROOT), argv)
        for path in sorted(scripts)
        for argv in _build_commands(path, path.read_text(encoding="utf-8-sig"))
    ]
    commands.extend(
        (path.relative_to(ROOT), argv)
        for path in sorted(workflows)
        if path.is_file() and path.suffix in {".yml", ".yaml"}
        for argv in _workflow_build_commands(path)
    )
    # Formatting and version queries do not resolve dependencies or accept --locked.
    resolving_commands = [item for item in commands if item[1][:2] not in (["cargo", "fmt"], ["cargo", "--version"])]
    assert resolving_commands, "No dependency-resolving cargo or maturin commands found"
    unlocked = [(path, argv) for path, argv in resolving_commands if "--locked" not in argv]
    assert not unlocked, unlocked
