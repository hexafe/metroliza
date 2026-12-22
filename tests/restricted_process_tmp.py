"""A temporary folder that a process without administrator rights can use."""

import os
from pathlib import Path
import shutil
import tempfile

import pytest

from metroliza.shared.staging_directories import make_staging_directory


@pytest.fixture
def tmp_path(tmp_path):
    if os.name != "nt":
        yield tmp_path
        return
    # Pytest folders use mode 0o700. When tests run as administrator, Python 3.12.4+
    # closes such folders to the restricted processes that these tests start.
    folder = make_staging_directory(Path(tempfile.gettempdir()).resolve(), prefix="mz-restricted-")
    yield folder
    shutil.rmtree(folder, ignore_errors=True)
