# -*- coding: utf-8 -*-
"""四品类零件候选统一探针：严格区分 found / none / error 三态，隔离单识别器异常。"""

from __future__ import annotations

from typing import Any


FAMILY_LABELS_CN = {
    "sheet": "钣金",
    "roller": "滚筒",
    "turned": "车削件",
    "tube": "方管",
}


def probe_part_detectors(analysis: Any) -> dict[str, Any]:
    """对同一份 DrawingAnalysis 依次运行四类识别器，互不阻断。

    返回::
        {
            "detectors": {
                "sheet": {"status": "found"|"none"|"error", "count": int|None, "reason": str|None},
                "roller": ...,
                "turned": ...,
                "tube": ...,
            },
            "recognition_errors": {"tube": "..."},
            "failure_reported": bool,
        }
    """
    detectors: dict[str, dict[str, Any]] = {}

    # 1. 钣金闭合外轮廓候选
    try:
        closed_count = sum(
            1
            for p in getattr(analysis, "profiles", ())
            if getattr(p, "closed", False) and not getattr(p, "is_bend", False)
        )
        if closed_count > 0:
            detectors["sheet"] = {"status": "found", "count": closed_count, "reason": None}
        else:
            detectors["sheet"] = {"status": "none", "count": 0, "reason": "未识别到闭合轮廓"}
    except Exception as exc:
        detectors["sheet"] = {"status": "error", "count": None, "reason": f"{type(exc).__name__}: {exc}"}

    # 2. 滚筒规格候选
    try:
        variants = tuple(getattr(analysis, "roller_variants", ()) or ())
        if variants:
            detectors["roller"] = {"status": "found", "count": len(variants), "reason": None}
        else:
            detectors["roller"] = {"status": "none", "count": 0, "reason": "未识别到滚筒规格标注"}
    except Exception as exc:
        detectors["roller"] = {"status": "error", "count": None, "reason": f"{type(exc).__name__}: {exc}"}

    # 3. 车削回转件候选
    try:
        import turned_part

        plans = turned_part.discover_turned_parts(analysis)
        if plans:
            detectors["turned"] = {"status": "found", "count": len(plans), "reason": None}
        else:
            detectors["turned"] = {"status": "none", "count": 0, "reason": "未识别到可用于车削旋转的闭合外形"}
    except Exception as exc:
        from turned_part import NoTurnedPartCandidateError

        if isinstance(exc, NoTurnedPartCandidateError):
            detectors["turned"] = {"status": "none", "count": 0, "reason": str(exc)}
        else:
            detectors["turned"] = {"status": "error", "count": None, "reason": f"{type(exc).__name__}: {exc}"}

    # 4. 方管/矩管候选
    try:
        import square_tube_part

        specs = square_tube_part.discover_square_tubes(analysis)
        if specs:
            detectors["tube"] = {"status": "found", "count": len(specs), "reason": None}
        else:
            detectors["tube"] = {"status": "none", "count": 0, "reason": "未识别到方管/矩管截面规格标注"}
    except Exception as exc:
        from square_tube_part import NoSquareTubeCandidateError

        if isinstance(exc, NoSquareTubeCandidateError):
            detectors["tube"] = {"status": "none", "count": 0, "reason": str(exc)}
        else:
            detectors["tube"] = {"status": "error", "count": None, "reason": f"{type(exc).__name__}: {exc}"}

    errors = {
        family: info["reason"]
        for family, info in detectors.items()
        if info["status"] == "error"
    }
    return {
        "detectors": detectors,
        "recognition_errors": errors,
        "failure_reported": bool(errors),
    }


def format_detector_lines(detectors: dict[str, dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for family in ("sheet", "roller", "turned", "tube"):
        info = detectors.get(family)
        if not isinstance(info, dict):
            continue
        label = FAMILY_LABELS_CN.get(family, family)
        st = info.get("status")
        if st == "found":
            lines.append(f"  {label}：已识别候选 {info.get('count', 0)} 项（found）")
        elif st == "none":
            lines.append(f"  {label}：无候选（none，{info.get('reason') or '0 项'}）")
        else:
            lines.append(
                f"  {label}：识别异常（error，原因：{info.get('reason') or '未知错误'}；未判定为无此零件）"
            )
    return lines
