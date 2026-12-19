"""Backwards-compatible sibling-clone shim -> factorio_agent_lab.art.validate."""
import importlib
import os
import sys

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
if __name__ == "__main__":
    raise SystemExit(importlib.import_module("factorio_agent_lab.art.validate").main())
sys.modules[__name__] = importlib.import_module("factorio_agent_lab.art.validate")
