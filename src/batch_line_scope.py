# -*- coding: utf-8 -*-
"""特殊工艺文字空间作用域分析（只读证据）与同图无注记轮廓批量逐线签署回执。

近邻归属仅作为辅助证据供操作员一屏判断，绝不凭距离自动清除 special_line_text_requires_scope_review。
"""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any


def _point_to_bbox_distance(pt: tuple[float, float], bounds: tuple[float, float, float, float]) -> float:
    dx = max(bounds[0] - pt[0], 0.0, pt[0] - bounds[2])
    dy = max(bounds[1] - pt[1], 0.0, pt[1] - bounds[3])
    return math.hypot(dx, dy)


def analyze_special_note_spatial_scope(analysis, *, jobs=None) -> dict[str, Any]:
    """对整图中的特殊工艺说明（打码/焊接/反刀）做空间作用域聚类，区分含局部注记件与局部无注记件。"""
    from batch_export import discover_sheet_parts
    from cad_analyzer import primitive_bounds
    from drawing_notes import line_instruction_intent
    from line_note_context import point_segment_distance

    jobs = discover_sheet_parts(analysis) if jobs is None else tuple(jobs)
    part_rows: list[dict[str, Any]] = []
    for job in jobs:
        if job.text_frame:
            continue
        p_idx = job.profile_index
        bounds = primitive_bounds(analysis.profiles[p_idx])
        w = max(bounds[2] - bounds[0], 1e-6)
        h = max(bounds[3] - bounds[1], 1e-6)
        pad = min(220.0, max(120.0, max(w, h) * 0.25))
        bends = []
        for bi in job.bend_indices:
            if 0 <= bi < len(analysis.bend_lines) and len(analysis.bend_lines[bi].points) >= 2:
                bends.append(
                    (
                        bi,
                        (float(analysis.bend_lines[bi].points[0][0]), float(analysis.bend_lines[bi].points[0][1])),
                        (float(analysis.bend_lines[bi].points[-1][0]), float(analysis.bend_lines[bi].points[-1][1])),
                    )
                )
        part_rows.append(
            {
                "profile_index": p_idx,
                "profile": p_idx + 1,
                "label": job.label,
                "bounds": bounds,
                "pad_mm": pad,
                "bends": bends,
                "local_special_notes": [],
            }
        )

    positioned_texts_seen: set[str] = set()
    note_assignments: list[dict[str, Any]] = []

    for te in getattr(analysis, "text_entities", ()) or ():
        text = str(getattr(te, "text", "") or "").strip()
        if not text:
            continue
        intent = line_instruction_intent(text)
        if not intent:
            continue
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) for v in (te.x, te.y)):
            continue
        pt = (float(te.x), float(te.y))
        dists: list[tuple[float, float | None, dict[str, Any]]] = []
        for pr in part_rows:
            bbox_dist = _point_to_bbox_distance(pt, pr["bounds"])
            bend_dist = (
                min(point_segment_distance(pt, s, e) for _, s, e in pr["bends"])
                if pr["bends"]
                else None
            )
            dists.append((bbox_dist, bend_dist, pr))
        dists.sort(key=lambda item: (item[0], item[1] if item[1] is not None else float("inf"), item[2]["profile_index"]))

        nearest_info = None
        if dists:
            best_bbox_d, best_bend_d, best_pr = dists[0]
            second_bbox_d = dists[1][0] if len(dists) > 1 else None
            # 若文字位于零件包围盒内/扩展域内，或距次近零件明显更近，视为该零件局部注记证据；
            # 若存在多个距离接近的邻近件（second < best * 1.5 + 20），则所有进入其扩展域的候选均挂出警告。
            ambiguous = second_bbox_d is not None and second_bbox_d < max(best_bbox_d * 1.5 + 20.0, best_pr["pad_mm"])
            assigned_profiles: list[int] = []
            for bbox_d, bend_d, pr in dists:
                if bbox_d <= pr["pad_mm"] or pr["profile_index"] == best_pr["profile_index"]:
                    if bbox_d <= pr["pad_mm"] or (best_bbox_d <= pr["pad_mm"] and pr["profile_index"] == best_pr["profile_index"]):
                        assigned_profiles.append(pr["profile"])
                        note_entry = {
                            "text": text,
                            "instruction_hint": intent,
                            "position_mm": [round(pt[0], 3), round(pt[1], 3)],
                            "distance_to_profile_bbox_mm": round(bbox_d, 2),
                            "distance_to_nearest_bend_mm": None if bend_d is None else round(bend_d, 2),
                            "inside_or_adjacent": bbox_d <= pr["pad_mm"],
                            "ambiguous_nearest": ambiguous,
                        }
                        pr["local_special_notes"].append(note_entry)
                if len(assigned_profiles) > 0 and bbox_d > best_pr["pad_mm"] and not ambiguous:
                    break
            if assigned_profiles:
                positioned_texts_seen.add(text)
            # 若最近文字在所有扩展域外（例如很远的图外注记），仍记录最近候选但标记 inside_or_adjacent=False
            nearest_info = {
                "text": text,
                "instruction_hint": intent,
                "position_mm": [round(pt[0], 3), round(pt[1], 3)],
                "nearest_profile": best_pr["profile"],
                "nearest_label": best_pr["label"],
                "distance_to_profile_bbox_mm": round(best_bbox_d, 2),
                "distance_to_nearest_bend_mm": None if best_bend_d is None else round(best_bend_d, 2),
                "inside_or_adjacent": best_bbox_d <= best_pr["pad_mm"],
                "ambiguous_nearest": ambiguous,
                "assigned_profiles": assigned_profiles,
            }
            note_assignments.append(nearest_info)

    global_unpositioned: list[dict[str, Any]] = []
    seen_global: set[str] = set()
    for raw in getattr(analysis, "texts", ()) or ():
        txt = str(raw or "").strip()
        if not txt or txt in positioned_texts_seen or txt in seen_global:
            continue
        intent = line_instruction_intent(txt)
        if intent:
            seen_global.add(txt)
            global_unpositioned.append({"text": txt, "instruction_hint": intent})

    profiles_summary: dict[int, dict[str, Any]] = {}
    for pr in part_rows:
        local_notes = pr["local_special_notes"]
        has_local = bool(local_notes)
        has_global_only = bool(global_unpositioned)
        attention = (
            "local_special_note_review"
            if (has_local or has_global_only)
            else "no_local_special_note_confirm_needed"
        )
        competing_bends = [bi for bi, _, _ in pr["bends"]]
        line_ambiguities: list[dict[str, Any]] = []
        for note in local_notes:
            line_ambiguities.append(
                {
                    "note_text": note["text"],
                    "instruction_hint": note["instruction_hint"],
                    "scope": "local_positioned",
                    "ambiguous_nearest": bool(note.get("ambiguous_nearest")),
                    "competing_bend_indices": list(competing_bends),
                    "reason": (
                        "multi_line_target_ambiguous"
                        if len(competing_bends) > 1
                        else ("unlinked_text_requires_operator_confirmation" if competing_bends else "no_candidate_bend_line")
                    ),
                }
            )
        for gnote in global_unpositioned:
            line_ambiguities.append(
                {
                    "note_text": gnote["text"],
                    "instruction_hint": gnote["instruction_hint"],
                    "scope": "global_unpositioned",
                    "ambiguous_nearest": False,
                    "competing_bend_indices": list(competing_bends),
                    "reason": (
                        "multi_line_target_ambiguous"
                        if len(competing_bends) > 1
                        else ("unlinked_text_requires_operator_confirmation" if competing_bends else "no_candidate_bend_line")
                    ),
                }
            )
        profiles_summary[pr["profile_index"]] = {
            "profile_index": pr["profile_index"],
            "profile": pr["profile"],
            "label": pr["label"],
            "local_special_notes": local_notes,
            "has_local_special_note": has_local,
            "has_global_unpositioned_note": has_global_only,
            "line_ambiguities": line_ambiguities,
            "suggested_attention": attention,
        }

    return {
        "schema_version": 1,
        "scope_auto_approved": False,
        "proximity_is_evidence_not_proof": True,
        "positioned_special_note_count": len(note_assignments),
        "positioned_special_notes": note_assignments,
        "global_unpositioned_special_notes": global_unpositioned,
        "profiles": profiles_summary,
        "production_approved": False,
    }


