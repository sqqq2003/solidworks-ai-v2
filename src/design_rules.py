"""设计规则引擎 (F4) — YAML 驱动的约束求解器，用于机型改型尺寸联动。

纯离线模块，不依赖 SolidWorks COM。
规则集以 dict（对应解析后的 YAML）传入，支持三种公式类型：
  - fixed:  固定值
  - linear: 线性表达式（安全求值，禁止 eval/exec）
  - count:  按间距约束计算数量
"""
from __future__ import annotations

import ast
import math
import operator
import re
from typing import Any

# ---------------------------------------------------------------------------
# 安全表达式求值器 — 仅允许 +, -, *, /, //, (), 数字字面量, 变量名
# ---------------------------------------------------------------------------

_SAFE_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
}

# 合法变量名：字母/下划线开头，仅含字母数字下划线
_VAR_RE = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')

# 表达式中不允许的字符模式（排除常规运算和标识符）
_REJECT_RE = re.compile(r'[^\w\s\+\-\*/\(\)\.]')


def _safe_eval(expr: str, variables: dict[str, float]) -> float:
    """安全求值：只支持四则运算、整除、括号、数字、变量名。"""
    if not isinstance(expr, str) or not expr.strip():
        raise ValueError(f"表达式为空或类型非法: {expr!r}")
    expr = expr.strip()
    # 快速拒绝：含有可疑字符
    if _REJECT_RE.search(expr):
        raise ValueError(f"表达式含有非法字符: {expr!r}")
    # 拒绝双下划线（属性访问攻击）
    if '__' in expr:
        raise ValueError(f"表达式含有非法标识符: {expr!r}")
    try:
        tree = ast.parse(expr, mode='eval')
    except SyntaxError as exc:
        raise ValueError(f"表达式语法错误: {expr!r}") from exc
    return _eval_node(tree.body, variables)


def _eval_node(node: ast.AST, variables: dict[str, float]) -> float:
    """递归求值 AST 节点。"""
    if isinstance(node, ast.Constant):
        if isinstance(node.value, (int, float)):
            return float(node.value)
        raise ValueError(f"不支持的常量类型: {type(node.value).__name__}")
    if isinstance(node, ast.Name):
        name = node.id
        if not _VAR_RE.match(name):
            raise ValueError(f"非法变量名: {name!r}")
        if name not in variables:
            raise ValueError(f"未定义的变量: {name!r}")
        return float(variables[name])
    if isinstance(node, ast.BinOp):
        op_type = type(node.op)
        if op_type not in _SAFE_OPS:
            raise ValueError(f"不支持的运算符: {op_type.__name__}")
        left = _eval_node(node.left, variables)
        right = _eval_node(node.right, variables)
        if op_type in (ast.Div, ast.FloorDiv) and right == 0:
            raise ValueError("除数为零")
        return _SAFE_OPS[op_type](left, right)
    if isinstance(node, ast.UnaryOp):
        if isinstance(node.op, ast.USub):
            return -_eval_node(node.operand, variables)
        if isinstance(node.op, ast.UAdd):
            return +_eval_node(node.operand, variables)
        raise ValueError(f"不支持的一元运算符: {type(node.op).__name__}")
    raise ValueError(f"不支持的 AST 节点: {type(node).__name__}")


# ---------------------------------------------------------------------------
# 规则集校验
# ---------------------------------------------------------------------------

_REQUIRED_TOP = {'machine', 'rules', 'variables'}
_REQUIRED_RULE = {'id', 'name', 'targets', 'formula'}
_VALID_FORMULAS = {'fixed', 'linear', 'count'}


def validate_ruleset(ruleset: dict) -> dict:
    """校验规则集结构。返回 {'valid': bool, 'errors': [...]}"""
    errors: list[str] = []
    if not isinstance(ruleset, dict):
        return {'valid': False, 'errors': ['规则集必须是 dict']}

    for key in _REQUIRED_TOP:
        if key not in ruleset:
            errors.append(f"缺少顶层字段: {key}")
    if errors:
        return {'valid': False, 'errors': errors}

    if not isinstance(ruleset['rules'], list) or len(ruleset['rules']) == 0:
        errors.append('rules 必须是非空列表')
    if not isinstance(ruleset['variables'], dict):
        errors.append('variables 必须是 dict')

    if errors:
        return {'valid': False, 'errors': errors}

    rule_ids: set[str] = set()
    for i, rule in enumerate(ruleset['rules']):
        prefix = f"rules[{i}]"
        if not isinstance(rule, dict):
            errors.append(f"{prefix}: 规则必须是 dict")
            continue
        for field in _REQUIRED_RULE:
            if field not in rule:
                errors.append(f"{prefix}: 缺少必需字段 '{field}'")
        rule_id = rule.get('id')
        if isinstance(rule_id, str):
            if rule_id in rule_ids:
                errors.append(f"{prefix}: 重复的 rule id '{rule_id}'")
            rule_ids.add(rule_id)
        formula = rule.get('formula')
        if isinstance(formula, str) and formula not in _VALID_FORMULAS:
            errors.append(f"{prefix}: 未知公式类型 '{formula}'")
        if formula == 'fixed' and 'value_mm' not in rule:
            errors.append(f"{prefix}: fixed 公式需要 'value_mm' 字段")
        if formula == 'linear' and 'expression' not in rule:
            errors.append(f"{prefix}: linear 公式需要 'expression' 字段")
        if formula == 'count':
            for field in ('pitch_expression', 'effective_length_expression'):
                if field not in rule:
                    errors.append(f"{prefix}: count 公式需要 '{field}' 字段")
        if not isinstance(rule.get('targets'), list) or len(rule.get('targets', [])) == 0:
            errors.append(f"{prefix}: targets 必须是非空列表")

    return {'valid': len(errors) == 0, 'errors': errors}


