# -*- coding: utf-8 -*-
"""装配配合诊断与修复建议模块（F3 第一阶段：纯离线诊断与歧义保留）。

提供断裂/悬空配合检测、过约束/欠约束自由度诊断、干涉汇总、基于显式映射或几何签名的
修复候选生成。多候选歧义显式保留，绝不自动猜测，绝不静默删除配合。
"""
from __future__ import annotations

import math
from typing import Any


MATE_DOF_RANK: dict[str, int] = {
    "fixed": 6,
    "coincident": 1,
    "concentric": 4,
    "parallel": 2,
    "perpendicular": 1,
    "tangent": 1,
    "distance": 1,
    "angle": 1,
    "lock": 6,
}

MATE_ERROR_CATALOG: dict[str | int, dict[str, str]] = {
    5: {
        "code_name": "OverDefinedAssembly",
        "diagnosis": "配合与已有约束冲突，导致装配体过定义",
        "suggestion": "压缩或审查冗余配合，禁止自动静默删除",
    },
    "over_defined": {
        "code_name": "OverDefinedAssembly",
        "diagnosis": "配合存在过约束冲突，无法同时满足所有几何约束",
        "suggestion": "由工程师核对自由度后决定压缩或放宽哪条配合",
    },
    "dangling_reference": {
        "code_name": "DanglingReference",
        "diagnosis": "配合参考面、边线或基准轴已悬空失效",
        "suggestion": "通过显式实体映射表或几何签名匹配人工确认新参考实体",
    },
    "missing_entity": {
        "code_name": "MissingEntity",
        "diagnosis": "配合引用的参考实体在目标组件中不存在",
        "suggestion": "核对组件改型/重建后特征面命名变化并重新绑定参考",
    },
    "component_missing": {
        "code_name": "MissingComponent",
        "diagnosis": "配合引用的零部件实例在当前装配体中不存在",
        "suggestion": "先确认是否已删除或重命名该组件再处理相关配合",
    },
    "component_suppressed": {
        "code_name": "SuppressedComponent",
        "diagnosis": "配合引用的零部件处于压缩状态，约束暂时失效",
        "suggestion": "解除压缩组件或同步压缩关联配合",
    },
    "component_replaced": {
        "code_name": "ComponentReplaced",
        "diagnosis": "组件替换后原持久化参考实体失效",
        "suggestion": "对比新旧组件几何面/轴签名完成配合重建",
    },
    "unsolved": {
        "code_name": "UnsolvedMate",
        "diagnosis": "装配配合求解失败，可能因零件尺寸改型后几何位置无法贴合/对齐",
        "suggestion": "核对零件尺寸与距离/角度配合值是否矛盾",
    },
    0: {
        "code_name": "UnknownNativeMateError",
        "diagnosis": "SolidWorks 原生 AddMate5 返回错误码 0（未知失败），需核对参考类型与选区",
        "suggestion": "确认所选实体类型匹配配合约束，且两参考分属不同可配合组件",
    },
}


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值（不能为布尔或字符串）")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{label} 必须是有限数值")
    return num


def _normalize_entities(raw_entities: Any) -> dict[str, dict[str, Any]] | None:
    if raw_entities is None:
        return None
    if isinstance(raw_entities, dict):
        return {
            str(k): (dict(v) if isinstance(v, dict) else {"type": str(v)})
            for k, v in raw_entities.items()
        }
    if isinstance(raw_entities, list):
        result: dict[str, dict[str, Any]] = {}
        for item in raw_entities:
            if isinstance(item, dict) and item.get("name"):
                result[str(item["name"])] = dict(item)
            elif isinstance(item, str) and item.strip():
                result[item.strip()] = {}
        return result
    raise ValueError("组件 entities 必须是字典或列表")


