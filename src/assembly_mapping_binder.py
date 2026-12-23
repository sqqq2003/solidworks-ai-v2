# -*- coding: utf-8 -*-
"""A01 / QL-5050PX 客户真实装配主模型只读扫描与 customer-mapping-receipt 绑定工作流。"""

from __future__ import annotations

import base64
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from drawing_review import atomic_json
from sw_api.mapping import load_mappings

ROOT = Path(__file__).resolve().parents[1]


def file_hash(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def digest(value: Any) -> str:
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def load_pending_machine_parameters(
    machine: str = "A01", *, spec_path: str | Path | None = None
) -> list[dict[str, Any]]:
    """列出指定机型当前处于 pending_mapping 的真实装配待绑定参数。"""
    key = str(machine or "").strip().upper()
    rows: list[dict[str, Any]] = []
    if key == "A01":
        from a01_parametric.config import load_spec

        spec = load_spec(Path(spec_path) if spec_path else None)
        for name, node in sorted((spec.get("parametric_graph") or {}).items()):
            if node.get("kind") != "pending_mapping":
                continue
            rows.append(
                {
                    "parameter": name,
                    "machine": "A01",
                    "subsystem": str(node.get("subsystem", "")),
                    "unit": str(node.get("unit", "mm")),
                    "mapping_id": str(node.get("mapping_id") or f"A01.{name}"),
                    "depends_on": list(node.get("depends_on") or ()),
                    "preserve_interface": node.get("preserve_interface"),
                    "equation_name": node.get("equation_name"),
                    "meaning": str(node.get("meaning", "")),
                    "status": "pending_mapping",
                }
            )
        return rows
    if key == "QL-5050PX":
        from ql5050px.parameters import MODULES, build_plan

        plan = build_plan()
        sub_by_param: dict[str, str] = {}
        for sub, names in MODULES.items():
            for n in names:
                sub_by_param[n] = sub
        for name, reg in sorted((plan.get("parameter_register") or {}).items()):
            if reg.get("status") != "pending_mapping":
                continue
            unit = str(reg.get("unit", "mm"))
            if unit not in {"mm", "m", "deg", "count"}:
                continue
            sub = sub_by_param.get(name, "allowance")
            rows.append(
                {
                    "parameter": name,
                    "machine": "QL-5050PX",
                    "subsystem": sub,
                    "unit": unit,
                    "mapping_id": f"QL-5050PX.{sub}.{name}",
                    "depends_on": list(reg.get("depends_on") or ()),
                    "preserve_interface": "齿形/轴径/轴承接口须手工核对" if sub in {"interfaces", "purchased"} else None,
                    "equation_name": None,
                    "meaning": f"QL-5050PX {sub} 模块待映射实机参数",
                    "status": "pending_mapping",
                }
            )
        return rows
    raise ValueError(f"不支持的机型映射目标：{machine!r}（仅支持 A01 / QL-5050PX）")


def _safe_split_dim_full_name(full_name: str) -> tuple[str, str]:
    pieces = [p.strip() for p in str(full_name or "").split("@") if p.strip()]
    if len(pieces) >= 2:
        return pieces[1], pieces[0]
    if len(pieces) == 1:
        return "Model", pieces[0]
    return "", ""


def _read_model_equations(model: Any, doc_name: str, cfg_name: str, sw: Any, module: Any) -> list[dict[str, Any]]:
    equations: list[dict[str, Any]] = []
    try:
        raw_eq = sw._com_read(model, "GetEquationMgr")
        if raw_eq is None:
            return equations
        eq_mgr = sw._as_interface(module, raw_eq, "IEquationMgr")
        count = min(int(eq_mgr.GetCount()), 512)
        for idx in range(count):
            raw_text = str(eq_mgr.Equation(idx) or "").strip()
            if not raw_text:
                continue
            lhs, rhs = raw_text, ""
            if "=" in raw_text:
                left, right = raw_text.split("=", 1)
                lhs = left.strip().strip('"')
                rhs = right.strip()
            equations.append(
                {
                    "document": doc_name,
                    "configuration": cfg_name,
                    "index": idx,
                    "lhs": lhs,
                    "rhs": rhs,
                    "raw": raw_text,
                }
            )
    except Exception:
        pass
    return equations


def _iter_features_with_subs(model: Any, sw: Any, module: Any, max_features: int = 1024) -> list[Any]:
    roots = list(sw._features(model, module))
    result: list[Any] = []
    seen_keys: set[tuple[str, str]] = set()

    def _feat_key(feat: Any) -> tuple[str, str] | None:
        try:
            name = str(sw._com_read(feat, "Name") or "")
            kind = str(sw._com_read(feat, "GetTypeName2") or "")
            return (kind, name) if name else None
        except Exception:
            return None

    def _walk(feat: Any, depth: int = 0) -> None:
        if feat is None or len(result) >= max_features or depth > 4:
            return
        key = _feat_key(feat)
        if key is not None:
            if key in seen_keys:
                return
            seen_keys.add(key)
        result.append(feat)
        if hasattr(feat, "GetFirstSubFeature"):
            try:
                sub = feat.GetFirstSubFeature()
            except Exception:
                sub = None
            sub_steps = 0
            while sub is not None and sub_steps < 128 and len(result) < max_features:
                sub_steps += 1
                sub_i = sw._as_interface(module, sub, "IFeature")
                _walk(sub_i, depth + 1)
                try:
                    sub = sub_i.GetNextSubFeature() if hasattr(sub_i, "GetNextSubFeature") else None
                except Exception:
                    break

    for root in roots:
        if len(result) >= max_features:
            break
        _walk(root, 0)
    return result


def _read_model_dimensions(model: Any, doc_name: str, cfg_name: str, sw: Any, module: Any) -> list[dict[str, Any]]:
    dims: list[dict[str, Any]] = []
    seen: set[str] = set()
    feature_references: dict[str, str | None] = {}

    def feature_reference(name):
        if name not in feature_references:
            feature_references[name] = None
            try:
                feature = features_by_name.get(name)
                extension = sw._as_interface(module, sw._com_read(model, 'Extension'), 'IModelDocExtension')
                raw = extension.GetPersistReference3(feature) if feature is not None else None
                if raw:
                    token = bytes(raw)
                    resolved, status = extension.GetObjectByPersistReference3(token, 0)
                    if status == 0 and resolved is not None:
                        resolved_feature = sw._as_interface(module, resolved, 'IFeature')
                        if sw._com_read(resolved_feature, 'Name') == name:
                            feature_references[name] = base64.b64encode(token).decode('ascii')
            except Exception:
                # Optional native evidence must not discard a readable dimension.
                pass
        return feature_references[name]

    try:
        features = _iter_features_with_subs(model, sw, module, max_features=1024)
        features_by_name = {}
        for feature in features:
            try:
                features_by_name[str(sw._com_read(feature, 'Name'))] = feature
            except Exception:
                continue
        for feat in features:
            disp = sw._com_read(feat, "GetFirstDisplayDimension")
            steps = 0
            while disp is not None and steps < 128:
                steps += 1
                disp_arg = disp
                try:
                    disp_i = sw._as_interface(module, disp, "IDisplayDimension")
                    disp_arg = disp_i
                    dim_raw = disp_i.GetDimension2(0)
                    if dim_raw is not None:
                        dim_i = sw._as_interface(module, dim_raw, "IDimension")
                        full_name = str(sw._com_read(dim_i, "FullName") or "").strip()
                        if full_name and full_name not in seen:
                            seen.add(full_name)
                            dim_type = int(sw._com_read(dim_i, "GetType"))
                            sys_val = float(sw._com_read(dim_i, "SystemValue"))
                            if math.isfinite(sys_val):
                                feature_name, dim_name = _safe_split_dim_full_name(full_name)
                                if dim_type == 0:
                                    unit, value = "mm", round(sys_val * 1000.0, 6)
                                elif dim_type == 1:
                                    unit, value = "deg", round(math.degrees(sys_val), 6)
                                else:
                                    unit, value = "count", round(sys_val, 6)
                                dims.append(
                                    {
                                        "document": doc_name,
                                        "configuration": cfg_name,
                                        "feature": feature_name,
                                        "dimension": dim_name,
                                        "full_name": full_name,
                                        "feature_persistent_reference": feature_reference(feature_name),
                                        "value": value,
                                        "unit": unit,
                                    }
                                )
                except Exception:
                    pass
                nxt = None
                if hasattr(feat, "GetNextDisplayDimension"):
                    try:
                        nxt = feat.GetNextDisplayDimension(disp_arg)
                    except TypeError:
                        nxt = sw._com_read(feat, "GetNextDisplayDimension")
                    except Exception:
                        nxt = None
                disp = nxt
    except Exception:
        pass
    return dims


def _collect_dependency_files(app: Any, model: Any, asm_file: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw_tokens: Any = None
    for getter in (
        lambda: model.GetDependencies2(True, True, False) if hasattr(model, "GetDependencies2") else None,
        lambda: app.GetDependencies2(str(asm_file), True, True, False) if hasattr(app, "GetDependencies2") else None,
    ):
        try:
            cand = getter()
        except Exception:
            cand = None
        if cand:
            raw_tokens = list(cand)
            break
    deps: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    if not raw_tokens:
        return deps, missing
    tokens = [str(t or "").strip() for t in raw_tokens]
    seen_paths: set[str] = set()
    idx = 0
    while idx < len(tokens):
        name_tok = tokens[idx]
        path_tok = tokens[idx + 1] if idx + 1 < len(tokens) else ""
        if path_tok and (":" in path_tok or "\\" in path_tok or "/" in path_tok or Path(path_tok).suffix.casefold() in {".sldprt", ".sldasm", ".slddrw"}):
            idx += 2
        elif ":" in name_tok or "\\" in name_tok or "/" in name_tok:
            path_tok = name_tok
            name_tok = Path(path_tok).name
            idx += 1
        else:
            idx += 1
            continue
        if not path_tok or path_tok in seen_paths:
            continue
        seen_paths.add(path_tok)
        exists = False
        try:
            exists = Path(path_tok).is_file()
        except OSError:
            exists = False
        row = {"name": name_tok or Path(path_tok).name, "path": path_tok, "file_exists": exists}
        deps.append(row)
        if not exists:
            missing.append({"name": row["name"], "path": path_tok})
    return deps, missing


def inspect_assembly_master_readonly(
    assembly_path: str | Path,
    *,
    sw_exe: str | Path | None = None,
    active_session: tuple[Any, Any, Any] | None = None,
    max_component_docs: int = 250,
    reuse_existing: bool = False,
) -> dict[str, Any]:
    """严格以 Silent+ReadOnly 模式打开装配主模型采集配置/引用/尺寸/方程，绝不执行任何写入或保存。"""
    asm_file = Path(assembly_path).expanduser().resolve(strict=True)
    if asm_file.suffix.casefold() != ".sldasm":
        raise ValueError("装配映射扫描仅支持 .SLDASM 文件")
    source_sha_before = file_hash(asm_file)

    import solidworks_generator as sw
    from owned_document_lifetime import adopt_leased_reference_documents
    from part_verification import read_active_configuration_name
    from sw_owned_launch import owned_solidworks, select_sw_session
    from sw_session import close_owned_document, current_lease, run_on_task_sta

    def _adopt_all_asm_refs(lease: Any, app: Any) -> None:
        for _ in range(16):
            try:
                res = adopt_leased_reference_documents(lease, app)
            except Exception:
                break
            if not getattr(res, "note_titles", ()):
                break

    def _inspect_with_app(app: Any, module: Any, lease: Any) -> dict[str, Any]:
        # swDocASSEMBLY=2, swOpenDocOptions_Silent(1) | swOpenDocOptions_ReadOnly(2) = 3
        opened = app.OpenDoc6(str(asm_file), 2, 3, "", 0, 0)
        open_errors = 0
        open_warnings = 0
        if isinstance(opened, tuple):
            raw = opened[0] if len(opened) > 0 else None
            open_errors = int(opened[1]) if len(opened) > 1 and opened[1] is not None else 0
            open_warnings = int(opened[2]) if len(opened) > 2 and opened[2] is not None else 0
        else:
            raw = opened
        if raw is None:
            raise RuntimeError(f"无法以只读方式打开装配主模型：{asm_file}")
        model = sw._as_interface(module, raw, "IModelDoc2")
        title = str(sw._com_read(model, "GetTitle"))
        lease.note_owned_document(title, handle_id=id(raw))
        _adopt_all_asm_refs(lease, app)
        try:
            opened_path = Path(str(sw._com_read(model, "GetPathName"))).resolve()
            if opened_path != asm_file:
                raise RuntimeError("打开的装配路径与输入不一致")
            cfg_names = [str(c) for c in (sw._com_read(model, "GetConfigurationNames") or ())]
            try:
                active_cfg = read_active_configuration_name(model, sw) or ""
            except Exception:
                active_cfg = ""
            if not active_cfg:
                cfg_obj = sw._com_read(model, "GetActiveConfiguration")
                active_cfg = str(getattr(cfg_obj, "Name", "") or (cfg_names[0] if cfg_names else "默认"))
            equations: list[dict[str, Any]] = []
            dimensions: list[dict[str, Any]] = []
            equations.extend(_read_model_equations(model, asm_file.name, active_cfg, sw, module))
            dimensions.extend(_read_model_dimensions(model, asm_file.name, active_cfg, sw, module))

            _, missing_dependency_files = _collect_dependency_files(app, model, asm_file)

            components: list[dict[str, Any]] = []
            unresolved_references: list[dict[str, Any]] = []
            seen_comp_docs: set[str] = set()
            resolved_count = 0
            lightweight_count = 0
            suppressed_count = 0
            virtual_count = 0
            assembly_box_mm: list[float] | None = None
            assembly_envelope_mm: list[float] | None = None
            try:
                asm_doc = sw._as_interface(module, raw, "IAssemblyDoc")
                try:
                    raw_box = asm_doc.GetBox(0) if hasattr(asm_doc, "GetBox") else None
                    if raw_box is not None:
                        box_vals = [float(v) * 1000.0 for v in raw_box]
                        if len(box_vals) == 6 and all(math.isfinite(v) for v in box_vals):
                            env = [round(box_vals[i + 3] - box_vals[i], 4) for i in range(3)]
                            if any(v > 0.0 for v in env):
                                assembly_box_mm = [round(v, 4) for v in box_vals]
                                assembly_envelope_mm = env
                except Exception:
                    pass

                raw_comps = list(asm_doc.GetComponents(False) or ())
                for rc in raw_comps:
                    try:
                        comp = sw._as_interface(module, rc, "IComponent2")
                        comp_name = str(sw._com_read(comp, "Name2") or "")
                        ref_cfg = str(sw._com_read(comp, "ReferencedConfiguration") or active_cfg)
                        comp_path_raw = str(sw._com_read(comp, "GetPathName") or "")
                        comp_doc_name = Path(comp_path_raw).name if comp_path_raw else comp_name
                        suppressed = bool(comp.IsSuppressed()) if hasattr(comp, "IsSuppressed") else False
                        supp_state = 0 if suppressed else 2
                        if hasattr(comp, "GetSuppression2"):
                            try:
                                supp_state = int(comp.GetSuppression2())
                                suppressed = supp_state == 0
                            except Exception:
                                pass
                        is_virtual = "^" in comp_name
                        if hasattr(comp, "IsVirtual"):
                            try:
                                is_virtual = bool(sw._com_read(comp, "IsVirtual"))
                            except Exception:
                                pass
                        file_exists = True if is_virtual else False
                        if not is_virtual and comp_path_raw:
                            try:
                                file_exists = Path(comp_path_raw).is_file()
                            except OSError:
                                file_exists = False
                        raw_cmodel = None
                        if not suppressed:
                            try:
                                raw_cmodel = comp.GetModelDoc2()
                            except Exception:
                                raw_cmodel = None

                        if is_virtual:
                            virtual_count += 1
                        if suppressed:
                            suppressed_count += 1
                        elif supp_state == 1:
                            lightweight_count += 1
                        elif raw_cmodel is not None:
                            resolved_count += 1

                        if not is_virtual:
                            unres_reason = None
                            if comp_path_raw and not file_exists:
                                unres_reason = "missing_file_on_disk"
                            elif not comp_path_raw and raw_cmodel is None:
                                unres_reason = "empty_component_path"
                            elif not suppressed and raw_cmodel is None:
                                unres_reason = "unsuppressed_model_not_loaded"
                            if unres_reason is not None:
                                unresolved_references.append(
                                    {
                                        "name": comp_name,
                                        "document": comp_doc_name,
                                        "referenced_path": comp_path_raw,
                                        "configuration": ref_cfg,
                                        "suppression_state": supp_state,
                                        "suppressed": suppressed,
                                        "file_exists": file_exists,
                                        "reason": unres_reason,
                                    }
                                )

                        components.append(
                            {
                                "name": comp_name,
                                "document": comp_doc_name,
                                "referenced_path": comp_path_raw,
                                "configuration": ref_cfg,
                                "suppressed": suppressed,
                                "suppression_state": supp_state,
                                "is_virtual": is_virtual,
                                "file_exists": file_exists,
                                "resolved": raw_cmodel is not None,
                            }
                        )
                        if not suppressed and raw_cmodel is not None and len(seen_comp_docs) < max_component_docs:
                            cmodel = sw._as_interface(module, raw_cmodel, "IModelDoc2")
                            cm_title = str(sw._com_read(cmodel, "GetTitle") or "")
                            if cm_title and cm_title not in getattr(lease, "foreign_titles", ()):
                                lease.note_owned_document(cm_title, handle_id=id(raw_cmodel))
                            doc_key = comp_path_raw or comp_doc_name
                            if comp_doc_name and doc_key not in seen_comp_docs:
                                seen_comp_docs.add(doc_key)
                                equations.extend(_read_model_equations(cmodel, comp_doc_name, ref_cfg, sw, module))
                                dimensions.extend(_read_model_dimensions(cmodel, comp_doc_name, ref_cfg, sw, module))
                    except Exception:
                        continue
            except Exception:
                pass
            _adopt_all_asm_refs(lease, app)
        finally:
            close_owned_document(lease, app, title)
            for extra_title in list(lease.owned_docs):
                close_owned_document(lease, app, extra_title)

        source_sha_after = file_hash(asm_file)
        if source_sha_after != source_sha_before:
            raise RuntimeError("只读扫描后发现主装配体文件哈希发生变化，已终止。")

        snap = {
            "schema_version": 1,
            "kind": "assembly_master_snapshot",
            "assembly_path": str(asm_file),
            "assembly_name": asm_file.name,
            "source_sha256_before": source_sha_before,
            "source_sha256_after": source_sha_after,
            "source_unchanged": True,
            "read_only_mode": True,
            "open_errors": open_errors,
            "open_warnings": open_warnings,
            "active_configuration": active_cfg,
            "configurations": cfg_names,
            "assembly_box_mm": assembly_box_mm,
            "assembly_envelope_mm": assembly_envelope_mm,
            "component_summary": {
                "total": len(components),
                "resolved": resolved_count,
                "lightweight": lightweight_count,
                "suppressed": suppressed_count,
                "virtual": virtual_count,
                "unresolved": len(unresolved_references),
                "unique_documents_scanned": len(seen_comp_docs),
                "max_component_docs": max_component_docs,
            },
            "components": components,
            "unresolved_references": unresolved_references,
            "missing_dependency_files": missing_dependency_files,
            "equations": equations,
            "dimensions": dimensions,
        }
        snap["snapshot_sha256"] = digest(snap)
        return snap

    if active_session is not None:
        app, module, lease = active_session
        return _inspect_with_app(app, module, lease)
    if sw_exe is None:
        raise ValueError("inspect_assembly_master_readonly 需要提供 sw_exe 或 active_session")

    def _job() -> dict[str, Any]:
        ctx_mgr = (
            select_sw_session(Path(sw_exe), reuse_existing=True)
            if reuse_existing
            else owned_solidworks(Path(sw_exe))
        )
        with ctx_mgr as binding:
            lease = current_lease()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, "ISldWorks")
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            return _inspect_with_app(app, module, lease)

    return run_on_task_sta(_job, timeout=600, task_name="inspect-assembly-master-readonly")


def build_customer_mapping_receipt(
    *,
    machine: str,
    assembly_snapshot: dict[str, Any],
    bindings: list[dict[str, Any]],
    reviewer: str,
    notes: str = "",
) -> dict[str, Any]:
    """根据只读主装配快照与人工映射关系，构建带哈希防篡改与 Schema 校验的 customer-mapping-receipt。"""
    if not isinstance(assembly_snapshot, dict) or assembly_snapshot.get("kind") != "assembly_master_snapshot":
        raise ValueError("缺少有效的装配主模型只读快照")
    if assembly_snapshot.get("source_unchanged") is not True or (
        assembly_snapshot.get("source_sha256_before") != assembly_snapshot.get("source_sha256_after")
    ):
        raise ValueError("装配主模型哈希异常，拒绝生成映射回执")
    if not isinstance(reviewer, str) or not reviewer.strip():
        raise ValueError("请填写审核确认人姓名/工号")
    if not isinstance(bindings, list) or not bindings:
        raise ValueError("至少需要一条参数映射记录")

    dimensions = {
        (str(row.get("document", "")), str(row.get("configuration", "")),
         str(row.get("feature", "")), str(row.get("dimension", ""))): row
        for row in (assembly_snapshot.get("dimensions") or ())
    }
    eq_keys = {
        (str(row.get("document", "")), str(row.get("configuration", "")), str(row.get("lhs", "")))
        for row in (assembly_snapshot.get("equations") or ())
    }
    feature_bindings = []
    doc_names = {assembly_snapshot.get("assembly_name", "")} | {
        str(c.get("document", "")) for c in (assembly_snapshot.get("components") or ())
    }

    normalized_rows: list[dict[str, Any]] = []
    for raw in bindings:
        if not isinstance(raw, dict):
            raise ValueError("映射条目必须是对象")
        status = str(raw.get("status", "pending_mapping"))
        doc = str(raw.get("document") or assembly_snapshot.get("assembly_name") or "").strip()
        cfg = str(raw.get("configuration") or assembly_snapshot.get("active_configuration") or "默认").strip()
        feat = str(raw.get("feature") or "").strip()
        dim = str(raw.get("dimension") or "").strip()
        if status == "confirmed":
            if not doc or doc not in doc_names:
                raise ValueError(f"参数 {raw.get('parameter')} 的目标文档 {doc!r} 未在本次只读扫描中出现")
            observed = dimensions.get((doc, cfg, feat, dim))
            in_eqs = feat == "Equation" and (doc, cfg, dim) in eq_keys
            if observed is None and not in_eqs:
                raise ValueError(
                    f"参数 {raw.get('parameter')} 绑定的目标 ({doc}, {feat}, {dim}) 未在实机装配尺寸或方程中读回"
                )
            if observed and observed.get('feature_persistent_reference'):
                feature_bindings.append({
                    'parameter': str(raw['parameter']), 'document': doc, 'configuration': cfg,
                    'feature': feat, 'dimension': dim,
                    'feature_persistent_reference': observed['feature_persistent_reference'],
                })
        else:
            feat = feat or "PendingMapping"
            dim = dim or str(raw.get("parameter") or "Pending")
        row = {
            "parameter": str(raw["parameter"]),
            "document": doc,
            "configuration": cfg,
            "feature": feat,
            "dimension": dim,
            "unit": str(raw.get("unit", "mm")),
            "depends_on": list(raw.get("depends_on") or ()),
            "source": str(
                raw.get("source")
                or f"readonly_scan:{assembly_snapshot['assembly_name']}@{reviewer.strip()}"
            ),
            "allowed_range": list(raw["allowed_range"]) if raw.get("allowed_range") is not None else None,
            "component_kind": str(raw.get("component_kind") or "editable"),
            "status": status,
        }
        normalized_rows.append(row)

    # Validate via sw_api.mapping.load_mappings
    validated = load_mappings({"schema_version": 1, "parameters": normalized_rows})
    serialized = []
    for item in validated:
        d = asdict(item)
        if d.get("allowed_range") is not None:
            d["allowed_range"] = list(d["allowed_range"])
        d["depends_on"] = list(d.get("depends_on") or ())
        serialized.append(d)

    receipt: dict[str, Any] = {
        "schema_version": 1,
        "kind": "customer_mapping_receipt",
        "machine": str(machine).strip().upper(),
        "reviewer": reviewer.strip(),
        "notes": str(notes or "").strip(),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "assembly_path": assembly_snapshot["assembly_path"],
        "assembly_name": assembly_snapshot["assembly_name"],
        "assembly_sha256": assembly_snapshot["source_sha256_before"],
        "snapshot_sha256": assembly_snapshot["snapshot_sha256"],
        "source_unchanged": True,
        "confirmed_count": sum(1 for item in serialized if item["status"] == "confirmed"),
        "pending_count": sum(1 for item in serialized if item["status"] == "pending_mapping"),
        "unconfirmed_count": sum(1 for item in serialized if item["status"] == "unconfirmed"),
        "parameters": serialized,
        "native_feature_bindings": feature_bindings,
        "production_approved": False,
    }
    receipt["receipt_sha256"] = digest(receipt)
    return receipt


def save_customer_mapping_receipt(path: str | Path, receipt: dict[str, Any]) -> Path:
    target = Path(path).expanduser().resolve()
    verify_customer_mapping_payload(receipt)
    atomic_json(target, receipt, exclusive=True)
    return target


def verify_customer_mapping_payload(
    receipt: dict[str, Any], *, expected_assembly_path: str | Path | None = None
) -> dict[str, Any]:
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema_version") != 1
        or receipt.get("kind") != "customer_mapping_receipt"
        or receipt.get("source_unchanged") is not True
        or receipt.get("production_approved") is not False
    ):
        raise ValueError("客户装配映射回执头字段无效或越权")
    if not isinstance(receipt.get("reviewer"), str) or not receipt["reviewer"].strip():
        raise ValueError("客户装配映射回执缺少审核人签名")
    recorded_sha = receipt.get("receipt_sha256")
    check_payload = {k: v for k, v in receipt.items() if k != "receipt_sha256"}
    if not recorded_sha or digest(check_payload) != recorded_sha:
        raise ValueError("客户装配映射回执内容已被篡改")
    load_mappings({"schema_version": 1, "parameters": receipt.get("parameters")})
    if expected_assembly_path is not None:
        asm_path = Path(expected_assembly_path).expanduser().resolve(strict=True)
        if str(asm_path) != str(Path(receipt["assembly_path"]).resolve()):
            raise ValueError("客户装配映射回执不属于当前装配体路径")
        if file_hash(asm_path) != receipt.get("assembly_sha256"):
            raise ValueError("客户装配主模型文件在映射后已发生变化")
    return receipt


def verify_customer_mapping_receipt(
    path: str | Path, *, expected_assembly_path: str | Path | None = None
) -> dict[str, Any]:
    receipt_path = Path(path).expanduser().resolve(strict=True)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8-sig"))
    return verify_customer_mapping_payload(receipt, expected_assembly_path=expected_assembly_path)
