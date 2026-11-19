# -*- coding: utf-8 -*-
"""A01 / QL-5050PX 客户真实装配主模型只读扫描与 customer-mapping-receipt 绑定工作流。"""

from __future__ import annotations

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
        count = min(int(eq_mgr.GetCount()), 256)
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


def _read_model_dimensions(model: Any, doc_name: str, cfg_name: str, sw: Any, module: Any) -> list[dict[str, Any]]:
    dims: list[dict[str, Any]] = []
    seen: set[str] = set()
    try:
        features = list(sw._features(model, module))[:256]
        for feat in features:
            disp = sw._com_read(feat, "GetFirstDisplayDimension")
            steps = 0
            while disp is not None and steps < 64:
                steps += 1
                try:
                    disp_i = sw._as_interface(module, disp, "IDisplayDimension")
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
                                        "value": value,
                                        "unit": unit,
                                    }
                                )
                except Exception:
                    pass
                disp = sw._com_read(feat, "GetNextDisplayDimension")
    except Exception:
        pass
    return dims


def inspect_assembly_master_readonly(
    assembly_path: str | Path,
    *,
    sw_exe: str | Path | None = None,
    active_session: tuple[Any, Any, Any] | None = None,
) -> dict[str, Any]:
    """严格以 Silent+ReadOnly 模式打开装配主模型采集配置/尺寸/方程，绝不执行任何写入或保存。"""
    asm_file = Path(assembly_path).expanduser().resolve(strict=True)
    if asm_file.suffix.casefold() != ".sldasm":
        raise ValueError("装配映射扫描仅支持 .SLDASM 文件")
    source_sha_before = file_hash(asm_file)

    import solidworks_generator as sw
    from owned_document_lifetime import adopt_leased_reference_documents
    from part_verification import read_active_configuration_name
    from sw_owned_launch import owned_solidworks
    from sw_session import close_owned_document, current_lease, run_on_task_sta

    def _adopt_all_asm_refs(lease: Any, app: Any) -> None:
        for _ in range(8):
            try:
                res = adopt_leased_reference_documents(lease, app)
            except Exception:
                break
            if not getattr(res, "note_titles", ()):
                break

    def _inspect_with_app(app: Any, module: Any, lease: Any) -> dict[str, Any]:
        # swDocASSEMBLY=2, swOpenDocOptions_Silent(1) | swOpenDocOptions_ReadOnly(2) = 3
        opened = app.OpenDoc6(str(asm_file), 2, 3, "", 0, 0)
        raw = opened[0] if isinstance(opened, tuple) else opened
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

            components: list[dict[str, Any]] = []
            seen_comp_docs: set[str] = set()
            try:
                asm_doc = sw._as_interface(module, raw, "IAssemblyDoc")
                raw_comps = list(asm_doc.GetComponents(False) or ())[:128]
                for rc in raw_comps:
                    try:
                        comp = sw._as_interface(module, rc, "IComponent2")
                        comp_name = str(sw._com_read(comp, "Name2") or "")
                        ref_cfg = str(sw._com_read(comp, "ReferencedConfiguration") or active_cfg)
                        comp_path_raw = str(sw._com_read(comp, "GetPathName") or "")
                        comp_doc_name = Path(comp_path_raw).name if comp_path_raw else comp_name
                        suppressed = bool(comp.IsSuppressed()) if hasattr(comp, "IsSuppressed") else False
                        components.append(
                            {
                                "name": comp_name,
                                "document": comp_doc_name,
                                "configuration": ref_cfg,
                                "suppressed": suppressed,
                            }
                        )
                        if not suppressed:
                            raw_cmodel = comp.GetModelDoc2()
                            if raw_cmodel is not None:
                                cmodel = sw._as_interface(module, raw_cmodel, "IModelDoc2")
                                cm_title = str(sw._com_read(cmodel, "GetTitle") or "")
                                if cm_title and cm_title not in getattr(lease, "foreign_titles", ()):
                                    lease.note_owned_document(cm_title, handle_id=id(raw_cmodel))
                                if comp_doc_name and comp_doc_name not in seen_comp_docs:
                                    seen_comp_docs.add(comp_doc_name)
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
            "active_configuration": active_cfg,
            "configurations": cfg_names,
            "components": components,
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
        with owned_solidworks(Path(sw_exe)) as binding:
            lease = current_lease()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, "ISldWorks")
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            return _inspect_with_app(app, module, lease)

    return run_on_task_sta(_job, timeout=300, task_name="inspect-assembly-master-readonly")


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

    dim_keys = {
        (str(d.get("document", "")), str(d.get("feature", "")), str(d.get("dimension", "")))
        for d in (assembly_snapshot.get("dimensions") or ())
    }
    eq_keys = {
        (str(e.get("document", "")), str(e.get("lhs", "")))
        for e in (assembly_snapshot.get("equations") or ())
    }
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
            in_dims = (doc, feat, dim) in dim_keys
            in_eqs = feat == "Equation" and (doc, dim) in eq_keys
            if not (in_dims or in_eqs):
                raise ValueError(
                    f"参数 {raw.get('parameter')} 绑定的目标 ({doc}, {feat}, {dim}) 未在实机装配尺寸或方程中读回"
                )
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
