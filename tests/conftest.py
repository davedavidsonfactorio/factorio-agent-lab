import os
import shutil
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "workbench"))
sys.path.insert(0, os.path.join(ROOT, "workbench", "art"))
FIXTURES = os.path.join(ROOT, "tests", "fixtures")


def _has_factorio() -> bool:
    import common
    try:
        common.find_factorio()
        return True
    except FileNotFoundError:
        return False


HAS_FACTORIO = _has_factorio()
engine = pytest.mark.skipif(not HAS_FACTORIO, reason="Factorio binary not found (set FACTORIO_BIN)")
needs_lua = pytest.mark.skipif(shutil.which("lua") is None and shutil.which("lua5.2") is None, reason="lua not installed")


def pytest_collection_modifyitems(items):
    if HAS_FACTORIO:
        return
    skip_engine = pytest.mark.skip(reason="Factorio binary not found (set FACTORIO_BIN)")
    for item in items:
        if "engine" in item.keywords:
            item.add_marker(skip_engine)