def audit_profile_line_text_evidence(
    analysis,
    profile_index: int,
    *,
    callout_analysis: dict[str, Any] | None = None,
    spatial_scope: dict[str, Any] | None = None,
    bend_indices: tuple[int, ...] | list[int] | None = None,
) -> dict[str, Any]:
    """汇总单个轮廓内每条候选折弯线的文字依据与未解歧义（只读，不替操作员确认）。"""
    from cad_analyzer import primitive_bounds
    from drawing_notes import line_instruction_intent
    from line_note_context import point_segment_distance
    from line_role_review import candidate_indices

    indices = (
        tuple(int(i) for i in bend_indices)
        if bend_indices is not None
        else candidate_indices(analysis, profile_index)
    )
    scope = spatial_scope if spatial_scope is not None else analyze_special_note_spatial_scope(analysis)
    prof_scope = (scope.get("profiles") or {}).get(profile_index, {})
    callout_audit = callout_analysis or {}
    text_entries = list(callout_audit.get("entries") or [])

    x0, y0, _x1, _y1 = primitive_bounds(analysis.profiles[profile_index])
    has_any_special = False
    for text in getattr(analysis, "texts", ()):
        if isinstance(text, str) and text.strip() and line_instruction_intent(text):
            has_any_special = True
            break

    positioned_meta: list[tuple[str, list[float], list[float], Any]] = []
    for note in getattr(analysis, "text_entities", ()):
        text = note.text
        if not isinstance(text, str) or not text.strip():
            continue
        intent = line_instruction_intent(text)
        if intent:
            has_any_special = True
        if all(type(v) in (int, float) and math.isfinite(v) for v in (note.x, note.y)):
            positioned_meta.append(
                (text, [note.x, note.y], [note.x - x0, note.y - y0], intent)
            )

    line_reports: list[dict[str, Any]] = []
    for bi in indices:
        pts = analysis.bend_lines[bi].points
        start = list(pts[0])
        end = list(pts[-1])
        positioned = [
            {
                "text": text,
                "position_mm": point,
                "relative_position_mm": rel_point,
                "distance_to_line_mm": point_segment_distance(point, start, end),
                "instruction_hint": intent,
            }
            for text, point, rel_point, intent in positioned_meta
        ]
        positioned.sort(
            key=lambda note: (
                note["distance_to_line_mm"],
                note["text"],
                note["position_mm"],
            )
        )
        nearest = positioned[:5]
        special_near = [n for n in nearest if n.get("instruction_hint")]
        line_reports.append(
            {
                "bend_index": bi,
                "start_mm": start,
                "end_mm": end,
                "nearby_special_notes": special_near,
                "has_local_profile_special_note": bool(prof_scope.get("has_local_special_note")),
                "has_global_unpositioned_note": bool(prof_scope.get("has_global_unpositioned_note")),
                "has_any_text_evidence": bool(special_near or has_any_special or prof_scope.get("local_special_notes")),
            }
        )

    explicit_ambiguities = list(prof_scope.get("line_ambiguities") or [])
    for entry in text_entries:
        if entry.get("status") != "linked_candidate":
            explicit_ambiguities.append(
                {
                    "kind": "callout_" + str(entry.get("status", "unresolved")),
                    "source_texts": list(entry.get("source_texts") or ()),
                    "intent": entry.get("intent"),
                    "reasons": list(entry.get("ambiguity_reasons") or entry.get("pending") or ()),
                }
            )

    return {
        "schema_version": 1,
        "profile_index": profile_index,
        "profile": profile_index + 1,
        "lines": line_reports,
        "explicit_ambiguities": explicit_ambiguities,
        "has_unresolved_ambiguity": bool(explicit_ambiguities),
        "confirmed": False,
        "native_write_allowed": False,
    }