def _summarize_interferences(assembly_state: dict[str, Any], active_comps: dict[str, dict[str, Any]]) -> dict[str, Any]:
    if "interferences" in assembly_state and assembly_state["interferences"] is not None:
        raw_hits = list(assembly_state["interferences"])
        nonzero: list[dict[str, Any]] = []
        for hit in raw_hits:
            vol = hit.get("volume_mm3")
            if vol is None and hit.get("volume_m3") is not None:
                vol = float(hit["volume_m3"]) * 1e9
            if vol is None or float(vol) > 0.0:
                nonzero.append(hit)
        return {
            "mode": "native_volume",
            "status": "interferences_detected" if nonzero else "passed",
            "interference_count": len(nonzero),
            "interferences": nonzero,
        }

    with_bbox = [
        {"id": cid, "bbox_mm": comp["bbox_mm"]}
        for cid, comp in active_comps.items()
        if comp.get("bbox_mm") is not None
    ]
    if len(with_bbox) >= 2:
        from ql5050px.assembly import interference

        aabb = interference(
            [{"id": cid, "bbox_mm": comp.get("bbox_mm")} for cid, comp in active_comps.items()]
        )
        hits = aabb["candidates"]
        return {
            "mode": "offline_aabb_heuristic",
            "status": "candidates_detected" if hits else "no_aabb_overlap_unverified_native",
            "interference_count": len(hits),
            "interferences": hits,
            "missing_geometry": aabb["missing_geometry"],
        }

    return {
        "mode": "unavailable",
        "status": "unverified",
        "interference_count": 0,
        "interferences": [],
    }


