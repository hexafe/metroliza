from __future__ import annotations

import json
import os
from pathlib import Path
from queue import Empty, Queue
import signal
import subprocess
import sys
from threading import Thread
from zipfile import ZipFile

import pytest


ROOT = Path(__file__).resolve().parents[1]
REPORT_FIXTURE = ROOT / "tests/fixtures/pdf/cmm_smoke_fixture.pdf"
TIMEOUT = 30

# Loaded only by the child interpreter before running the real CLI with -m.
_EXTRACTION_GATE = """
import signal
import sys
from threading import Event
from zipfile import ZipExtFile

if sys.platform == "win32":
    # CTRL_BREAK can target a single process group. Give it Python's Ctrl+C
    # behavior so this test can deliver KeyboardInterrupt to just the child.
    signal.signal(signal.SIGBREAK, signal.default_int_handler)

original_read = ZipExtFile.read

def wait_during_extraction(member, size=-1):
    if member.name == "second.pdf":
        sys.__stderr__.write("extracting second.pdf\\n")
        sys.__stderr__.flush()
        gate = Event()
        # Return to Python periodically so Windows can dispatch the signal.
        while True:
            gate.wait(0.1)
    return original_read(member, size)

ZipExtFile.read = wait_during_extraction
"""


@pytest.mark.skipif(os.name not in {"posix", "nt"}, reason="requires process interrupts")
def test_archive_preflight_interrupt_leaves_no_files(tmp_path):
    interrupt = signal.SIGINT
    creation_flags = 0
    if os.name == "nt":
        from ctypes import c_ulong, windll

        if not windll.kernel32.GetConsoleProcessList((c_ulong * 1)(), 1):
            pytest.skip("CTRL_BREAK_EVENT requires an attached Windows console")
        interrupt = signal.CTRL_BREAK_EVENT
        creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP

    source_dir = tmp_path / "source"
    temp_dir = tmp_path / "temp"
    hooks = tmp_path / "hooks"
    for path in (source_dir, temp_dir, hooks):
        path.mkdir()
    (hooks / "sitecustomize.py").write_text(_EXTRACTION_GATE, encoding="utf-8")

    report_bytes = REPORT_FIXTURE.read_bytes()
    archive_path = source_dir / "reports.zip"
    with ZipFile(archive_path, "w") as archive:
        archive.writestr("first.pdf", report_bytes)
        archive.writestr("second.pdf", report_bytes)
    original_archive = archive_path.read_bytes()

    with subprocess.Popen(
        [sys.executable, "-B", "-m", "metroliza.app.cli", "preflight", str(archive_path), "--json"],
        cwd=source_dir,
        env={
            **{key: value for key, value in os.environ.items() if key != "PYTHONWARNINGS"},
            "PYTHONPATH": os.pathsep.join(
                part
                for part in (str(hooks), str(ROOT / "src"), os.environ.get("PYTHONPATH", ""))
                if part
            ),
            "TMPDIR": str(temp_dir),
            "TEMP": str(temp_dir),
            "TMP": str(temp_dir),
        },
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=creation_flags,
    ) as process:
        assert process.stderr is not None
        markers: Queue[bytes] = Queue()
        reader = Thread(target=lambda: markers.put(process.stderr.readline()), daemon=True)
        try:
            reader.start()
            try:
                marker = markers.get(timeout=TIMEOUT)
            except Empty:
                pytest.fail("CLI did not reach the archive extraction gate")
            assert marker.rstrip() == b"extracting second.pdf", marker

            # Prove the archive is partly extracted before delivering the interrupt.
            staged_first, = temp_dir.glob("*/first.pdf")
            assert staged_first.read_bytes() == report_bytes
            assert staged_first.with_name("second.pdf").stat().st_size == 0

            process.send_signal(interrupt)
            stdout, stderr = process.communicate(timeout=TIMEOUT)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=TIMEOUT)

    assert process.returncode == 130, (stdout, stderr)
    assert stderr == b""
    assert json.loads(stdout) == {
        "schema_version": 1,
        "command": "preflight",
        "status": "cancelled",
        "counts": None,
    }
    assert archive_path.read_bytes() == original_archive
    assert list(source_dir.iterdir()) == [archive_path]
    assert list(temp_dir.iterdir()) == []
