import os
import shutil
import subprocess

from conftest import ROOT, needs_lua


@needs_lua
def test_guard_pure_lua():
    lua = shutil.which("lua5.2") or shutil.which("lua")
    p = subprocess.run([lua, os.path.join("tests", "lua", "test_guard.lua")], cwd=ROOT, capture_output=True, text=True)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "all guard tests passed" in p.stdout
