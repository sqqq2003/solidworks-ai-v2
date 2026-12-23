"""Compatibility import for the plate form maintained in ui/plate_variant.py."""
from pathlib import Path
import sys
_root=Path(__file__).resolve().parents[1]
if str(_root) not in sys.path:sys.path.insert(0,str(_root))
from ui import plate_variant as _implementation
sys.modules[__name__]=_implementation
