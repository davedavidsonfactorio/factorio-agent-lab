"""Backwards-compatible sibling-clone shim -> factorio_agent_lab.art.cycles_gpu."""
import importlib
import os
import sys

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
sys.modules[__name__] = importlib.import_module("factorio_agent_lab.art.cycles_gpu")
