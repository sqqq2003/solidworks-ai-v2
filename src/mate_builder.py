# -*- coding: utf-8 -*-
"""装配配合创建与修复执行模块（F3 第二阶段）。

负责组件插入/替换与配合创建/修复/压缩计划校验、安全排序、受控执行及检查点回滚。
所有原生 COM 调用均延迟在 SolidWorksMateBuilderPort 内部，遵循 SW2025 AddMate5 语义
（err_code == 1 为 NoError）与 InterferenceDetectionManager.Done() 资源释放。
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from typing import Any, Protocol


SUPPORTED_MATE_TYPES: dict[str, int] = {
    "coincident": 0,
    "concentric": 1,
    "perpendicular": 2,
    "parallel": 3,
    "tangent": 4,
    "distance": 5,
    "angle": 6,
    "lock": 16,
}


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} 必须是数值（不能为布尔或字符串）")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{label} 必须是有限数值")
    return num


def _digest(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _typed_if_com(obj: Any, interface: str) -> Any:
    if obj is not None and hasattr(obj, "_oleobj_"):
        import solidworks_generator as sw

        return sw._as_interface(sw.ensure_solidworks_typelib(), obj, interface)
    return obj


def validate_mate_spec(
    mate: dict[str, Any],
    valid_components: set[str] | None = None,
) -> list[str]:
    """校验单条配合定义（类型、双不同组件参考、距离/角度范围、对齐枚举）。"""
    errors: list[str] = []
    if not isinstance(mate, dict):
        return ["配合规格必须是字典"]

    mid = mate.get("id")
    if not isinstance(mid, str) or not mid.strip():
        errors.append("配合缺少非空 id")

    mtype = str(mate.get("type") or "").lower()
    if mtype not in SUPPORTED_MATE_TYPES:
        errors.append(f"配合 {mid or '?'} 不支持的类型：{mate.get('type')!r}")

    alignment = mate.get("alignment", 0)
    if isinstance(alignment, bool) or not isinstance(alignment, int) or alignment not in (0, 1, 2):
        errors.append(f"配合 {mid or '?'} alignment 必须是 0/1/2")

    refs = mate.get("references")
    if not isinstance(refs, (list, tuple)) or len(refs) != 2:
        errors.append(f"配合 {mid or '?'} 必须恰好包含 2 个参考实体")
    else:
        comps: list[str] = []
        for idx, ref in enumerate(refs):
            if not isinstance(ref, dict):
                errors.append(f"配合 {mid or '?'} references[{idx}] 必须是字典")
                continue
            for key in ("component", "entity", "entity_type"):
                val = ref.get(key)
                if not isinstance(val, str) or not val.strip():
                    errors.append(f"配合 {mid or '?'} references[{idx}] 缺少非空 {key}")
            comp = ref.get("component")
            if isinstance(comp, str) and comp.strip():
                comps.append(comp.strip())
                if valid_components is not None and comp.strip() not in valid_components:
                    errors.append(f"配合 {mid or '?'} 引用了不存在的组件 {comp!r}")
        if len(comps) == 2 and comps[0] == comps[1]:
            errors.append(f"配合 {mid or '?'} 两个参考不能属于同一组件 {comps[0]!r}")

    if mtype == "distance" or "distance_mm" in mate:
        if mate.get("distance_mm") is None and mtype == "distance":
            errors.append(f"距离配合 {mid or '?'} 缺少 distance_mm")
        elif mate.get("distance_mm") is not None:
            try:
                dist = _finite_number(mate["distance_mm"], f"配合 {mid or '?'} distance_mm")
                if dist < 0.0:
                    errors.append(f"配合 {mid or '?'} distance_mm 不能为负数：{dist}")
            except ValueError as exc:
                errors.append(str(exc))

    if mtype == "angle" or "angle_deg" in mate:
        if mate.get("angle_deg") is None and mtype == "angle":
            errors.append(f"角度配合 {mid or '?'} 缺少 angle_deg")
        elif mate.get("angle_deg") is not None:
            try:
                ang = _finite_number(mate["angle_deg"], f"配合 {mid or '?'} angle_deg")
                if not (0.0 <= ang <= 180.0):
                    errors.append(f"配合 {mid or '?'} angle_deg 必须在 [0, 180] 度内，收到 {ang}")
            except ValueError as exc:
                errors.append(str(exc))

    return errors


def _extract_mate_payload(op_item: dict[str, Any]) -> dict[str, Any]:
    if isinstance(op_item.get("mate"), dict):
        return deepcopy(op_item["mate"])
    return {
        k: deepcopy(v)
        for k, v in op_item.items()
        if k not in {"op", "confirmed", "evidence"}
    }


def plan_assembly_mate_operations(
    assembly_id: str,
    *,
    component_ops: list[dict[str, Any]] | None = None,
    mate_ops: list[dict[str, Any]] | None = None,
    existing_components: set[str] | None = None,
    existing_mates: set[str] | None = None,
) -> dict[str, Any]:
    """校验、确认门禁检查与排序装配组件/配合操作计划。"""
    if not isinstance(assembly_id, str) or not assembly_id.strip():
        raise ValueError("assembly_id 必须是非空字符串")

    errors: list[str] = []
    pending_confirmation: list[dict[str, Any]] = []

    proj_comps = set(existing_components) if existing_components is not None else None
    proj_mates = set(existing_mates) if existing_mates is not None else None

    comp_priority = {"insert": 1, "replace": 2}
    normalized_comp_ops: list[tuple[int, int, dict[str, Any]]] = []
    seen_inserts: set[str] = set()

    for idx, raw_op in enumerate(component_ops or ()):
        prefix = f"component_ops[{idx}]"
        if not isinstance(raw_op, dict):
            errors.append(f"{prefix} 必须是字典")
            continue
        op_kind = str(raw_op.get("op") or "").lower()
        if op_kind not in comp_priority:
            errors.append(f"{prefix} 不支持的组件操作：{op_kind!r}")
            continue
        comp_id = str(raw_op.get("component") or raw_op.get("id") or "").strip()
        if not comp_id:
            errors.append(f"{prefix} 缺少非空 component 标识")
            continue

        if raw_op.get("transform_mm") is not None:
            try:
                from ql5050px.assembly_builder import validate_transform

                validate_transform(raw_op["transform_mm"])
            except Exception as exc:
                errors.append(f"{prefix}({comp_id}) transform_mm 无效：{exc}")

        if op_kind == "insert":
            if comp_id in seen_inserts or (proj_comps is not None and comp_id in proj_comps):
                errors.append(f"{prefix} 待插入组件 {comp_id!r} 已存在")
            else:
                seen_inserts.add(comp_id)
                if proj_comps is not None:
                    proj_comps.add(comp_id)
        else:  # replace
            if proj_comps is not None and comp_id not in proj_comps:
                errors.append(f"{prefix} 待替换组件 {comp_id!r} 在装配体中不存在")

        if raw_op.get("confirmed") is not True:
            pending_confirmation.append(
                {
                    "scope": "component",
                    "op": op_kind,
                    "id": comp_id,
                    "reason": f"组件操作 {op_kind}:{comp_id} 尚未经人工确认",
                }
            )

        op_copy = deepcopy(raw_op)
        op_copy["op"] = op_kind
        op_copy["component"] = comp_id
        normalized_comp_ops.append((comp_priority[op_kind], idx, op_copy))

    normalized_comp_ops.sort(key=lambda row: (row[0], row[1]))
    ordered_component_ops = [row[2] for row in normalized_comp_ops]

    mate_priority = {"suppress": 1, "repair": 2, "create": 3}
    normalized_mate_ops: list[tuple[int, int, dict[str, Any]]] = []
    seen_creates: set[str] = set()

    for idx, raw_op in enumerate(mate_ops or ()):
        prefix = f"mate_ops[{idx}]"
        if not isinstance(raw_op, dict):
            errors.append(f"{prefix} 必须是字典")
            continue
        op_kind = str(raw_op.get("op") or "").lower()
        if op_kind not in mate_priority:
            errors.append(f"{prefix} 不支持的配合操作：{op_kind!r}")
            continue

        if op_kind == "suppress":
            mate_id = str(raw_op.get("mate_id") or raw_op.get("id") or "").strip()
            if not mate_id:
                errors.append(f"{prefix} suppress 缺少 mate_id")
            elif proj_mates is not None and mate_id not in proj_mates:
                errors.append(f"{prefix} 待压缩配合 {mate_id!r} 不存在")
            if raw_op.get("confirmed") is not True:
                pending_confirmation.append(
                    {
                        "scope": "mate",
                        "op": "suppress",
                        "id": mate_id or prefix,
                        "reason": f"压缩配合 {mate_id or prefix} 尚未经人工确认",
                    }
                )
            op_copy = {"op": "suppress", "mate_id": mate_id, "confirmed": raw_op.get("confirmed")}
            normalized_mate_ops.append((mate_priority[op_kind], idx, op_copy))
            continue

        mate_spec = _extract_mate_payload(raw_op)
        mate_errors = validate_mate_spec(mate_spec, valid_components=proj_comps)
        errors.extend(f"{prefix}: {e}" for e in mate_errors)

        mate_id = str(mate_spec.get("id") or "").strip()
        if op_kind == "create":
            if mate_id and (mate_id in seen_creates or (proj_mates is not None and mate_id in proj_mates)):
                errors.append(f"{prefix} 待创建配合 {mate_id!r} 重名或已存在")
            elif mate_id:
                seen_creates.add(mate_id)
                if proj_mates is not None:
                    proj_mates.add(mate_id)
        else:  # repair
            if mate_id and proj_mates is not None and mate_id not in proj_mates:
                errors.append(f"{prefix} 待修复配合 {mate_id!r} 不存在")

        if raw_op.get("confirmed") is not True:
            pending_confirmation.append(
                {
                    "scope": "mate",
                    "op": op_kind,
                    "id": mate_id or prefix,
                    "reason": f"配合操作 {op_kind}:{mate_id or prefix} 尚未经人工确认",
                }
            )

        op_copy = {
            "op": op_kind,
            "mate": mate_spec,
            "confirmed": raw_op.get("confirmed"),
        }
        normalized_mate_ops.append((mate_priority[op_kind], idx, op_copy))

    normalized_mate_ops.sort(key=lambda row: (row[0], row[1]))
    ordered_mate_ops = [row[2] for row in normalized_mate_ops]

    if errors:
        status = "invalid"
    elif pending_confirmation:
        status = "pending_confirmation"
    else:
        status = "ready"

    plan = {
        "schema_version": 1,
        "kind": "assembly_mate_plan",
        "assembly_id": assembly_id.strip(),
        "ordered_component_ops": ordered_component_ops,
        "ordered_mate_ops": ordered_mate_ops,
        "errors": errors,
        "pending_confirmation": pending_confirmation,
        "status": status,
        "cad_executed": False,
        "production_approved": False,
    }
    plan["plan_sha256"] = _digest(plan)
    return plan


class MateBuilderPort(Protocol):
    simulated: bool

    def insert_component(self, op: dict[str, Any]) -> None: ...
    def replace_component(self, op: dict[str, Any]) -> None: ...
    def create_mate(self, mate: dict[str, Any]) -> None: ...
    def repair_mate(self, mate: dict[str, Any]) -> None: ...
    def suppress_mate(self, mate_id: str) -> None: ...
    def rebuild(self) -> bool: ...
    def get_assembly_state(self) -> dict[str, Any]: ...
    def check_interferences(self) -> list[dict[str, Any]]: ...
    def checkpoint(self) -> Any: ...
    def restore(self, checkpoint: Any) -> None: ...


class MockMateBuilderPort:
    """纯内存装配与配合模拟端口，支持组件插入/替换、配合创建/修复/压缩与检查点回滚。"""

    simulated: bool = True

    def __init__(
        self,
        assembly_state: dict[str, Any],
        *,
        solve_failures: dict[str, int] | None = None,
        interferences: list[dict[str, Any]] | None = None,
        rebuild_succeeds: bool = True,
    ) -> None:
        self._state = deepcopy(assembly_state)
        self._state.setdefault("components", [])
        self._state.setdefault("mates", [])
        self._solve_failures = dict(solve_failures or {})
        self._interferences = deepcopy(interferences) if interferences is not None else deepcopy(
            assembly_state.get("interferences") or []
        )
        self._rebuild_succeeds = rebuild_succeeds

    def _find_comp(self, comp_id: str) -> dict[str, Any] | None:
        for comp in self._state["components"]:
            if comp.get("id") == comp_id:
                return comp
        return None

    def _find_mate(self, mate_id: str) -> dict[str, Any] | None:
        for mate in self._state["mates"]:
            if mate.get("id") == mate_id:
                return mate
        return None

    def insert_component(self, op: dict[str, Any]) -> None:
        cid = op["component"]
        if self._find_comp(cid) is not None:
            raise RuntimeError(f"组件 {cid!r} 已存在，无法重复插入")
        entry: dict[str, Any] = {
            "id": cid,
            "path": op.get("path", ""),
            "fixed": bool(op.get("fixed", False)),
            "suppressed": False,
        }
        if op.get("entities") is not None:
            entry["entities"] = deepcopy(op["entities"])
        if op.get("bbox_mm") is not None:
            entry["bbox_mm"] = list(op["bbox_mm"])
        self._state["components"].append(entry)

    def replace_component(self, op: dict[str, Any]) -> None:
        cid = op["component"]
        comp = self._find_comp(cid)
        if comp is None:
            raise RuntimeError(f"待替换组件 {cid!r} 不存在")
        if op.get("path"):
            comp["path"] = op["path"]
        if "entities" in op:
            comp["entities"] = deepcopy(op["entities"])
        if "bbox_mm" in op:
            comp["bbox_mm"] = deepcopy(op["bbox_mm"])

    def _apply_mate_payload(self, mate: dict[str, Any], target: dict[str, Any] | None) -> dict[str, Any]:
        mid = mate["id"]
        if mid in self._solve_failures:
            err_code = int(self._solve_failures[mid])
            raise RuntimeError(f"配合 {mid} 求解失败，SolidWorks error_code={err_code}")
        new_rec = {
            "id": mid,
            "type": str(mate["type"]).lower(),
            "alignment": mate.get("alignment", 0),
            "distance_mm": mate.get("distance_mm", 0.0),
            "angle_deg": mate.get("angle_deg", 0.0),
            "references": deepcopy(mate["references"]),
            "error_code": 0,
            "suppressed": False,
        }
        if mate.get("moving") is not None:
            new_rec["moving"] = mate["moving"]
        if target is not None:
            target.clear()
            target.update(new_rec)
            return target
        self._state["mates"].append(new_rec)
        return new_rec

    def create_mate(self, mate: dict[str, Any]) -> None:
        if self._find_mate(mate["id"]) is not None:
            raise RuntimeError(f"配合 {mate['id']!r} 已存在")
        self._apply_mate_payload(mate, None)

    def repair_mate(self, mate: dict[str, Any]) -> None:
        existing = self._find_mate(mate["id"])
        if existing is None:
            raise RuntimeError(f"待修复配合 {mate['id']!r} 不存在")
        self._apply_mate_payload(mate, existing)

    def suppress_mate(self, mate_id: str) -> None:
        existing = self._find_mate(mate_id)
        if existing is None:
            raise RuntimeError(f"待压缩配合 {mate_id!r} 不存在")
        existing["suppressed"] = True

    def rebuild(self) -> bool:
        return bool(self._rebuild_succeeds)

    def get_assembly_state(self) -> dict[str, Any]:
        state = deepcopy(self._state)
        state["interferences"] = deepcopy(self._interferences)
        return state

    def check_interferences(self) -> list[dict[str, Any]]:
        return deepcopy(self._interferences)

    def checkpoint(self) -> dict[str, Any]:
        return {
            "state": deepcopy(self._state),
            "solve_failures": deepcopy(self._solve_failures),
            "interferences": deepcopy(self._interferences),
            "rebuild_succeeds": self._rebuild_succeeds,
        }

    def restore(self, checkpoint: dict[str, Any]) -> None:
        self._state = deepcopy(checkpoint["state"])
        self._solve_failures = deepcopy(checkpoint["solve_failures"])
        self._interferences = deepcopy(checkpoint["interferences"])
        self._rebuild_succeeds = True


_NATIVE_MATE_TYPE_MAP: dict[str, str] = {
    "matecoincident": "coincident",
    "coincident": "coincident",
    "mateconcentric": "concentric",
    "concentric": "concentric",
    "matedistancedim": "distance",
    "matedistance": "distance",
    "distance": "distance",
    "mateangledim": "angle",
    "mateplanarangledim": "angle",
    "planarangledim": "angle",
    "mateangle": "angle",
    "angle": "angle",
    "mateparallel": "parallel",
    "parallel": "parallel",
    "mateperpendicular": "perpendicular",
    "perpendicular": "perpendicular",
    "matetangent": "tangent",
    "tangent": "tangent",
    "matelock": "lock",
    "lock": "lock",
}

_MATE_REF_TYPE_MAP: dict[int, str] = {
    1: "EDGE",
    2: "FACE",
    3: "VERTEX",
    4: "PLANE",
    5: "AXIS",
    6: "POINT",
    62: "LINE",
}


def _normalize_native_mate_type(kind: str) -> str:
    folded = str(kind or "").strip().casefold()
    if folded in _NATIVE_MATE_TYPE_MAP:
        return _NATIVE_MATE_TYPE_MAP[folded]
    stripped = str(kind or "").strip()
    if stripped.lower().startswith("mate") and len(stripped) > 4:
        return stripped[4:].lower()
    return folded or "coincident"


def _is_feat_suppressed(feat: Any) -> bool:
    from ql5050px.native_machine import read_member

    if hasattr(feat, "IsSuppressed2"):
        try:
            raw_sup = feat.IsSuppressed2(1, None)
            val = raw_sup[0] if isinstance(raw_sup, (tuple, list)) and raw_sup else raw_sup
            return bool(val)
        except Exception:
            pass
    if hasattr(feat, "IsSuppressed"):
        try:
            return bool(read_member(feat, "IsSuppressed"))
        except Exception:
            return False
    return False


class SolidWorksMateBuilderPort:
    """SolidWorks 原生装配组件替换与配合修改端口（延迟导入 COM）。

    严格遵循 SW2025 AddMate5 语义（err_code == 1 为 swAddMateError_NoError，
    0 为未知错误，5 为过定义），并在 InterferenceDetectionManager.Done() 上使用 finally。
    """

    simulated: bool = False

    def __init__(self, model: Any, *, app: Any = None, driver: Any = None) -> None:
        self.model = model
        self.app = app
        self.driver = driver
        self._asm = None
        self._model_doc2 = None

    def _guard(self) -> None:
        if self.driver is not None and hasattr(self.driver, "guard"):
            self.driver.guard()

    def _model2(self) -> Any:
        if self._model_doc2 is None:
            self._model_doc2 = _typed_if_com(self.model, "IModelDoc2")
        return self._model_doc2

    def _assembly(self) -> Any:
        if self._asm is None:
            self._asm = _typed_if_com(self.model, "IAssemblyDoc")
        return self._asm

    def insert_component(self, op: dict[str, Any]) -> None:
        from ql5050px.native_machine import math_transform

        self._guard()
        asm = self._assembly()
        model2 = self._model2()
        path = str(op.get("path") or "")
        cfg = str(op.get("configuration") or "")
        transform = op.get("transform_mm")
        tx = float(transform[9]) / 1000.0 if transform else 0.0
        ty = float(transform[10]) / 1000.0 if transform else 0.0
        tz = float(transform[11]) / 1000.0 if transform else 0.0

        raw_c = asm.AddComponent5(path, 0, cfg, False, "", tx, ty, tz)
        if raw_c is None:
            raise RuntimeError(f"AddComponent5 插入组件 {op['component']!r} 失败")
        comp = _typed_if_com(raw_c, "IComponent2")
        comp.Name2 = op["component"]
        if transform is not None and self.app is not None:
            arr = list(transform)
            arr[9:12] = [float(v) / 1000.0 for v in arr[9:12]]
            comp.Transform2 = math_transform(self.app.GetMathUtility(), arr)
        if op.get("fixed"):
            model2.ClearSelection2(True)
            comp.Select4(False, None, False)
            asm.FixComponent()
            model2.ClearSelection2(True)

    def replace_component(self, op: dict[str, Any]) -> None:
        self._guard()
        asm = self._assembly()
        model2 = self._model2()
        comp = asm.GetComponentByName(op["component"])
        if comp is None:
            raise RuntimeError(f"装配体中找不到组件 {op['component']!r}")
        comp_typed = _typed_if_com(comp, "IComponent2")
        model2.ClearSelection2(True)
        if not comp_typed.Select4(False, None, False):
            raise RuntimeError(f"无法选中组件 {op['component']!r} 进行替换")
        ok = asm.ReplaceComponents2(
            str(op.get("path") or ""),
            str(op.get("configuration") or ""),
            bool(op.get("replace_all", False)),
            0,
            bool(op.get("reattach", True)),
        )
        model2.ClearSelection2(True)
        if not ok:
            raise RuntimeError(f"ReplaceComponents2 替换组件 {op['component']!r} 失败")

    def _select_mate_references(self, references: list[dict[str, Any]]) -> None:
        from ql5050px.native_machine import read_member

        model2 = self._model2()
        model2.ClearSelection2(True)
        asm_title_raw = str(read_member(model2, "GetTitle") or "")
        if asm_title_raw.casefold().endswith(".sldasm"):
            asm_title = asm_title_raw[:-7]
        else:
            asm_title = asm_title_raw.rsplit(".", 1)[0]
        ext = _typed_if_com(read_member(model2, "Extension"), "IModelDocExtension")
        for ref in references:
            ent = str(ref["entity"])
            comp = str(ref["component"])
            etype = str(ref["entity_type"])
            sel_id = ent if "@" in ent else (f"{ent}@{comp}@{asm_title}" if asm_title else f"{ent}@{comp}")
            if not ext.SelectByID2(sel_id, etype, 0.0, 0.0, 0.0, True, 1, None, 0):
                raise RuntimeError(f"配合参考实体选择失败：{sel_id} ({etype})")

    def _list_mate_features(self) -> list[tuple[str, Any]]:
        from ql5050px.native_machine import read_member

        model2 = self._model2()
        result: list[tuple[str, Any]] = []
        if not hasattr(model2, "FirstFeature"):
            return result
        top = read_member(model2, "FirstFeature")
        steps = 0
        while top is not None and steps < 512:
            steps += 1
            t_feat = _typed_if_com(top, "IFeature")
            if str(read_member(t_feat, "GetTypeName2") or "") == "MateGroup":
                sub = read_member(t_feat, "GetFirstSubFeature")
                sub_steps = 0
                while sub is not None and sub_steps < 512:
                    sub_steps += 1
                    s_feat = _typed_if_com(sub, "IFeature")
                    kind = str(read_member(s_feat, "GetTypeName2") or "")
                    if kind.startswith("Mate"):
                        result.append((str(read_member(s_feat, "Name") or ""), s_feat))
                    sub = read_member(s_feat, "GetNextSubFeature")
            top = read_member(t_feat, "GetNextFeature")
        return result

    def _find_mate_feature(self, mate_id: str) -> Any:
        asm = self._assembly()
        found = asm.FeatureByName(mate_id) if hasattr(asm, "FeatureByName") else None
        if found is not None:
            return _typed_if_com(found, "IFeature")
        for name, s_feat in self._list_mate_features():
            if name == mate_id:
                return s_feat
        return None

    def _delete_mate_feature(self, feat: Any) -> bool:
        from ql5050px.native_machine import read_member

        model2 = self._model2()
        model2.ClearSelection2(True)
        ext = _typed_if_com(read_member(model2, "Extension"), "IModelDocExtension")
        selected = False
        if hasattr(feat, "_oleobj_"):
            try:
                selected = bool(_typed_if_com(feat, "IEntity").Select4(False, None))
            except Exception:
                selected = False
        if not selected and hasattr(feat, "Select2"):
            try:
                selected = bool(feat.Select2(False, 0))
            except Exception:
                selected = False
        if not selected and hasattr(ext, "SelectByID2"):
            try:
                fname = str(read_member(feat, "Name") or "")
                if fname:
                    selected = bool(ext.SelectByID2(fname, "MATE", 0.0, 0.0, 0.0, False, 0, None, 0))
            except Exception:
                selected = False
        deleted = False
        if selected and hasattr(ext, "DeleteSelection2"):
            try:
                deleted = bool(ext.DeleteSelection2(0))
            except Exception:
                deleted = False
        model2.ClearSelection2(True)
        read_member(model2, "EditRebuild3")
        return deleted

    def _add_mate_native(self, mate: dict[str, Any]) -> None:
        from feature_modify import _read_feature_error_code
        from ql5050px.native_machine import read_member

        asm = self._assembly()
        model2 = self._model2()
        before_names = {name for name, _ in self._list_mate_features()}
        self._select_mate_references(mate["references"])
        mtype_code = SUPPORTED_MATE_TYPES[str(mate["type"]).lower()]
        alignment = int(mate.get("alignment", 0))
        flip = bool(mate.get("flip", False))
        d_m = float(mate.get("distance_mm", 0.0)) / 1000.0
        a_rad = math.radians(float(mate.get("angle_deg", 0.0)))

        res = asm.AddMate5(
            mtype_code,
            alignment,
            flip,
            d_m,
            d_m,
            d_m,
            0.0,
            0.0,
            a_rad,
            a_rad,
            a_rad,
            False,
            False,
            0,
        )
        mate_obj = res[0] if isinstance(res, tuple) else res
        # SW2025 swAddMateError_e: 1 == swAddMateError_NoError; 0 == ErrorUnknown; 5 == OverDefinedAssembly
        err_code = int(res[1]) if isinstance(res, tuple) and len(res) > 1 else (1 if mate_obj is not None else 0)
        model2.ClearSelection2(True)
        read_member(model2, "EditRebuild3")

        added = [f for name, f in self._list_mate_features() if name not in before_names]
        feat = added[-1] if added else (_typed_if_com(mate_obj, "IFeature") if mate_obj is not None else None)

        feat_err = 0
        if feat is not None:
            try:
                feat_err = _read_feature_error_code(feat)
            except Exception:
                feat_err = 0

        if mate_obj is None or err_code != 1 or feat_err != 0:
            if feat is not None:
                try:
                    self._delete_mate_feature(feat)
                except Exception:
                    pass
            raise RuntimeError(
                f"原生配合 {mate['id']!r} 求解失败：AddMate5 status={err_code} (1=NoError), feature_err={feat_err}"
            )

        if feat is not None:
            try:
                feat.Name = mate["id"]
            except Exception:
                pass

    def create_mate(self, mate: dict[str, Any]) -> None:
        self._guard()
        self._add_mate_native(mate)

    def repair_mate(self, mate: dict[str, Any]) -> None:
        self._guard()
        existing = self._find_mate_feature(mate["id"])
        if existing is not None:
            if not self._delete_mate_feature(existing):
                raise RuntimeError(f"无法替换孤立副本中旧的断裂配合 {mate['id']!r}")
        self._add_mate_native(mate)

    def suppress_mate(self, mate_id: str) -> None:
        self._guard()
        model2 = self._model2()
        feat_typed = self._find_mate_feature(mate_id)
        if feat_typed is None:
            raise RuntimeError(f"找不到待压缩配合：{mate_id!r}")
        suppressed_ok = False
        if hasattr(feat_typed, "SetSuppression2"):
            try:
                raw_ok = feat_typed.SetSuppression2(0, 2, None)
                suppressed_ok = bool(
                    raw_ok[0] if isinstance(raw_ok, (tuple, list)) and raw_ok else raw_ok
                )
            except Exception:
                suppressed_ok = False
        if not suppressed_ok and hasattr(model2, "EditSuppress2"):
            model2.ClearSelection2(True)
            if hasattr(feat_typed, "Select2"):
                feat_typed.Select2(False, 0)
            res = model2.EditSuppress2()
            model2.ClearSelection2(True)
            suppressed_ok = bool(res) if res is not None else True
        if not suppressed_ok:
            raise RuntimeError(f"压缩配合 {mate_id!r} 失败")

    def rebuild(self) -> bool:
        from ql5050px.native_machine import read_member

        self._guard()
        return bool(read_member(self._model2(), "EditRebuild3"))

    def _extract_mate_references(self, feat: Any) -> list[dict[str, Any]]:
        from ql5050px.native_machine import read_member

        refs: list[dict[str, Any]] = []
        raw_spec = None
        if hasattr(feat, "GetSpecificFeature2"):
            try:
                raw_spec = read_member(feat, "GetSpecificFeature2")
            except Exception:
                raw_spec = None
        if raw_spec is None:
            return refs
        mate = _typed_if_com(raw_spec, "IMate2")
        if not hasattr(mate, "GetMateEntityCount") or not hasattr(mate, "MateEntity"):
            return refs
        try:
            count = int(read_member(mate, "GetMateEntityCount") or 0)
        except Exception:
            return refs
        for idx in range(max(0, count)):
            try:
                me = _typed_if_com(mate.MateEntity(idx), "IMateEntity2")
                if me is None:
                    refs.append(
                        {
                            "component": "",
                            "entity": f"entity_{idx}",
                            "entity_type": "UNKNOWN",
                            "missing": True,
                        }
                    )
                    continue
                raw_rc = read_member(me, "ReferenceComponent") if hasattr(me, "ReferenceComponent") else None
                rc = _typed_if_com(raw_rc, "IComponent2")
                comp_name = str(read_member(rc, "Name2") or "") if rc is not None else ""

                raw_rt = None
                for attr in ("ReferenceType2", "ReferenceType"):
                    if hasattr(me, attr):
                        try:
                            raw_rt = read_member(me, attr)
                            break
                        except Exception:
                            raw_rt = None
                if isinstance(raw_rt, int):
                    etype = _MATE_REF_TYPE_MAP.get(raw_rt, f"REF_{raw_rt}")
                elif raw_rt is not None:
                    etype = str(raw_rt)
                else:
                    etype = "UNKNOWN"

                raw_ent = read_member(me, "Reference") if hasattr(me, "Reference") else None
                ent_name = f"entity_{idx}"
                if raw_ent is not None:
                    for name_attr in ("Name", "ModelName"):
                        try:
                            val = getattr(raw_ent, name_attr, None)
                            if callable(val):
                                val = val()
                            if isinstance(val, str) and val.strip():
                                ent_name = val.strip()
                                break
                        except Exception:
                            continue
                row: dict[str, Any] = {
                    "component": comp_name,
                    "entity": ent_name,
                    "entity_type": etype,
                }
                if raw_ent is None:
                    row["missing"] = True
                refs.append(row)
            except Exception:
                continue
        return refs

    def get_assembly_state(self) -> dict[str, Any]:
        from feature_modify import _read_feature_error_code
        from ql5050px.native_machine import read_member

        self._guard()
        asm = self._assembly()
        model2 = self._model2()
        comps: list[dict[str, Any]] = []
        for raw_c in list(asm.GetComponents(True) or ()):
            c = _typed_if_com(raw_c, "IComponent2")
            comps.append(
                {
                    "id": str(read_member(c, "Name2") or ""),
                    "suppressed": bool(read_member(c, "IsSuppressed")) if hasattr(c, "IsSuppressed") else False,
                    "fixed": bool(read_member(c, "IsFixed")) if hasattr(c, "IsFixed") else False,
                }
            )

        mates: list[dict[str, Any]] = []
        top = read_member(model2, "FirstFeature")
        steps = 0
        while top is not None and steps < 512:
            steps += 1
            t_feat = _typed_if_com(top, "IFeature")
            if str(read_member(t_feat, "GetTypeName2") or "") == "MateGroup":
                sub = read_member(t_feat, "GetFirstSubFeature")
                sub_steps = 0
                while sub is not None and sub_steps < 512:
                    sub_steps += 1
                    s_feat = _typed_if_com(sub, "IFeature")
                    kind = str(read_member(s_feat, "GetTypeName2") or "")
                    if kind.startswith("Mate"):
                        suppressed = _is_feat_suppressed(s_feat)
                        code = _read_feature_error_code(s_feat)
                        refs = self._extract_mate_references(s_feat)
                        mates.append(
                            {
                                "id": str(read_member(s_feat, "Name") or ""),
                                "type": _normalize_native_mate_type(kind),
                                "references": refs,
                                "suppressed": suppressed,
                                "error_code": code,
                            }
                        )
                    sub = read_member(s_feat, "GetNextSubFeature")
            top = read_member(t_feat, "GetNextFeature")

        return {
            "assembly_id": str(read_member(model2, "GetTitle") or ""),
            "components": comps,
            "mates": mates,
        }

    def check_interferences(self) -> list[dict[str, Any]]:
        from ql5050px.native_machine import read_member

        self._guard()
        asm = self._assembly()
        mgr = _typed_if_com(read_member(asm, "InterferenceDetectionManager"), "IInterferenceDetectionMgr")
        if mgr is None:
            return []
        hits: list[dict[str, Any]] = []
        try:
            mgr.TreatCoincidenceAsInterference = False
            mgr.TreatSubAssembliesAsComponents = False
            mgr.IncludeMultibodyPartInterferences = True
            for raw_hit in list(mgr.GetInterferences() or ()):
                hit = _typed_if_com(raw_hit, "IInterference")
                vol_mm3 = float(read_member(hit, "Volume")) * 1e9
                comps = [
                    str(read_member(_typed_if_com(rc, "IComponent2"), "Name2"))
                    for rc in list(read_member(hit, "Components") or ())
                ]
                hits.append(
                    {
                        "components": comps,
                        "volume_mm3": round(vol_mm3, 4),
                        "is_fastener": bool(read_member(hit, "IsFastener")),
                    }
                )
        finally:
            try:
                mgr.Done()
            except Exception:
                pass
        return hits

    def checkpoint(self) -> dict[str, Any]:
        return {"assembly_state": self.get_assembly_state()}

    def restore(self, checkpoint: dict[str, Any]) -> None:
        raise RuntimeError("原生 SolidWorks 装配体修改需依赖工作副本目录整体回退")


def execute_mate_plan(
    plan: dict[str, Any],
    port: MateBuilderPort,
    *,
    rollback_on_error: bool = True,
    fail_on_interference: bool = False,
) -> dict[str, Any]:
    """在检查点保护下执行已确认的装配配合计划，失败或过约束时可回滚。"""
    from mate_repair import diagnose_assembly_mates

    if not isinstance(plan, dict) or plan.get("kind") != "assembly_mate_plan":
        raise ValueError("需要有效的 assembly_mate_plan 对象")
    expected_sha = plan.get("plan_sha256")
    payload = {k: v for k, v in plan.items() if k != "plan_sha256"}
    if not expected_sha or _digest(payload) != expected_sha:
        raise ValueError("装配配合计划校验和不一致，请重新规划")
    if plan.get("status") != "ready" or plan.get("errors") or plan.get("pending_confirmation"):
        raise ValueError("装配配合计划未就绪或仍存在未确认项，拒绝执行 CAD 写入")

    checkpoint = port.checkpoint()
    inserted: list[str] = []
    replaced: list[str] = []
    created: list[str] = []
    repaired: list[str] = []
    suppressed: list[str] = []
    failure_reasons: list[str] = []

    interferences: list[dict[str, Any]] = []
    diagnosis: dict[str, Any] = {
        "broken_mates": [],
        "over_constrained": False,
        "under_constrained": [],
    }

    try:
        for comp_op in plan["ordered_component_ops"]:
            if comp_op["op"] == "insert":
                port.insert_component(comp_op)
                inserted.append(comp_op["component"])
            else:
                port.replace_component(comp_op)
                replaced.append(comp_op["component"])

        for mate_op in plan["ordered_mate_ops"]:
            kind = mate_op["op"]
            if kind == "suppress":
                port.suppress_mate(mate_op["mate_id"])
                suppressed.append(mate_op["mate_id"])
            elif kind == "repair":
                port.repair_mate(mate_op["mate"])
                repaired.append(mate_op["mate"]["id"])
            else:
                port.create_mate(mate_op["mate"])
                created.append(mate_op["mate"]["id"])

        rebuilt = bool(port.rebuild())
        if not rebuilt:
            failure_reasons.append("装配体重建失败")

        state = dict(port.get_assembly_state())
        interferences = list(port.check_interferences())
        state["interferences"] = interferences
        diagnosis = diagnose_assembly_mates(state)

        if diagnosis["broken_mates"]:
            failure_reasons.append(f"执行后仍存在 {len(diagnosis['broken_mates'])} 条异常/断裂配合")
        if diagnosis["over_constrained"]:
            failure_reasons.append("执行后检测到装配体过约束")
        if fail_on_interference and interferences:
            failure_reasons.append(f"检测到 {len(interferences)} 处装配体干涉")
    except Exception as exc:
        failure_reasons.append(f"装配配合执行异常：{exc}")

    simulated = bool(getattr(port, "simulated", True))
    rollback_executed = False
    rollback_succeeded: bool | None = None
    rollback_error: str | None = None

    if failure_reasons:
        if rollback_on_error:
            rollback_executed = True
            try:
                port.restore(checkpoint)
                rebuilt_rb = bool(port.rebuild())
                rollback_succeeded = rebuilt_rb
                if not rebuilt_rb:
                    rollback_error = "恢复检查点后重建失败"
            except Exception as rb_exc:
                rollback_succeeded = False
                rollback_error = str(rb_exc)
            status = "rolled_back" if rollback_succeeded else "rollback_failed"
        else:
            status = "failed"
    else:
        status = "applied_pending_verification" if simulated else "applied_native_pending_review"

    return {
        "schema_version": 1,
        "kind": "assembly_mate_execution",
        "assembly_id": plan["assembly_id"],
        "plan_sha256": expected_sha,
        "inserted_components": inserted,
        "replaced_components": replaced,
        "created_mates": created,
        "repaired_mates": repaired,
        "suppressed_mates": suppressed,
        "broken_mates": diagnosis["broken_mates"],
        "over_constrained": diagnosis["over_constrained"],
        "under_constrained": diagnosis["under_constrained"],
        "interference_check": "interferences_detected" if interferences else "passed",
        "interferences": interferences,
        "failure_reasons": failure_reasons,
        "rollback_executed": rollback_executed,
        "rollback_succeeded": rollback_succeeded,
        "rollback_error": rollback_error,
        "status": status,
        "simulated_only": simulated,
        "cad_executed": (not simulated) and bool(
            inserted or replaced or created or repaired or suppressed or rollback_executed
        ),
        "production_approved": False,
    }


def rebuild_mates_after_replacement(
    assembly_state: dict[str, Any],
    replaced: list[str],
    port: MateBuilderPort,
    *,
    replaced_entities_map: dict[Any, Any] | None = None,
    auto_confirm_unambiguous: bool = False,
    rollback_on_error: bool = True,
    fail_on_interference: bool = False,
) -> dict[str, Any]:
    """串联“诊断 -> 生成修复候选 -> 规划 -> (仅无歧义且授权时)执行修复”闭环。"""
    from mate_repair import diagnose_assembly_mates, propose_mate_repairs

    diagnosis = diagnose_assembly_mates(assembly_state, replaced_components=replaced)
    proposals = propose_mate_repairs(
        assembly_state,
        diagnosis,
        replaced_entities_map=replaced_entities_map,
    )

    if not diagnosis["broken_mates"] and not diagnosis["over_constrained"]:
        return {
            "schema_version": 1,
            "kind": "rebuild_mates_result",
            "assembly_id": diagnosis["assembly_id"],
            "diagnosis": diagnosis,
            "proposals": proposals,
            "plan": None,
            "execution": None,
            "executed": False,
            "status": "no_repairs_needed",
            "cad_executed": False,
            "production_approved": False,
        }

    all_unambiguous = (
        proposals["ambiguous_count"] == 0
        and proposals["manual_review_count"] == 0
        and proposals["auto_repairable_count"] > 0
        and not diagnosis["over_constrained"]
    )
    can_execute = bool(auto_confirm_unambiguous and all_unambiguous)

    mate_ops = [
        {
            "op": "repair",
            "mate": prop["suggested_mate"],
            "confirmed": can_execute,
        }
        for prop in proposals["repair_proposals"]
        if prop["action"] == "repair_mate" and prop.get("suggested_mate") is not None
    ]

    comp_ids = {str(c["id"]) for c in assembly_state.get("components") or () if c.get("id")}
    mate_ids = {str(m["id"]) for m in assembly_state.get("mates") or () if m.get("id")}
    plan = plan_assembly_mate_operations(
        diagnosis["assembly_id"] or "assembly",
        mate_ops=mate_ops,
        existing_components=comp_ids,
        existing_mates=mate_ids,
    )

    if not can_execute or plan["status"] != "ready":
        return {
            "schema_version": 1,
            "kind": "rebuild_mates_result",
            "assembly_id": diagnosis["assembly_id"],
            "diagnosis": diagnosis,
            "proposals": proposals,
            "plan": plan,
            "execution": None,
            "executed": False,
            "status": "review_required",
            "cad_executed": False,
            "production_approved": False,
        }

    execution = execute_mate_plan(
        plan,
        port,
        rollback_on_error=rollback_on_error,
        fail_on_interference=fail_on_interference,
    )
    return {
        "schema_version": 1,
        "kind": "rebuild_mates_result",
        "assembly_id": diagnosis["assembly_id"],
        "diagnosis": diagnosis,
        "proposals": proposals,
        "plan": plan,
        "execution": execution,
        "executed": True,
        "status": execution["status"],
        "cad_executed": execution["cad_executed"],
        "production_approved": False,
    }


def format_mate_builder_report(result: dict[str, Any]) -> str:
    """将配合创建/修复执行或待审查结果格式化为中文报告。"""
    exec_data = result.get("execution") if isinstance(result.get("execution"), dict) else result
    lines = [
        "═" * 52,
        f"  装配配合重建与修复报告 — {result.get('assembly_id', '')}",
        "═" * 52,
        f"状态：{result.get('status', '')}",
        f"新增配合：{len(exec_data.get('created_mates', []))}，修复配合：{len(exec_data.get('repaired_mates', []))}，压缩配合：{len(exec_data.get('suppressed_mates', []))}",
        f"剩余断裂配合：{len(exec_data.get('broken_mates', []))}",
        f"过约束：{exec_data.get('over_constrained', False)}",
        f"欠约束组件数：{len(exec_data.get('under_constrained', []))}",
        f"干涉检查：{exec_data.get('interference_check', 'unverified')}",
        f"已执行回滚：{exec_data.get('rollback_executed', False)}",
    ]
    if exec_data.get("failure_reasons"):
        lines.extend(["", "── 失败原因 ──"])
        for reason in exec_data["failure_reasons"]:
            lines.append(f"  • {reason}")
    lines.extend(
        [
            "",
            f"CAD 已执行：{result.get('cad_executed', False)}",
            f"投产批准：{result.get('production_approved', False)}",
            "═" * 52,
        ]
    )
    return "\n".join(lines)