def diagnose_assembly_mates(
    assembly_state: dict[str, Any],
    *,
    replaced_components: list[str] | None = None,
    expected_dof: dict[str, int] | None = None,
) -> dict[str, Any]:
    """诊断装配体配合健康状态、断裂参考、过约束/欠约束自由度与干涉风险。"""
    if not isinstance(assembly_state, dict):
        raise ValueError("assembly_state 必须是字典")

    assembly_id = str(assembly_state.get("assembly_id") or "")
    raw_comps = assembly_state.get("components") or ()
    comp_map: dict[str, dict[str, Any]] = {}
    entities_by_comp: dict[str, dict[str, dict[str, Any]] | None] = {}
    for comp in raw_comps:
        cid = str(comp.get("id") or "")
        if not cid:
            raise ValueError("组件缺少非空 id")
        if cid in comp_map:
            raise ValueError(f"重复的组件 id: {cid!r}")
        comp_map[cid] = comp
        entities_by_comp[cid] = _normalize_entities(comp.get("entities"))

    replaced_set = set(replaced_components or assembly_state.get("replaced_components") or ())
    exp_dof = dict(expected_dof or {})

    raw_mates = assembly_state.get("mates") or ()
    seen_mates: set[str] = set()
    healthy_mates: list[dict[str, Any]] = []
    broken_mates: list[dict[str, Any]] = []
    over_constrained_details: list[dict[str, Any]] = []

    active_comps = {cid: c for cid, c in comp_map.items() if not c.get("suppressed")}
    adjacency: dict[str, set[str]] = {cid: set() for cid in active_comps}
    removed_dof: dict[str, int] = dict.fromkeys(active_comps, 0)

    for mate in raw_mates:
        mid = str(mate.get("id") or "")
        if not mid:
            raise ValueError("配合条目缺少非空 id")
        if mid in seen_mates:
            raise ValueError(f"重复的配合 id: {mid!r}")
        seen_mates.add(mid)

        if mate.get("suppressed"):
            continue

        mtype = str(mate.get("type") or "").lower()
        refs = list(mate.get("references") or ())
        broken_refs: list[dict[str, Any]] = []

        if len(refs) != 2:
            broken_refs.append(
                {
                    "issue": "invalid_reference_count",
                    "reason": f"配合 {mid} 需要 2 个参考实体，当前为 {len(refs)} 个",
                }
            )

        endpoint_comps: list[str] = []
        for idx, ref in enumerate(refs):
            cid = str(ref.get("component") or "")
            ent = str(ref.get("entity") or "")
            etype = ref.get("entity_type")
            endpoint_comps.append(cid)

            if cid not in comp_map:
                broken_refs.append(
                    {
                        "ref_index": idx,
                        "component": cid,
                        "entity": ent,
                        "entity_type": etype,
                        "issue": "component_missing",
                        "last_known_geometry": ref.get("last_known_geometry"),
                        "reason": f"引用组件 {cid!r} 不存在",
                    }
                )
                continue

            if comp_map[cid].get("suppressed"):
                broken_refs.append(
                    {
                        "ref_index": idx,
                        "component": cid,
                        "entity": ent,
                        "entity_type": etype,
                        "issue": "component_suppressed",
                        "last_known_geometry": ref.get("last_known_geometry"),
                        "reason": f"引用组件 {cid!r} 已处于压缩状态",
                    }
                )
                continue

            comp_ents = entities_by_comp.get(cid)
            ent_missing = bool(ref.get("missing")) or not ent or (comp_ents is not None and ent not in comp_ents)
            if ent_missing:
                issue_kind = "component_replaced" if cid in replaced_set else "missing_entity"
                broken_refs.append(
                    {
                        "ref_index": idx,
                        "component": cid,
                        "entity": ent,
                        "entity_type": etype,
                        "issue": issue_kind,
                        "last_known_geometry": ref.get("last_known_geometry"),
                        "reason": (
                            f"组件 {cid} 替换后参考实体 {ent!r} 已失效"
                            if cid in replaced_set
                            else f"组件 {cid} 中找不到参考实体 {ent!r}"
                        ),
                    }
                )

        if len(endpoint_comps) == 2 and endpoint_comps[0] == endpoint_comps[1] and endpoint_comps[0]:
            broken_refs.append(
                {
                    "issue": "same_component_mate",
                    "component": endpoint_comps[0],
                    "reason": f"配合 {mid} 两端指向同一组件 {endpoint_comps[0]!r}",
                }
            )

        err_code = mate.get("error_code")
        mate_status = str(mate.get("status") or "").lower()
        is_overdefined = (err_code == 5) or (mate_status == "over_defined")
        has_native_err = (err_code is not None and int(err_code) != 0) or (
            mate_status in {"broken", "dangling", "error", "unsolved", "over_defined"}
        )

        if broken_refs or has_native_err:
            if is_overdefined and not broken_refs:
                issue_key = "over_defined"
                reason = f"配合 {mid} 引发过定义约束冲突（error_code={err_code}）"
                over_constrained_details.append(
                    {
                        "kind": "mate_over_defined",
                        "mate_id": mid,
                        "components": endpoint_comps,
                        "error_code": err_code,
                        "reason": reason,
                    }
                )
            elif broken_refs:
                issue_key = broken_refs[0]["issue"]
                reason = "；".join(r["reason"] for r in broken_refs)
            else:
                issue_key = "unsolved"
                reason = f"配合 {mid} 求解失败（error_code={err_code}, status={mate_status}）"

            broken_mates.append(
                {
                    "id": mid,
                    "type": mtype,
                    "alignment": mate.get("alignment", 0),
                    "distance_mm": mate.get("distance_mm", 0.0),
                    "angle_deg": mate.get("angle_deg", 0.0),
                    "references": refs,
                    "error_code": err_code,
                    "issue": issue_key,
                    "broken_references": broken_refs,
                    "reason": reason,
                }
            )
            continue

        if mtype not in MATE_DOF_RANK:
            broken_mates.append(
                {
                    "id": mid,
                    "type": mtype,
                    "references": refs,
                    "issue": "unsupported_mate",
                    "broken_references": [],
                    "reason": f"不支持的配合类型：{mtype!r}",
                }
            )
            continue

        healthy_mates.append(
            {
                "id": mid,
                "type": mtype,
                "components": endpoint_comps,
            }
        )

        comp_a, comp_b = endpoint_comps[0], endpoint_comps[1]
        if comp_a in active_comps and comp_b in active_comps:
            adjacency[comp_a].add(comp_b)
            adjacency[comp_b].add(comp_a)
            a_fixed = bool(active_comps[comp_a].get("fixed"))
            b_fixed = bool(active_comps[comp_b].get("fixed"))
            if a_fixed and b_fixed:
                over_constrained_details.append(
                    {
                        "kind": "mate_between_two_fixed_components",
                        "mate_id": mid,
                        "components": [comp_a, comp_b],
                        "reason": f"配合 {mid} 连接两个固定组件 ({comp_a}, {comp_b})，形成冗余过约束",
                    }
                )
            else:
                moving = mate.get("moving")
                if not moving:
                    moving = comp_b if not b_fixed else comp_a
                if moving in removed_dof:
                    removed_dof[moving] += MATE_DOF_RANK[mtype]

    # 连通性与自由度检查
    anchored = {cid for cid, comp in active_comps.items() if comp.get("fixed")}
    reachable = set(anchored)
    frontier = list(anchored)
    while frontier:
        cur = frontier.pop()
        for nxt in adjacency[cur] - reachable:
            reachable.add(nxt)
            frontier.append(nxt)

    under_constrained: list[dict[str, Any]] = []
    for cid, comp in sorted(active_comps.items()):
        is_fixed = bool(comp.get("fixed"))
        rem_dof = 0 if is_fixed else max(0, 6 - removed_dof[cid])
        if not is_fixed and removed_dof[cid] > 6:
            over_constrained_details.append(
                {
                    "kind": "excess_removed_dof",
                    "component": cid,
                    "removed_dof": removed_dof[cid],
                    "reason": f"组件 {cid} 被施加了 {removed_dof[cid]} 个自由度约束（超过刚体 6 自由度），可能过约束",
                }
            )
        target_dof = exp_dof.get(cid, comp.get("expected_dof"))
        if cid not in reachable and not is_fixed:
            under_constrained.append(
                {
                    "component": cid,
                    "kind": "unanchored",
                    "estimated_dof": rem_dof,
                    "reason": f"组件 {cid} 未连接到任何固定基础件（悬空/欠约束）",
                }
            )
        elif target_dof is not None and rem_dof > int(target_dof):
            under_constrained.append(
                {
                    "component": cid,
                    "kind": "remaining_dof",
                    "estimated_dof": rem_dof,
                    "expected_dof": int(target_dof),
                    "reason": f"组件 {cid} 剩余自由度为 {rem_dof}，高于预期 {target_dof}（欠约束）",
                }
            )

    over_constrained = len(over_constrained_details) > 0
    has_non_overdefined_broken = any(m["issue"] != "over_defined" for m in broken_mates)

    if over_constrained and not has_non_overdefined_broken:
        status = "over_constrained"
    elif broken_mates or over_constrained or under_constrained:
        status = "needs_repair"
    else:
        status = "healthy"

    interference_summary = _summarize_interferences(assembly_state, active_comps)

    return {
        "schema_version": 1,
        "kind": "assembly_mate_diagnosis",
        "assembly_id": assembly_id,
        "total_mates": len(raw_mates),
        "healthy_count": len(healthy_mates),
        "healthy_mates": healthy_mates,
        "broken_mates": broken_mates,
        "over_constrained": over_constrained,
        "over_constrained_details": over_constrained_details,
        "under_constrained": under_constrained,
        "interference_summary": interference_summary,
        "status": status,
        "cad_executed": False,
        "production_approved": False,
    }


