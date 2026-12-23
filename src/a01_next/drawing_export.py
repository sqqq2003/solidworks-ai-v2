"""Drawing/export adapter aligned with roller drawing modules and native batch SLDDRW/PDF/BOM export."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

ALIGNED_MODULES = ("roller_drawing", "drawing_notes", "roller_spec")


def drawing_export_skeleton(
    plan: dict,
    *,
    batch_items: list[dict[str, Any]] | None = None,
    output_dir: str | Path | None = None,
    models_root: str | Path | None = None,
    sw_exe: str | Path | None = None,
    templates: dict[str, str | Path] | None = None,
    bom_template: str | Path | None = None,
) -> dict:
    src = Path(__file__).resolve().parents[1]
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    imported = []
    for name in ALIGNED_MODULES:
        module = __import__(name)
        imported.append(module.__name__)
    if batch_items is not None:
        if not (output_dir and models_root and sw_exe and templates and bom_template):
            raise ValueError("native batch drawing export requires output_dir, models_root, sw_exe, templates, and bom_template")
        from batch_drawing_export import export_batch_drawings

        manifest = export_batch_drawings(
            batch_items,
            output_dir,
            models_root=models_root,
            sw_exe=sw_exe,
            templates=templates,
            bom_template=bom_template,
        )
        outputs = [r["slddrw"] for r in manifest["items"] if r.get("slddrw")] + [r["pdf"] for r in manifest["items"] if r.get("pdf")]
        return {
            "status": manifest["status"],
            "track": "next",
            "aligned_modules": imported,
            "outputs": outputs,
            "dxf_written": False,
            "dwg_written": False,
            "slddrw_written": any(r.get("slddrw") for r in manifest["items"]),
            "pdf_written": any(r.get("pdf") for r in manifest["items"]),
            "cad_executed": True,
            "sw_live": "verified_on_windows_sw2025",
            "envelope_mm": dict(plan["target_envelope_mm"]),
            "batch_manifest": manifest,
            "manufacturing_approved": False,
        }
    return {
        "status": "scaffold",
        "track": "next",
        "aligned_modules": imported,
        "outputs": [],
        "dxf_written": False,
        "dwg_written": False,
        "slddrw_written": False,
        "cad_executed": False,
        "sw_live": "not_applicable_on_linux",
        "envelope_mm": dict(plan["target_envelope_mm"]),
        "note": "No drawing file is written. Roller drawing code stays in src/roller_drawing.py.",
    }