def save_batch_profile_reviews(
    analysis,
    profile_roles_map: dict[int, dict[int, str]],
    output_dir: str | Path,
    *,
    confirmed_by: str,
) -> list[dict[str, Any]]:
    """在同一批次目录中为多个已人工复核确认的轮廓原子写入逐线审核 JSON，并做整批校验。"""
    from batch_line_reviews import load_batch_line_reviews
    from drawing_review import atomic_json
    from line_role_review import make_line_role_review

    if not isinstance(confirmed_by, str) or not confirmed_by.strip():
        raise ValueError("批量签署逐线审核必须填写审核人姓名")
    if not isinstance(profile_roles_map, dict) or not profile_roles_map:
        raise ValueError("请先选择至少一个需要确认线用途的零件轮廓")

    target_dir = Path(output_dir).expanduser()
    if target_dir.is_symlink() or (hasattr(target_dir, "is_junction") and target_dir.is_junction()):
        raise ValueError(f"审核输出目录不能是符号链接：{target_dir}")
    target_dir.mkdir(parents=True, exist_ok=True)
    target_dir = target_dir.resolve()

    entries: list[dict[str, Any]] = []
    reviewer = confirmed_by.strip()
    for p_idx, roles in sorted(profile_roles_map.items()):
        if type(p_idx) is not int or p_idx < 0 or p_idx >= len(analysis.profiles):
            raise ValueError(f"轮廓索引无效：{p_idx}")
        review = make_line_role_review(
            analysis,
            p_idx,
            roles,
            confirmed=True,
            confirmed_by=reviewer,
        )
        out_path = target_dir / f"profile-{p_idx + 1}-line-review.json"
        if out_path.exists():
            raise FileExistsError(f"审核记录已存在，拒绝覆盖：{out_path}")
        atomic_json(out_path, review, exclusive=True)
        entries.append(
            {
                "profile": p_idx + 1,
                "path": str(out_path),
                "file_sha256": hashlib.sha256(out_path.read_bytes()).hexdigest(),
            }
        )

    load_batch_line_reviews(analysis, entries)
    return entries
