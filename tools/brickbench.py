#!/usr/bin/env python3
"""Wrapper de compatibilité vers :mod:`legocad.brickbench`."""
import runpy
import sys
from pathlib import Path

_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

if __name__ == "__main__":
    runpy.run_module("legocad.brickbench", run_name="__main__", alter_sys=True)
else:
    from legocad import brickbench as _impl
    sys.modules[__name__] = _impl
