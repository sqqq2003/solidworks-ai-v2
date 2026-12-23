# -*- coding: utf-8 -*-
"""特征级修改规划、重建错误诊断、受控执行与回滚模块（F2）。

纯离线规划与 Port 抽象；不直接启动或附着 SolidWorks。
所有原生 COM 调用均延迟到 SolidWorksFeaturePort 方法内部，保证 Linux/离线环境可导入。
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
import re
from typing import Any, Protocol


_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")

SUPPORTED_MODIFICATION_KINDS: dict[str, dict[str, Any]] = {
    "thickness": {
        "label": "板厚",
        "units": ("mm",),
        "positive": True,
        "priority": 1,
    },
    "bend_radius": {
        "label": "折弯半径",
        "units": ("mm",),
        "positive": False,
        "min_value": 0.0,
        "priority": 1,
    },
    "feature_depth": {
        "label": "拉伸/切除深度",
        "units": ("mm",),
        "positive": True,
        "priority": 2,
    },
    "bend_position": {
        "label": "折弯位置",
        "units": ("mm",),
        "positive": False,
        "priority": 2,
    },
    "bend_angle": {
        "label": "折弯角度",
        "units": ("deg",),
        "positive": True,
        "exclusive_max": 180.0,
        "priority": 2,
    },
    "hole_pitch": {
        "label": "孔距",
        "units": ("mm",),
        "positive": True,
        "priority": 3,
    },
    "slot_length": {
        "label": "槽长",
        "units": ("mm",),
        "positive": True,
        "priority": 3,
    },
    "hole_diameter": {
        "label": "孔径",
        "units": ("mm",),
        "positive": True,
        "priority": 3,
    },
    "dimension": {
        "label": "通用特征尺寸",
        "units": ("mm", "deg"),
        "positive": False,
        "priority": 3,
    },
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


def _validate_kind_value(kind: str, target_value: Any, unit: Any) -> tuple[float, list[str]]:
    errors: list[str] = []
    if kind not in SUPPORTED_MODIFICATION_KINDS:
        return 0.0, [f"不支持的修改类型：{kind!r}"]
    spec = SUPPORTED_MODIFICATION_KINDS[kind]
    if unit not in spec["units"]:
        errors.append(f"修改类型 {spec['label']}({kind}) 仅支持单位 {spec['units']}，收到 {unit!r}")
    try:
        val = _finite_number(target_value, f"{spec['label']}目标值")
    except ValueError as exc:
        return 0.0, errors + [str(exc)]
    if spec.get("positive") and val <= 0.0:
        errors.append(f"{spec['label']}({kind}) 目标值必须大于 0，收到 {val}")
    if "min_value" in spec and val < spec["min_value"]:
        errors.append(f"{spec['label']}({kind}) 目标值不能小于 {spec['min_value']}，收到 {val}")
    if "exclusive_max" in spec and val >= spec["exclusive_max"]:
        errors.append(f"{spec['label']}({kind}) 目标值必须小于 {spec['exclusive_max']}，收到 {val}")
    return val, errors


def validate_modification_request(request: dict[str, Any]) -> dict[str, Any]:
    """校验特征级修改请求格式、数值边界与人工确认状态。"""
    errors: list[str] = []
    pending_confirmation: list[dict[str, Any]] = []

    if not isinstance(request, dict):
        return {
            "valid": False,
            "errors": ["修改请求必须是字典对象"],
            "pending_confirmation": [],
            "status": "invalid",
        }

    part_id = request.get("part_id")
    if not isinstance(part_id, str) or not part_id.strip():
        errors.append("缺少有效的零件标识 part_id")

    configuration = request.get("configuration")
    if not isinstance(configuration, str) or not configuration.strip():
        errors.append("缺少有效的配置名称 configuration")

    source_sha = request.get("source_sha256")
    if source_sha is not None:
        if not isinstance(source_sha, str) or not _SHA256_RE.fullmatch(source_sha):
            errors.append("source_sha256 必须是 64 位十六进制哈希")

    preserve = request.get("preserve_features")
    if preserve is not None:
        if not isinstance(preserve, list) or any(not isinstance(x, str) or not x.strip() for x in preserve):
            errors.append("preserve_features 必须是非空字符串列表")

    mods = request.get("modifications")
    if not isinstance(mods, list) or not mods:
        errors.append("modifications 必须是非空列表")
        return {
            "valid": False,
            "errors": errors,
            "pending_confirmation": pending_confirmation,
            "status": "invalid",
        }

    seen_ids: set[str] = set()
    for idx, item in enumerate(mods):
        prefix = f"modifications[{idx}]"
        if not isinstance(item, dict):
            errors.append(f"{prefix} 必须是字典")
            continue
        mod_id = item.get("id")
        if not isinstance(mod_id, str) or not mod_id.strip():
            errors.append(f"{prefix} 缺少非空 id")
        elif mod_id in seen_ids:
            errors.append(f"{prefix} 存在重复的修改 id: {mod_id!r}")
        else:
            seen_ids.add(mod_id)

        for key in ("kind", "feature", "parameter", "unit"):
            if not isinstance(item.get(key), str) or not str(item.get(key)).strip():
                errors.append(f"{prefix} 缺少必需字段 {key}")
        if "target_value" not in item:
            errors.append(f"{prefix} 缺少必需字段 target_value")

        kind = item.get("kind")
        unit = item.get("unit")
        if isinstance(kind, str) and "target_value" in item:
            val, val_errors = _validate_kind_value(kind, item.get("target_value"), unit)
            for err in val_errors:
                errors.append(f"{prefix}({mod_id or '?'}): {err}")

            allowed = item.get("allowed_range")
            if allowed is not None:
                if not isinstance(allowed, (list, tuple)) or len(allowed) != 2:
                    errors.append(f"{prefix}({mod_id or '?'}): allowed_range 必须是 [最小值, 最大值]")
                else:
                    try:
                        lo = _finite_number(allowed[0], "allowed_range[0]")
                        hi = _finite_number(allowed[1], "allowed_range[1]")
                        if lo > hi:
                            errors.append(f"{prefix}({mod_id or '?'}): allowed_range 下限大于上限")
                        elif not val_errors and not (lo <= val <= hi):
                            errors.append(
                                f"{prefix}({mod_id or '?'}): 目标值 {val} 超出允许范围 [{lo}, {hi}]"
                            )
                    except ValueError as exc:
                        errors.append(f"{prefix}({mod_id or '?'}): {exc}")

        if "expected_before" in item and item["expected_before"] is not None:
            try:
                _finite_number(item["expected_before"], f"{prefix}.expected_before")
            except ValueError as exc:
                errors.append(str(exc))

        if item.get("confirmed") is not True:
            pending_confirmation.append(
                {
                    "id": mod_id or prefix,
                    "feature": item.get("feature"),
                    "parameter": item.get("parameter"),
                    "reason": "该特征修改条目未经工程师确认（confirmed!=True），禁止直接写入 CAD",
                }
            )

    if errors:
        status = "invalid"
    elif pending_confirmation:
        status = "pending_confirmation"
    else:
        status = "ready"

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "pending_confirmation": pending_confirmation,
        "status": status,
    }


def plan_feature_modifications(
    request: dict[str, Any],
    feature_snapshot: dict[str, Any] | None = None,
    *,
    before_tol: float = 1e-3,
) -> dict[str, Any]:
    """校验、绑定快照并安全排序特征修改项，返回可执行/待确认计划。"""
    before_tol_val = _finite_number(before_tol, "before_tol")
    if before_tol_val < 0:
        raise ValueError("before_tol 不能为负数")

    validation = validate_modification_request(request)
    errors = list(validation["errors"])
    conflicts: list[dict[str, Any]] = []
    pending_confirmation = list(validation["pending_confirmation"])

    part_id = str(request.get("part_id") or "") if isinstance(request, dict) else ""
    configuration = str(request.get("configuration") or "") if isinstance(request, dict) else ""
    preserve_features = list(request.get("preserve_features") or ()) if isinstance(request, dict) else []
    raw_mods = list(request.get("modifications") or ()) if isinstance(request, dict) else []

    feat_map: dict[str, dict[str, Any]] = {}
    if feature_snapshot is not None:
        if not isinstance(feature_snapshot, dict):
            errors.append("feature_snapshot 必须是字典")
        else:
            snap_cfg = feature_snapshot.get("configuration")
            if snap_cfg and configuration and snap_cfg != configuration:
                conflicts.append(
                    {
                        "type": "configuration_mismatch",
                        "expected": configuration,
                        "actual": snap_cfg,
                        "reason": f"请求配置({configuration})与当前快照配置({snap_cfg})不一致",
                    }
                )
            for feat in feature_snapshot.get("features") or ():
                if isinstance(feat, dict) and feat.get("name"):
                    feat_map[str(feat["name"])] = feat

            for preserve_name in preserve_features:
                pf = feat_map.get(preserve_name)
                if pf is None:
                    conflicts.append(
                        {
                            "type": "preserved_feature_missing_in_baseline",
                            "feature": preserve_name,
                            "reason": f"要求保留的特征 {preserve_name!r} 在改前快照中不存在",
                        }
                    )
                elif pf.get("suppressed"):
                    conflicts.append(
                        {
                            "type": "preserved_feature_suppressed",
                            "feature": preserve_name,
                            "reason": f"要求保留的特征 {preserve_name!r} 在改前已处于压缩状态",
                        }
                    )

    enriched_mods: list[tuple[int, int, dict[str, Any]]] = []
    if not errors:
        for idx, item in enumerate(raw_mods):
            mod = deepcopy(item)
            mod_id = str(mod["id"])
            kind = str(mod["kind"])
            feat_name = str(mod["feature"])
            param_name = str(mod["parameter"])
            mod["target_value"] = float(mod["target_value"])
            if mod.get("expected_before") is not None:
                mod["expected_before"] = float(mod["expected_before"])

            if feature_snapshot is not None and isinstance(feature_snapshot, dict):
                snap_feat = feat_map.get(feat_name)
                if snap_feat is None:
                    errors.append(f"特征 {feat_name!r} 在模型快照中不存在（修改项 {mod_id}）")
                elif snap_feat.get("suppressed"):
                    conflicts.append(
                        {
                            "id": mod_id,
                            "feature": feat_name,
                            "type": "feature_suppressed",
                            "reason": f"目标特征 {feat_name!r} 处于压缩状态，无法修改",
                        }
                    )
                else:
                    dims = snap_feat.get("dimensions") or {}
                    if param_name not in dims:
                        errors.append(
                            f"特征 {feat_name!r} 中找不到驱动尺寸参数 {param_name!r}（修改项 {mod_id}）"
                        )
                    else:
                        snap_val = _finite_number(dims[param_name], f"快照参数 {param_name}")
                        mod["snapshot_before"] = snap_val
                        if mod.get("expected_before") is not None:
                            if not math.isclose(snap_val, mod["expected_before"], rel_tol=0.0, abs_tol=before_tol_val):
                                conflicts.append(
                                    {
                                        "id": mod_id,
                                        "feature": feat_name,
                                        "parameter": param_name,
                                        "type": "stale_expected_before",
                                        "expected_before": mod["expected_before"],
                                        "snapshot_before": snap_val,
                                        "reason": (
                                            f"参数 {param_name} 当前值({snap_val})与预期改前值"
                                            f"({mod['expected_before']})不一致，计划已过期"
                                        ),
                                    }
                                )

            priority = SUPPORTED_MODIFICATION_KINDS[kind]["priority"]
            mod["execution_priority"] = priority
            enriched_mods.append((priority, idx, mod))

    enriched_mods.sort(key=lambda row: (row[0], row[1]))
    ordered_modifications = [row[2] for row in enriched_mods]

    if errors or conflicts:
        status = "blocked"
    elif pending_confirmation:
        status = "pending_confirmation"
    else:
        status = "ready"

    plan = {
        "schema_version": 1,
        "kind": "feature_modification_plan",
        "part_id": part_id,
        "configuration": configuration,
        "source_sha256": request.get("source_sha256") if isinstance(request, dict) else None,
        "ordered_modifications": ordered_modifications,
        "preserve_features": preserve_features,
        "errors": errors,
        "conflicts": conflicts,
        "pending_confirmation": pending_confirmation,
        "status": status,
        "cad_executed": False,
        "production_approved": False,
    }
    plan["plan_sha256"] = _digest(plan)
    return plan


_DIAGNOSIS_RULES: list[tuple[tuple[str, ...], str, str]] = [
    (
        ("bend", "flange", "sheetmetal", "fold", "sketchedbend", "edgeflange"),
        "钣金折弯/法兰特征重建异常，常见原因为折弯半径过大、板厚冲突或释放槽几何自交",
        "核对板厚与折弯半径比、检查释放槽宽深并确认折弯线不跨越已有折弯",
    ),
    (
        ("hole", "cut", "extrude", "ice"),
        "孔/切除或拉伸特征重建失败，可能存在草图悬空参考、零厚度或贯穿方向无效",
        "检查草图基准面是否丢失、端面是否变化及贯穿深度是否足够",
    ),
    (
        ("fillet", "chamfer"),
        "圆角或倒角特征重建失败，通常因边线参考丢失或尺寸大于相邻面宽度",
        "重新确认边线参考并调小圆角/倒角尺寸",
    ),
    (
        ("sketch", "profilefeature", "3dprofilefeature"),
        "草图特征存在过定义、欠定义或悬空几何关系",
        "在副本中打开草图清理失效外部参考并核对驱动尺寸",
    ),
]


def _diagnose_feature_type(feat_type: str) -> tuple[str, str]:
    folded = str(feat_type or "").casefold()
    for tokens, diagnosis, suggestion in _DIAGNOSIS_RULES:
        if any(tok in folded for tok in tokens):
            return diagnosis, suggestion
    return (
        "特征重建返回错误码，可能存在参考面丢失或参数越界",
        "在工作副本中逐一抑制下游特征定位首个失败节点",
    )


def classify_rebuild_errors(
    feature_states: list[dict[str, Any]],
    *,
    preserve_features: list[str] | None = None,
) -> dict[str, Any]:
    """扫描特征树状态并按特征类型给出中文重建错误分类与保留特征核对结果。"""
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    by_name: dict[str, dict[str, Any]] = {}

    for row in feature_states or ():
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "")
        feat_type = str(row.get("type") or "")
        code = int(row.get("error_code") or 0)
        is_warning = bool(row.get("warning"))
        suppressed = bool(row.get("suppressed"))
        if name:
            by_name[name] = row

        if code == 0 and not is_warning:
            continue

        diagnosis, suggestion = _diagnose_feature_type(feat_type)
        entry = {
            "feature": name,
            "type": feat_type,
            "error_code": code,
            "warning": is_warning,
            "suppressed": suppressed,
            "diagnosis": str(row.get("message") or diagnosis),
            "suggestion": suggestion,
        }
        if is_warning and code == 0:
            warnings.append(entry)
        elif is_warning:
            warnings.append(entry)
        else:
            errors.append(entry)

    preserved_issues: list[dict[str, Any]] = []
    for pname in preserve_features or ():
        state = by_name.get(pname)
        if state is None:
            preserved_issues.append(
                {
                    "feature": pname,
                    "issue": "missing",
                    "reason": f"要求保留的特征 {pname!r} 在修改后丢失",
                }
            )
        elif state.get("suppressed"):
            preserved_issues.append(
                {
                    "feature": pname,
                    "issue": "suppressed",
                    "reason": f"要求保留的特征 {pname!r} 被压缩",
                }
            )
        elif int(state.get("error_code") or 0) != 0 and not bool(state.get("warning")):
            preserved_issues.append(
                {
                    "feature": pname,
                    "issue": "error",
                    "error_code": int(state.get("error_code") or 0),
                    "reason": f"要求保留的特征 {pname!r} 存在重建错误码 {state.get('error_code')}",
                }
            )

    first_failed = errors[0]["feature"] if errors else (preserved_issues[0]["feature"] if preserved_issues else None)
    return {
        "rebuild_ok": len(errors) == 0 and len(preserved_issues) == 0,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "errors": errors,
        "warnings": warnings,
        "preserved_issues": preserved_issues,
        "first_failed_feature": first_failed,
    }


class FeatureModificationPort(Protocol):
    simulated: bool

    def active_configuration(self) -> str: ...
    def read_parameter(self, parameter: str, unit: str) -> float: ...
    def write_parameter(self, parameter: str, value: float, unit: str, configuration: str) -> None: ...
    def rebuild(self, force: bool = True) -> bool: ...
    def list_feature_states(self) -> list[dict[str, Any]]: ...
    def checkpoint(self) -> Any: ...
    def restore(self, checkpoint: Any) -> None: ...


class MockFeaturePort:
    """纯内存特征修改模拟端口，支持参数读写、错误注入与检查点回滚。"""

    simulated: bool = True

    def __init__(
        self,
        *,
        configuration: str,
        parameters: dict[str, float],
        features: list[dict[str, Any]],
        rebuild_succeeds: bool = True,
        post_rebuild_features: list[dict[str, Any]] | None = None,
        readback_overrides: dict[str, float] | None = None,
        fail_on_write_parameter: str | None = None,
    ) -> None:
        self._configuration = configuration
        self._parameters = {str(k): float(v) for k, v in parameters.items()}
        self._features = deepcopy(features)
        self._rebuild_succeeds = rebuild_succeeds
        self._post_rebuild_features = deepcopy(post_rebuild_features) if post_rebuild_features is not None else None
        self._readback_overrides = dict(readback_overrides or {})
        self._fail_on_write_parameter = fail_on_write_parameter
        self._rebuilt_after_write = False

    def active_configuration(self) -> str:
        return self._configuration

    def read_parameter(self, parameter: str, unit: str) -> float:
        if parameter not in self._parameters:
            raise KeyError(f"模型参数不存在：{parameter!r}")
        if self._rebuilt_after_write and parameter in self._readback_overrides:
            return float(self._readback_overrides[parameter])
        return float(self._parameters[parameter])

    def write_parameter(self, parameter: str, value: float, unit: str, configuration: str) -> None:
        if configuration != self._configuration:
            raise RuntimeError(f"当前激活配置 {self._configuration!r} 与目标配置 {configuration!r} 不一致")
        if parameter not in self._parameters:
            raise KeyError(f"模型参数不存在：{parameter!r}")
        if self._fail_on_write_parameter == parameter:
            raise RuntimeError(f"模拟写入参数 {parameter!r} 失败")
        self._parameters[parameter] = float(value)

    def rebuild(self, force: bool = True) -> bool:
        self._rebuilt_after_write = True
        if self._post_rebuild_features is not None:
            self._features = deepcopy(self._post_rebuild_features)
        return bool(self._rebuild_succeeds)

    def list_feature_states(self) -> list[dict[str, Any]]:
        return deepcopy(self._features)

    def checkpoint(self) -> dict[str, Any]:
        return {
            "configuration": self._configuration,
            "parameters": deepcopy(self._parameters),
            "features": deepcopy(self._features),
            "rebuilt_after_write": self._rebuilt_after_write,
        }

    def restore(self, checkpoint: dict[str, Any]) -> None:
        self._configuration = checkpoint["configuration"]
        self._parameters = deepcopy(checkpoint["parameters"])
        self._features = deepcopy(checkpoint["features"])
        self._rebuilt_after_write = False
        # 回滚后模拟恢复到健康重建状态
        self._rebuild_succeeds = True
        self._post_rebuild_features = None
        self._readback_overrides = {}


def _read_feature_error_code(feature: Any) -> int:
    """读取特征错误码；真实 COM 对象按 SW2025 规则传 BYREF VARIANT，打桩对象直接调用。"""
    if hasattr(feature, "_oleobj_"):
        try:
            from src.a01_next.native_production import feature_error

            return int(feature_error(feature))
        except ImportError:
            import pythoncom
            from win32com.client import Dispatch, VARIANT
            from sw_compat.com_access import com_int

            target = feature
            module_name = getattr(type(feature), "__module__", "") or ""
            if "gen_py" in module_name:
                target = Dispatch(feature._oleobj_)
            warning = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_BOOL, False)
            res = target.GetErrorCode2(warning)
            return com_int(res[0] if isinstance(res, tuple) else res)
    if hasattr(feature, "GetErrorCode2"):
        res = feature.GetErrorCode2(False)
        return int(res[0] if isinstance(res, tuple) else res)
    return 0


def _typed_if_com(obj: Any, interface: str) -> Any:
    if obj is not None and hasattr(obj, "_oleobj_"):
        import solidworks_generator as sw

        return sw._as_interface(sw.ensure_solidworks_typelib(), obj, interface)
    return obj


class SolidWorksFeaturePort:
    """SolidWorks 原生特征参数修改端口（延迟导入 COM，仅作用于已打开的受管工作副本）。"""

    simulated: bool = False

    def __init__(self, model: Any, *, driver: Any = None, tracked_parameters: list[str] | None = None) -> None:
        self.model = model
        self.driver = driver
        self._tracked_parameters = list(tracked_parameters or ())
        self._model_doc2 = None

    def _guard(self) -> None:
        if self.driver is not None and hasattr(self.driver, "guard"):
            self.driver.guard()

    def _model2(self) -> Any:
        if self._model_doc2 is None:
            self._model_doc2 = _typed_if_com(self.model, "IModelDoc2")
        return self._model_doc2

    def active_configuration(self) -> str:
        from ql5050px.native_machine import read_member

        self._guard()
        model2 = self._model2()
        mgr = _typed_if_com(read_member(model2, "ConfigurationManager"), "IConfigurationManager")
        cfg = _typed_if_com(read_member(mgr, "ActiveConfiguration"), "IConfiguration")
        name = str(read_member(cfg, "Name") or "").strip()
        if not name:
            raise RuntimeError("未能读取当前激活配置名称")
        return name

    @staticmethod
    def _to_si(value: float, unit: str) -> float:
        if unit == "mm":
            return float(value) / 1000.0
        if unit == "deg":
            return math.radians(float(value))
        raise ValueError(f"不支持的原生单位：{unit!r}")

    @staticmethod
    def _from_si(value_si: float, unit: str) -> float:
        if unit == "mm":
            return float(value_si) * 1000.0
        if unit == "deg":
            return math.degrees(float(value_si))
        raise ValueError(f"不支持的原生单位：{unit!r}")

    def read_parameter(self, parameter: str, unit: str) -> float:
        from ql5050px.native_machine import read_member

        self._guard()
        dim = _typed_if_com(self._model2().Parameter(parameter), "IDimension")
        if dim is None:
            raise RuntimeError(f"无法定位原生尺寸参数：{parameter!r}")
        raw_val = float(read_member(dim, "SystemValue"))
        if not math.isfinite(raw_val):
            raise RuntimeError(f"读取到的原生尺寸无效：{parameter!r}")
        return self._from_si(raw_val, unit)

    def write_parameter(self, parameter: str, value: float, unit: str, configuration: str) -> None:
        from ql5050px.native_machine import read_member

        self._guard()
        if self.active_configuration() != configuration:
            raise RuntimeError(f"激活配置与目标配置 {configuration!r} 不一致，拒绝写入")
        model2 = self._model2()
        dim = _typed_if_com(model2.Parameter(parameter), "IDimension")
        if dim is None:
            raise RuntimeError(f"无法定位原生尺寸参数：{parameter!r}")
        val_si = self._to_si(value, unit)
        configs = tuple(read_member(model2, "GetConfigurationNames") or ())
        if configs == (configuration,):
            dim.SystemValue = val_si
        else:
            rc = int(dim.SetSystemValue3(val_si, 3, [configuration]))
            if rc != 0:
                raise RuntimeError(f"配置 {configuration!r} 写入尺寸 {parameter!r} 被 SolidWorks 拒绝，返回码={rc}")
        if parameter not in self._tracked_parameters:
            self._tracked_parameters.append(parameter)

    def rebuild(self, force: bool = True) -> bool:
        from ql5050px.native_machine import read_member

        self._guard()
        model2 = self._model2()
        if force and hasattr(model2, "ForceRebuild3"):
            return bool(model2.ForceRebuild3(False))
        return bool(read_member(model2, "EditRebuild3"))

    def list_feature_states(self) -> list[dict[str, Any]]:
        from ql5050px.native_machine import read_member

        self._guard()
        states: list[dict[str, Any]] = []
        seen_keys: set[tuple[str, str]] = set()

        def _collect_state(raw_feat: Any) -> Any:
            f_obj = _typed_if_com(raw_feat, "IFeature")
            name = str(read_member(f_obj, "Name") or "")
            feat_type = str(read_member(f_obj, "GetTypeName2") or "")
            dedup_key = (name, feat_type)
            if dedup_key in seen_keys:
                return f_obj
            seen_keys.add(dedup_key)

            suppressed = False
            if hasattr(f_obj, "IsSuppressed2"):
                try:
                    raw_sup = f_obj.IsSuppressed2(1, None)
                    suppressed = bool(
                        raw_sup[0] if isinstance(raw_sup, (tuple, list)) and raw_sup else raw_sup
                    )
                except Exception:
                    try:
                        suppressed = bool(read_member(f_obj, "IsSuppressed")) if hasattr(f_obj, "IsSuppressed") else False
                    except Exception:
                        suppressed = False
            elif hasattr(f_obj, "IsSuppressed"):
                suppressed = bool(read_member(f_obj, "IsSuppressed"))

            code = _read_feature_error_code(f_obj)
            states.append(
                {
                    "name": name,
                    "type": feat_type,
                    "error_code": code,
                    "warning": False,
                    "suppressed": suppressed,
                }
            )
            return f_obj

        feat = read_member(self._model2(), "FirstFeature")
        steps = 0
        while feat is not None and steps < 1024:
            steps += 1
            feat_typed = _collect_state(feat)
            if hasattr(feat_typed, "GetFirstSubFeature"):
                try:
                    sub = read_member(feat_typed, "GetFirstSubFeature")
                    sub_steps = 0
                    while sub is not None and sub_steps < 128:
                        sub_steps += 1
                        sub_typed = _collect_state(sub)
                        sub = read_member(sub_typed, "GetNextSubFeature")
                except Exception:
                    pass
            feat = read_member(feat_typed, "GetNextFeature")
        return states

    def checkpoint(self) -> dict[str, Any]:
        from ql5050px.native_machine import read_member

        self._guard()
        cfg = self.active_configuration()
        model2 = self._model2()
        saved_si: dict[str, float] = {}
        for name in self._tracked_parameters:
            dim = _typed_if_com(model2.Parameter(name), "IDimension")
            if dim is not None:
                saved_si[name] = float(read_member(dim, "SystemValue"))
        return {"configuration": cfg, "parameters_si": saved_si}

    def restore(self, checkpoint: dict[str, Any]) -> None:
        from ql5050px.native_machine import read_member

        self._guard()
        cfg = checkpoint["configuration"]
        model2 = self._model2()
        configs = tuple(read_member(model2, "GetConfigurationNames") or ())
        for name, val_si in checkpoint["parameters_si"].items():
            dim = _typed_if_com(model2.Parameter(name), "IDimension")
            if dim is None:
                raise RuntimeError(f"回滚时无法定位尺寸参数：{name!r}")
            if configs == (cfg,):
                dim.SystemValue = float(val_si)
            else:
                rc = int(dim.SetSystemValue3(float(val_si), 3, [cfg]))
                if rc != 0:
                    raise RuntimeError(f"回滚写入参数 {name!r} 失败，返回码={rc}")


def execute_feature_modifications(
    plan: dict[str, Any],
    port: FeatureModificationPort,
    *,
    rollback_on_error: bool = True,
    readback_tol: float = 1e-4,
) -> dict[str, Any]:
    """在检查点保护下执行已确认的特征修改计划，失败或有重建错误时可自动回滚。"""
    if not isinstance(plan, dict) or plan.get("kind") != "feature_modification_plan":
        raise ValueError("需要有效的 feature_modification_plan 对象")
    expected_sha = plan.get("plan_sha256")
    payload = {k: v for k, v in plan.items() if k != "plan_sha256"}
    if not expected_sha or _digest(payload) != expected_sha:
        raise ValueError("特征修改计划校验和不一致，请重新规划")
    if (
        plan.get("status") != "ready"
        or plan.get("errors")
        or plan.get("conflicts")
        or plan.get("pending_confirmation")
    ):
        raise ValueError("特征修改计划未就绪或仍存在未确认/冲突项，拒绝写入 CAD")

    tol = _finite_number(readback_tol, "readback_tol")
    if tol < 0:
        raise ValueError("readback_tol 不能为负数")

    target_cfg = plan["configuration"]
    actual_cfg = port.active_configuration()
    if actual_cfg != target_cfg:
        raise RuntimeError(f"当前激活配置({actual_cfg})与计划配置({target_cfg})不一致")

    # 若支持预追踪（原生端口），先注册拟改参数以保证 checkpoint 覆盖全部拟改参数
    if hasattr(port, "_tracked_parameters"):
        tracked = getattr(port, "_tracked_parameters")
        for mod in plan["ordered_modifications"]:
            if mod["parameter"] not in tracked:
                tracked.append(mod["parameter"])

    checkpoint = port.checkpoint()
    applied_changes: list[dict[str, Any]] = []
    rebuild_ok = False
    classification = {
        "rebuild_ok": False,
        "error_count": 0,
        "warning_count": 0,
        "errors": [],
        "warnings": [],
        "preserved_issues": [],
        "first_failed_feature": None,
    }
    failure_reasons: list[str] = []

    try:
        # 1. 先检查改前读回基线，再写入
        before_values: dict[str, float] = {}
        for mod in plan["ordered_modifications"]:
            param = mod["parameter"]
            unit = mod["unit"]
            before_val = _finite_number(port.read_parameter(param, unit), f"{param} 改前值")
            if mod.get("expected_before") is not None:
                if not math.isclose(before_val, mod["expected_before"], rel_tol=0.0, abs_tol=max(tol, 1e-3)):
                    raise RuntimeError(
                        f"参数 {param} 实机读回改前值({before_val})与计划({mod['expected_before']})不一致"
                    )
            before_values[mod["id"]] = before_val

        # 2. 按安全顺序逐项写入
        for mod in plan["ordered_modifications"]:
            port.write_parameter(mod["parameter"], mod["target_value"], mod["unit"], target_cfg)
            applied_changes.append(
                {
                    "id": mod["id"],
                    "kind": mod["kind"],
                    "feature": mod["feature"],
                    "parameter": mod["parameter"],
                    "unit": mod["unit"],
                    "before": before_values[mod["id"]],
                    "target": mod["target_value"],
                    "after": None,
                }
            )

        # 3. 强制重建
        rebuild_ok = bool(port.rebuild(force=True))
        if not rebuild_ok:
            failure_reasons.append("SolidWorks 重建返回失败")

        # 4. 逐项读回验证
        for row in applied_changes:
            after_val = _finite_number(port.read_parameter(row["parameter"], row["unit"]), f"{row['parameter']} 改后读回")
            row["after"] = after_val
            if not math.isclose(after_val, row["target"], rel_tol=0.0, abs_tol=tol):
                failure_reasons.append(
                    f"参数 {row['parameter']} 改后读回({after_val})与目标({row['target']})偏差超过容差 {tol}"
                )

        # 5. 特征树与保留特征核查
        classification = classify_rebuild_errors(
            port.list_feature_states(),
            preserve_features=plan.get("preserve_features"),
        )
        if classification["errors"]:
            failure_reasons.append(
                f"特征树检测到 {classification['error_count']} 处重建错误，首个失败特征：{classification['first_failed_feature']}"
            )
        if classification["preserved_issues"]:
            failure_reasons.append(
                f"保留特征完整性受损：{classification['preserved_issues'][0]['reason']}"
            )
    except Exception as exc:
        failure_reasons.append(f"执行特征修改过程异常：{exc}")

    simulated = bool(getattr(port, "simulated", True))
    rollback_executed = False
    rollback_succeeded: bool | None = None
    rollback_error: str | None = None

    if failure_reasons:
        if rollback_on_error:
            rollback_executed = True
            try:
                port.restore(checkpoint)
                rebuilt_after_restore = bool(port.rebuild(force=True))
                rollback_succeeded = rebuilt_after_restore
                if not rebuilt_after_restore:
                    rollback_error = "恢复检查点后重建仍返回失败"
            except Exception as rb_exc:
                rollback_succeeded = False
                rollback_error = str(rb_exc)
            status = "rolled_back" if rollback_succeeded else "rollback_failed"
        else:
            status = "errors_found"
    else:
        status = "applied_pending_verification" if simulated else "applied_native_pending_review"

    return {
        "schema_version": 1,
        "kind": "feature_modification_result",
        "part_id": plan["part_id"],
        "configuration": target_cfg,
        "plan_sha256": expected_sha,
        "status": status,
        "rebuild_status": "success" if (rebuild_ok and not failure_reasons) else "errors_found",
        "rebuild_errors": classification["errors"],
        "warnings": classification["warnings"],
        "preserved_issues": classification["preserved_issues"],
        "preserved_features_ok": len(classification["preserved_issues"]) == 0,
        "applied_changes": applied_changes,
        "failure_reasons": failure_reasons,
        "rollback_available": True,
        "rollback_executed": rollback_executed,
        "rollback_succeeded": rollback_succeeded,
        "rollback_error": rollback_error,
        "simulated_only": simulated,
        "cad_executed": (not simulated) and bool(applied_changes or rollback_executed),
        "production_approved": False,
    }


def format_modification_report(result: dict[str, Any]) -> str:
    """将特征修改执行与回滚结果格式化为中文报告。"""
    lines = [
        "═" * 52,
        f"  特征级修改执行报告 — {result.get('part_id', '')} ({result.get('configuration', '')})",
        "═" * 52,
        f"状态：{result.get('status', '')}",
        f"重建状态：{result.get('rebuild_status', '')}",
        f"保留特征完好：{result.get('preserved_features_ok', False)}",
        f"已执行回滚：{result.get('rollback_executed', False)}",
    ]
    if result.get("applied_changes"):
        lines.append("")
        lines.append("── 参数修改明细 ──")
        for row in result["applied_changes"]:
            lines.append(
                f"  [{row['kind']}] {row['feature']}.{row['parameter']}: "
                f"{row['before']} → {row['target']} (读回={row['after']} {row['unit']})"
            )
    if result.get("rebuild_errors"):
        lines.append("")
        lines.append("── 重建错误 ──")
        for err in result["rebuild_errors"]:
            lines.append(f"  {err['feature']} ({err['type']}): 错误码 {err['error_code']} — {err['diagnosis']}")
            lines.append(f"    建议：{err['suggestion']}")
    if result.get("failure_reasons"):
        lines.append("")
        lines.append("── 失败原因 ──")
        for reason in result["failure_reasons"]:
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