def _vec3_norm(vec: Any) -> tuple[float, float, float] | None:
    if not isinstance(vec, (list, tuple)) or len(vec) != 3:
        return None
    vals = [float(v) for v in vec]
    if not all(math.isfinite(v) for v in vals):
        return None
    norm = math.sqrt(vals[0] ** 2 + vals[1] ** 2 + vals[2] ** 2)
    if norm < 1e-12:
        return None
    return (vals[0] / norm, vals[1] / norm, vals[2] / norm)


def _match_geometry_signature(
    last_geom: dict[str, Any],
    comp_entities: dict[str, dict[str, Any]],
    expected_type: str | None,
    *,
    normal_tol: float,
    pos_tol_mm: float,
    radius_tol_mm: float,
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    ref_vec = _vec3_norm(last_geom.get("normal") or last_geom.get("axis"))
    ref_pos = last_geom.get("origin_mm") or last_geom.get("center_mm")
    ref_rad = last_geom.get("radius_mm")
    ref_geom_kind = last_geom.get("geometry")

    for ent_name, meta in sorted(comp_entities.items()):
        cand_type = meta.get("type")
        if expected_type and cand_type and cand_type != expected_type:
            continue
        if ref_geom_kind and meta.get("geometry") and meta.get("geometry") != ref_geom_kind:
            continue

        score = 1.0
        if ref_vec is not None:
            cand_vec = _vec3_norm(meta.get("normal") or meta.get("axis"))
            if cand_vec is None:
                continue
            dot = ref_vec[0] * cand_vec[0] + ref_vec[1] * cand_vec[1] + ref_vec[2] * cand_vec[2]
            if dot < 1.0 - normal_tol:
                continue
            score = min(score, dot)

        if ref_rad is not None:
            cand_rad = meta.get("radius_mm")
            if cand_rad is None:
                continue
            if abs(float(cand_rad) - float(ref_rad)) > radius_tol_mm:
                continue

        pos_dist = 0.0
        if ref_pos is not None:
            cand_pos = meta.get("origin_mm") or meta.get("center_mm")
            if cand_pos is None or len(cand_pos) != len(ref_pos):
                continue
            pos_dist = math.sqrt(sum((float(a) - float(b)) ** 2 for a, b in zip(ref_pos, cand_pos)))
            if pos_dist > pos_tol_mm:
                continue

        candidates.append(
            {
                "entity": ent_name,
                "entity_type": cand_type or expected_type,
                "score": round(score, 6),
                "position_delta_mm": round(pos_dist, 4),
                "source": "geometry_signature",
            }
        )

    return candidates


def propose_mate_repairs(
    assembly_state: dict[str, Any],
    diagnosis: dict[str, Any],
    *,
    replaced_entities_map: dict[Any, Any] | None = None,
    normal_tol: float = 0.02,
    pos_tol_mm: float = 5.0,
    radius_tol_mm: float = 0.2,
) -> dict[str, Any]:
    """根据配合诊断结果生成修复候选；存在多候选几何歧义时不自动猜测，完整保留人工选择。"""
    n_tol = _finite_number(normal_tol, "normal_tol")
    p_tol = _finite_number(pos_tol_mm, "pos_tol_mm")
    r_tol = _finite_number(radius_tol_mm, "radius_tol_mm")
    if min(n_tol, p_tol, r_tol) < 0:
        raise ValueError("配合修复匹配容差不能为负数")

    entities_by_comp: dict[str, dict[str, dict[str, Any]]] = {}
    for comp in assembly_state.get("components") or ():
        cid = str(comp.get("id") or "")
        entities_by_comp[cid] = _normalize_entities(comp.get("entities")) or {}

    rem_map = replaced_entities_map or {}
    repair_proposals: list[dict[str, Any]] = []
    auto_count = 0
    manual_count = 0
    ambiguous_count = 0

    for broken in diagnosis.get("broken_mates") or ():
        mid = broken["id"]
        b_refs = broken.get("broken_references") or []

        if not b_refs and broken.get("issue") == "over_defined":
            manual_count += 1
            repair_proposals.append(
                {
                    "mate_id": mid,
                    "action": "suppress_or_review_mate",
                    "auto_repairable": False,
                    "status": "engineering_review_required",
                    "reference_proposals": [],
                    "reason": "过定义约束冲突不可静默自动删除，请工程师审查自由度或确认压缩",
                }
            )
            continue

        if not b_refs:
            manual_count += 1
            repair_proposals.append(
                {
                    "mate_id": mid,
                    "action": "manual_review",
                    "auto_repairable": False,
                    "status": "manual_selection_required",
                    "reference_proposals": [],
                    "reason": broken.get("reason", "配合存在未解异常，需人工处理"),
                }
            )
            continue

        ref_props: list[dict[str, Any]] = []
        broken_by_idx = {r["ref_index"]: r for r in b_refs if "ref_index" in r}
        updated_refs: list[dict[str, Any]] = []
        mate_has_ambiguous = False
        mate_all_auto = True

        for idx, orig_ref in enumerate(broken.get("references") or ()):
            if idx not in broken_by_idx:
                updated_refs.append(dict(orig_ref))
                continue

            b_ref = broken_by_idx[idx]
            cid = str(b_ref.get("component") or "")
            old_ent = str(b_ref.get("entity") or "")
            etype = b_ref.get("entity_type")
            comp_ents = entities_by_comp.get(cid, {})

            mapped_new: str | None = None
            if (cid, old_ent) in rem_map:
                mapped_new = str(rem_map[(cid, old_ent)])
            elif isinstance(rem_map.get(cid), dict) and old_ent in rem_map[cid]:
                mapped_new = str(rem_map[cid][old_ent])

            if mapped_new is not None:
                ent_meta = comp_ents.get(mapped_new)
                if ent_meta is not None and (not etype or not ent_meta.get("type") or ent_meta.get("type") == etype):
                    cand = {
                        "entity": mapped_new,
                        "entity_type": etype or ent_meta.get("type"),
                        "source": "explicit_mapping",
                    }
                    ref_props.append(
                        {
                            "ref_index": idx,
                            "component": cid,
                            "old_entity": old_ent,
                            "status": "unambiguous_candidate",
                            "auto_repairable": True,
                            "selected_entity": mapped_new,
                            "candidates": [cand],
                        }
                    )
                    new_ref = dict(orig_ref)
                    new_ref["entity"] = mapped_new
                    new_ref.pop("missing", None)
                    updated_refs.append(new_ref)
                    continue

                mate_all_auto = False
                ref_props.append(
                    {
                        "ref_index": idx,
                        "component": cid,
                        "old_entity": old_ent,
                        "status": "manual_selection_required",
                        "auto_repairable": False,
                        "selected_entity": None,
                        "candidates": [],
                        "reason": f"显式映射目标 {mapped_new!r} 在组件 {cid} 中不存在或类型不匹配",
                    }
                )
                updated_refs.append(dict(orig_ref))
                continue

            last_geom = b_ref.get("last_known_geometry")
            if isinstance(last_geom, dict) and comp_ents:
                matches = _match_geometry_signature(
                    last_geom,
                    comp_ents,
                    etype,
                    normal_tol=n_tol,
                    pos_tol_mm=p_tol,
                    radius_tol_mm=r_tol,
                )
                if len(matches) == 1:
                    sel = matches[0]["entity"]
                    ref_props.append(
                        {
                            "ref_index": idx,
                            "component": cid,
                            "old_entity": old_ent,
                            "status": "unambiguous_candidate",
                            "auto_repairable": True,
                            "selected_entity": sel,
                            "candidates": matches,
                        }
                    )
                    new_ref = dict(orig_ref)
                    new_ref["entity"] = sel
                    new_ref.pop("missing", None)
                    updated_refs.append(new_ref)
                    continue
                if len(matches) >= 2:
                    mate_all_auto = False
                    mate_has_ambiguous = True
                    ref_props.append(
                        {
                            "ref_index": idx,
                            "component": cid,
                            "old_entity": old_ent,
                            "status": "ambiguous_candidates",
                            "auto_repairable": False,
                            "selected_entity": None,
                            "candidates": matches,
                            "reason": f"组件 {cid} 存在 {len(matches)} 个几何特征相近的候选实体，禁止自动猜测",
                        }
                    )
                    updated_refs.append(dict(orig_ref))
                    continue

            mate_all_auto = False
            ref_props.append(
                {
                    "ref_index": idx,
                    "component": cid,
                    "old_entity": old_ent,
                    "status": "manual_selection_required",
                    "auto_repairable": False,
                    "selected_entity": None,
                    "candidates": [],
                    "reason": f"未找到 {cid}.{old_ent} 的唯一替代实体，需人工选择参考",
                }
            )
            updated_refs.append(dict(orig_ref))

        if len(updated_refs) != 2:
            mate_all_auto = False

        if mate_all_auto:
            auto_count += 1
            prop_status = "unambiguous_candidate"
            suggested_mate = {
                "id": mid,
                "type": broken["type"],
                "alignment": broken.get("alignment", 0),
                "distance_mm": broken.get("distance_mm", 0.0),
                "angle_deg": broken.get("angle_deg", 0.0),
                "references": updated_refs,
            }
        else:
            manual_count += 1
            if mate_has_ambiguous:
                ambiguous_count += 1
                prop_status = "ambiguous_candidates"
            else:
                prop_status = "manual_selection_required"
            suggested_mate = None

        repair_proposals.append(
            {
                "mate_id": mid,
                "action": "repair_mate" if mate_all_auto else "manual_review",
                "auto_repairable": mate_all_auto,
                "status": prop_status,
                "reference_proposals": ref_props,
                "suggested_mate": suggested_mate,
            }
        )

    if not repair_proposals:
        overall_status = "no_repairs_needed"
    elif ambiguous_count > 0 or manual_count > 0:
        overall_status = "review_required"
    else:
        overall_status = "candidates_ready_for_confirmation"

    return {
        "schema_version": 1,
        "kind": "mate_repair_proposals",
        "assembly_id": diagnosis.get("assembly_id", ""),
        "repair_proposals": repair_proposals,
        "auto_repairable_count": auto_count,
        "manual_review_count": manual_count,
        "ambiguous_count": ambiguous_count,
        "status": overall_status,
        "cad_executed": False,
        "production_approved": False,
    }


def format_mate_diagnosis_report(
    diagnosis: dict[str, Any],
    proposals: dict[str, Any] | None = None,
) -> str:
    """将配合诊断与修复候选结果格式化为中文报告。"""
    lines = [
        "═" * 52,
        f"  装配配合诊断报告 — {diagnosis.get('assembly_id', '')}",
        "═" * 52,
        f"诊断状态：{diagnosis.get('status', '')}",
        f"配合总数：{diagnosis.get('total_mates', 0)}（健康 {diagnosis.get('healthy_count', 0)}，异常 {len(diagnosis.get('broken_mates', []))}）",
        f"过约束：{diagnosis.get('over_constrained', False)}",
        f"欠约束组件数：{len(diagnosis.get('under_constrained', []))}",
        f"干涉检查：{diagnosis.get('interference_summary', {}).get('status', 'unverified')}",
    ]

    if diagnosis.get("broken_mates"):
        lines.extend(["", "── 断裂/异常配合 ──"])
        for bm in diagnosis["broken_mates"]:
            lines.append(f"  ✗ {bm['id']} ({bm['type']}): {bm['reason']}")

    if diagnosis.get("over_constrained_details"):
        lines.extend(["", "── 过约束明细 ──"])
        for oc in diagnosis["over_constrained_details"]:
            lines.append(f"  ! {oc['reason']}")

    if diagnosis.get("under_constrained"):
        lines.extend(["", "── 欠约束明细 ──"])
        for uc in diagnosis["under_constrained"]:
            lines.append(f"  ? {uc['reason']}")

    if proposals and proposals.get("repair_proposals"):
        lines.extend(["", "── 修复建议汇总 ──"])
        for prop in proposals["repair_proposals"]:
            lines.append(
                f"  [{prop['status']}] {prop['mate_id']} → {prop['action']} "
                f"(可自动={prop['auto_repairable']})"
            )

    lines.extend(
        [
            "",
            f"CAD 已执行：{diagnosis.get('cad_executed', False)}",
            f"投产批准：{diagnosis.get('production_approved', False)}",
            "═" * 52,
        ]
    )
    return "\n".join(lines)