# ---------------------------------------------------------------------------
# 变量解析
# ---------------------------------------------------------------------------

def resolve_variables(ruleset: dict, inputs: dict) -> dict:
    """根据 inputs 和 defaults 解析所有变量。

    返回 {'resolved': {name: value}, 'missing': [names], 'conflicts': [...]}
    """
    variables = ruleset.get('variables', {})
    resolved: dict[str, float] = {}
    missing: list[str] = []
    conflicts: list[str] = []

    for name, spec in variables.items():
        if name in inputs:
            val = inputs[name]
            if not isinstance(val, (int, float)) or not math.isfinite(val):
                conflicts.append(f"变量 '{name}' 输入值非法: {val!r}")
                continue
            resolved[name] = float(val)
        elif 'default' in spec:
            resolved[name] = float(spec['default'])
        else:
            missing.append(name)

    return {'resolved': resolved, 'missing': missing, 'conflicts': conflicts}


# ---------------------------------------------------------------------------
# 单条规则求值
# ---------------------------------------------------------------------------

def _evaluate_fixed(rule: dict, resolved: dict) -> dict:
    """求值 fixed 规则。"""
    return {
        'rule_id': rule['id'],
        'name': rule['name'],
        'targets': rule['targets'],
        'computed_value': float(rule['value_mm']),
        'unit': 'mm',
        'status': 'ok',
    }


def _evaluate_linear(rule: dict, resolved: dict) -> dict:
    """求值 linear 规则。"""
    depends = rule.get('depends_on', [])
    unresolved = [d for d in depends if d not in resolved]
    if unresolved:
        return {
            'rule_id': rule['id'],
            'name': rule['name'],
            'targets': rule['targets'],
            'computed_value': None,
            'unit': 'mm',
            'status': 'unresolved',
            'depends_unresolved': unresolved,
        }
    try:
        value = _safe_eval(rule['expression'], resolved)
    except ValueError as exc:
        return {
            'rule_id': rule['id'],
            'name': rule['name'],
            'targets': rule['targets'],
            'computed_value': None,
            'unit': 'mm',
            'status': 'unresolved',
            'depends_unresolved': [],
            'conflict_reason': str(exc),
        }
    return {
        'rule_id': rule['id'],
        'name': rule['name'],
        'targets': rule['targets'],
        'computed_value': value,
        'unit': 'mm',
        'status': 'ok',
    }


def _evaluate_count(rule: dict, resolved: dict) -> dict:
    """求值 count 规则 — 按间距约束计算数量。"""
    result_base = {
        'rule_id': rule['id'],
        'name': rule['name'],
        'targets': rule['targets'],
        'unit': 'pcs',
    }
    # 解析有效长度和间距
    try:
        eff_len = _safe_eval(rule['effective_length_expression'], resolved)
        pitch = _safe_eval(rule['pitch_expression'], resolved)
    except ValueError as exc:
        return {**result_base, 'computed_value': None, 'status': 'unresolved',
                'depends_unresolved': [], 'conflict_reason': str(exc)}

    if pitch <= 0:
        return {**result_base, 'computed_value': None, 'status': 'conflict',
                'conflict_reason': f"间距 {pitch}mm 必须为正数"}
    if eff_len <= 0:
        return {**result_base, 'computed_value': None, 'status': 'conflict',
                'conflict_reason': f"有效长度 {eff_len}mm 必须为正数"}

    count = math.floor(eff_len / pitch) + 1
    actual_pitch = eff_len / max(count - 1, 1)

    # 检查约束
    constraint = rule.get('constraint', {})
    min_pitch = constraint.get('min_pitch_mm')
    max_pitch = constraint.get('max_pitch_mm')

    conflict_reason = None
    if min_pitch is not None and actual_pitch < min_pitch:
        # 间距太小 — 减少数量
        if eff_len > 0 and min_pitch > 0:
            count = max(math.floor(eff_len / max_pitch) + 1, 2) if max_pitch else count
            actual_pitch = eff_len / max(count - 1, 1)
        if actual_pitch < min_pitch:
            conflict_reason = (
                f"间距 {actual_pitch:.1f}mm 不满足最小间距 {min_pitch}mm 的约束，需工程确认"
            )
    if max_pitch is not None and actual_pitch > max_pitch:
        # 间距太大 — 增加数量
        if eff_len > 0 and max_pitch > 0:
            count = max(math.ceil(eff_len / max_pitch) + 1, 2)
            actual_pitch = eff_len / max(count - 1, 1)
        if actual_pitch > max_pitch:
            conflict_reason = (
                f"间距 {actual_pitch:.1f}mm 不满足最大间距 {max_pitch}mm 的约束，需工程确认"
            )

    status = 'conflict' if conflict_reason else 'ok'
    result = {
        **result_base,
        'computed_value': count,
        'actual_pitch_mm': actual_pitch,
        'status': status,
    }
    if conflict_reason:
        result['conflict_reason'] = conflict_reason
    return result


