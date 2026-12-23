"""Findings must match the diff whatever separator and text encoding the machine uses."""

import shutil
from pathlib import PureWindowsPath

import pytest

from reviewbench.execution.builtin import Ruff, _relative


def test_windows_path_matches_the_diff():
    folder = PureWindowsPath(r"C:\Temp\x")
    assert _relative(PureWindowsPath(r"C:\Temp\x\django\db\models.py"), folder) == "django/db/models.py"


@pytest.mark.skipif(not shutil.which("ruff"), reason="ruff is not installed")
def test_scanner_reads_non_latin_code():
    code = '# Привет, 你好\nprint(undefined_name)\n'
    diff = ("diff --git a/django/x.py b/django/x.py\n--- /dev/null\n+++ b/django/x.py\n@@ -0,0 +1,2 @@\n"
            "+# Привет, 你好\n+print(undefined_name)\n")
    found = Ruff().review({"diff": diff, "files_after": {"django/x.py": code}})["findings"]
    assert [(f["file"], f["line"], f["category"]) for f in found] == [("django/x.py", 2, "F821")]
