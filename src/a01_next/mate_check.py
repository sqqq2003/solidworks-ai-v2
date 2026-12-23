"""Assembly mate check entry: offline mock by default, native SolidWorks solver when assembly_path is supplied."""

from __future__ import annotations

from pathlib import Path
from typing import Callable


def check_mates(
    plan: dict,
    checker: Callable[[dict], dict] | None = None,
    *,
    assembly_path: str | Path | None = None,
    sw_exe: str | Path | None = None,
) -> dict:
    if checker is not None:
        report = checker(plan)
        report.setdefault("sw_live", "not_applicable_on_linux")
        return report
    if assembly_path is not None and sw_exe is not None:
        from native_assembly_acceptance import check_native_assembly_mates

        return check_native_assembly_mates(plan, assembly_path=assembly_path, sw_exe=sw_exe)
    rows = []
    for row in plan.get("interface_checks", []):
        rows.append(
            {
                "parameter": row["parameter"],
                "rule": row["rule"],
                "mate_status": "not_checked",
                "reason": "mock scaffold; SolidWorks mate solve was not run",
            }
        )
    return {
        "status": "scaffold",
        "backend": "mock",
        "track": "next",
        "mates_solved": False,
        "cad_executed": False,
        "sw_live": "not_applicable_on_linux",
        "rows": rows,
        "note": "Interface list only. This is not a mate or motion pass.",
    }