# ---------------------------------------------------------------------------
# 全部规则求值
# ---------------------------------------------------------------------------

def evaluate_rules(ruleset: dict, resolved_vars: dict) -> dict:
    """对所有规则求值。

    返回 {
        'results': [...],
        'conflicts': [...],
        'status': 'ok' | 'has_conflicts' | 'has_unresolved'
    }
    """
    results: list[dict] = []
    conflicts: list[dict] = []

    for rule in ruleset.get('rules', []):
        formula = rule.get('formula')
        if formula == 'fixed':
            r = _evaluate_fixed(rule, resolved_vars)
        elif formula == 'linear':
            r = _evaluate_linear(rule, resolved_vars)
        elif formula == 'count':
            r = _evaluate_count(rule, resolved_vars)
        else:
            r = {
                'rule_id': rule.get('id', '?'),
                'name': rule.get('name', '?'),
                'targets': rule.get('targets', []),
                'computed_value': None,
                'unit': 'mm',
                'status': 'unresolved',
                'conflict_reason': f"未知公式类型: {formula}",
            }
        results.append(r)
        if r['status'] == 'conflict':
            conflicts.append(r)

    has_unresolved = any(r['status'] == 'unresolved' for r in results)
    has_conflicts = len(conflicts) > 0
    if has_unresolved:
        status = 'has_unresolved'
    elif has_conflicts:
        status = 'has_conflicts'
    else:
        status = 'ok'

    return {'results': results, 'conflicts': conflicts, 'status': status}


# ---------------------------------------------------------------------------
# 改型前后对比
# ---------------------------------------------------------------------------

def compare_resize(ruleset: dict, before_inputs: dict, after_inputs: dict) -> dict:
    """对比两组参数通过相同规则集的求值结果。

    返回 {
        'changes': [{'rule_id', 'name', 'before', 'after', 'delta'}],
        'unchanged': [...],
        'new_conflicts': [...],
        'status': 'ok' | 'has_conflicts'
    }
    """
    before_resolved = resolve_variables(ruleset, before_inputs)
    after_resolved = resolve_variables(ruleset, after_inputs)

    before_eval = evaluate_rules(ruleset, before_resolved['resolved'])
    after_eval = evaluate_rules(ruleset, after_resolved['resolved'])

    # 按 rule_id 建索引
    before_map = {r['rule_id']: r for r in before_eval['results']}
    after_map = {r['rule_id']: r for r in after_eval['results']}

    changes: list[dict] = []
    unchanged: list[dict] = []
    new_conflicts: list[dict] = []

    for rule_id, after_r in after_map.items():
        before_r = before_map.get(rule_id)
        bv = before_r['computed_value'] if before_r else None
        av = after_r['computed_value']

        # 新增冲突检测
        if after_r['status'] == 'conflict':
            before_was_conflict = before_r and before_r['status'] == 'conflict'
            if not before_was_conflict:
                new_conflicts.append(after_r)

        if bv is not None and av is not None and bv != av:
            delta = av - bv
            changes.append({
                'rule_id': rule_id,
                'name': after_r['name'],
                'before': bv,
                'after': av,
                'delta': delta,
            })
        elif bv == av:
            unchanged.append({
                'rule_id': rule_id,
                'name': after_r.get('name', ''),
            })

    status = 'has_conflicts' if new_conflicts else 'ok'
    return {
        'changes': changes,
        'unchanged': unchanged,
        'new_conflicts': new_conflicts,
        'status': status,
    }
