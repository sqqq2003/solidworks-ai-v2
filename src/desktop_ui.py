"""Compatibility alias for the main interface now maintained in ui/desktop.py."""
from pathlib import Path
import sys

_root=Path(__file__).resolve().parents[1]
if str(_root) not in sys.path:sys.path.insert(0,str(_root))
from ui import desktop as _implementation

# Keep globals, theme state and patch targets identical for old importers.
sys.modules[__name__]=_implementation
