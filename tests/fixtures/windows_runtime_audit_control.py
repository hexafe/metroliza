"""Synthetic native roles; no command/path/exception output."""
import os
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import runpy
import subprocess
import sys
import time


def _wait_for_marker(name):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if (Path.cwd() / name).is_file():
            return True
        time.sleep(0.005)
    return False


def _use_shell_version_query():
    # Python 3.12+ asks WMI first and starts the `ver` shell only when WMI fails.
    # These controls prove the evidence for that shell, so select the fallback.
    import platform

    platform._wmi = None


def _exercise_subprocess(mode):
    if mode == "late_numpy":
        import numpy

        _use_shell_version_query()

        # A source import alone need not query Windows. This public operation
        # calls platform.uname -> win32_ver using real NumPy frames. Its system
        # details stay in memory and never enter CI output or audit receipts.
        with redirect_stdout(StringIO()):
            numpy.show_runtime()
    if mode in {"ver", "deep_ver", "late_ver", "hard", "write_failure"}:
        import platform

        _use_shell_version_query()

        def version_at_depth(remaining):
            if remaining:
                return version_at_depth(remaining - 1)
            return platform.win32_ver()

        version_at_depth(80 if mode == "deep_ver" else 0)
    elif mode in {"other", "late_other"}:
        _held_other_command()


def _held_other_command():
    # Keep cmd and its console alive until the host has observed both owned
    # images. A short-lived `echo` races QueryFullProcessImageNameW on teardown.
    with subprocess.Popen(
        "echo synthetic&set /p synthetic=", shell=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
    ) as process:
        assert process.stdout.readline().strip() == b"synthetic"
        (Path.cwd() / "control-helper-ready").touch()
        try:
            if not _wait_for_marker("control-helper-finish"):
                raise RuntimeError("synthetic helper observation watchdog")
        finally:
            process.communicate(b"\n")


def main():
    mode = sys.argv[1]
    if mode in {"outer", "supervisor"}:
        executable = Path(sys.executable).with_name(
            "control-launcher.exe" if mode == "outer" else "control-application.exe"
        )
        next_mode = "supervisor" if mode == "outer" else "ver"
        return subprocess.call([str(executable), __file__, next_mode], creationflags=0x08000000)
    root = Path(__file__).resolve().parents[2]
    sys.path.insert(0, str(root / "src"))
    if mode == "write_failure":
        (Path(os.environ["METROLIZA_WINDOWS_RUNTIME_AUDIT_ROOT"]) / "event-01.json").touch()
    if mode == "blocked_install":
        def block_registration(event, _arguments):
            if event == "sys.addaudithook":
                raise RuntimeError("synthetic")
        sys.addaudithook(block_registration)
    runpy.run_path(str(root / "packaging/hooks/windows/rthooks/metroliza_rth_runtime_audit.py"))
    if mode.startswith("late_"):
        (Path.cwd() / "control-ready").touch()
        from metroliza.shared.diagnostic_runtime_audit import wait_for_host_ready
        wait_for_host_ready()
    _exercise_subprocess(mode)
    if mode == "hard":
        os._exit(9)
    if mode.startswith("late_"):
        # The first marker acknowledges readiness, not completion of the
        # post-ready helper operation. Keep the control alive for the host's
        # final owned-member observation before it releases the process.
        (Path.cwd() / "control-done").touch()
    else:
        (Path.cwd() / "control-ready").touch()
    return 0 if _wait_for_marker("control-finish") else 98


if __name__ == "__main__":
    raise SystemExit(main())
