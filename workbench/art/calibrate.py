"""Backwards-compatible sibling-clone shim -> factorio_agent_lab.art.calibrate."""
import importlib
import os
import sys

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)
if __name__ == "__main__":
    import runpy
    runpy.run_module("factorio_agent_lab.art.calibrate", run_name="__main__")
else:
    sys.modules[__name__] = importlib.import_module("factorio_agent_lab.art.calibrate")
