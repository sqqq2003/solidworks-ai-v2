"""设计规则引擎 (F4) 离线测试。"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

# 确保 src 在 sys.path 中
_SRC = str(Path(__file__).resolve().parent.parent / 'src')
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from design_rules import (
    _safe_eval,
    compare_resize,
    evaluate_rules,
    resolve_variables,
    validate_ruleset,
)

# ---------------------------------------------------------------------------
# 测试用规则集
# ---------------------------------------------------------------------------

SAMPLE_RULESET = {
    "machine": "QL-5050PX",
    "rules": [
        {
            "id": "end_clearance",
            "name": "端距保持",
            "targets": ["横梁", "护板"],
            "formula": "fixed",
            "value_mm": 50.0,
            "description": "端距固定为50mm",
        },
        {
            "id": "beam_length",
            "name": "横梁长度",
            "targets": ["横梁-左", "横梁-右"],
            "formula": "linear",
            "expression": "box_width + 2 * end_clearance",
            "depends_on": ["box_width", "end_clearance"],
        },
        {
            "id": "roller_length",
            "name": "滚筒长度",
            "targets": ["滚筒"],
            "formula": "linear",
            "expression": "box_width - 2 * roller_gap",
            "depends_on": ["box_width", "roller_gap"],
        },
        {
            "id": "roller_count",
            "name": "滚筒数量",
            "targets": ["滚筒"],
            "formula": "count",
            "pitch_expression": "roller_pitch",
            "effective_length_expression": "conveyor_length - 2 * end_clearance",
            "constraint": {"min_pitch_mm": 60, "max_pitch_mm": 120},
            "description": "按间距约束增减滚筒数量",
        },
        {
            "id": "mounting_hole_x",
            "name": "安装孔跟随",
            "targets": ["支架-左", "支架-右"],
            "formula": "linear",
            "expression": "beam_end_offset + 25",
            "depends_on": ["beam_end_offset"],
        },
    ],
    "variables": {
        "box_width": {"label": "箱宽", "unit": "mm"},
        "end_clearance": {"label": "端距", "unit": "mm", "default": 50.0},
        "roller_gap": {"label": "滚筒间隙", "unit": "mm", "default": 10.0},
        "roller_pitch": {"label": "滚筒间距", "unit": "mm"},
        "conveyor_length": {"label": "输送段长", "unit": "mm"},
        "beam_end_offset": {"label": "横梁端面偏移", "unit": "mm", "default": 0.0},
    },
}


# ===========================================================================
# 1. validate_ruleset — 合法规则集
# ===========================================================================

def test_validate_valid_ruleset():
    result = validate_ruleset(SAMPLE_RULESET)
    assert result['valid'] is True
    assert result['errors'] == []


# ===========================================================================
# 2. validate_ruleset — 缺少必需字段
# ===========================================================================

def test_validate_missing_fields():
    # 缺少 machine
    bad = {"rules": [], "variables": {}}
    result = validate_ruleset(bad)
    assert result['valid'] is False
    assert any('machine' in e for e in result['errors'])

    # 规则缺少 id
    bad2 = {
        "machine": "X",
        "rules": [{"name": "x", "targets": ["a"], "formula": "fixed", "value_mm": 1}],
        "variables": {},
    }
    result2 = validate_ruleset(bad2)
    assert result2['valid'] is False
    assert any("'id'" in e for e in result2['errors'])


# ===========================================================================
# 3. resolve_variables — 全部通过 inputs 显式提供
# ===========================================================================

def test_resolve_all_from_inputs():
    inputs = {
        "box_width": 500,
        "end_clearance": 60,
        "roller_gap": 15,
        "roller_pitch": 80,
        "conveyor_length": 2000,
        "beam_end_offset": 10,
    }
    result = resolve_variables(SAMPLE_RULESET, inputs)
    assert result['missing'] == []
    assert result['conflicts'] == []
    assert result['resolved']['box_width'] == 500.0
    assert result['resolved']['end_clearance'] == 60.0  # 覆盖默认值


# ===========================================================================
# 4. resolve_variables — 缺失值使用默认值
# ===========================================================================

def test_resolve_with_defaults():
    inputs = {
        "box_width": 500,
        "roller_pitch": 80,
        "conveyor_length": 2000,
    }
    result = resolve_variables(SAMPLE_RULESET, inputs)
    assert result['missing'] == []
    assert result['resolved']['end_clearance'] == 50.0
    assert result['resolved']['roller_gap'] == 10.0
    assert result['resolved']['beam_end_offset'] == 0.0


# ===========================================================================
# 5. resolve_variables — 缺失且无默认值
# ===========================================================================

def test_resolve_missing_no_default():
    inputs = {"end_clearance": 50}  # box_width 等缺失且无默认值
    result = resolve_variables(SAMPLE_RULESET, inputs)
    assert 'box_width' in result['missing']
    assert 'roller_pitch' in result['missing']
    assert 'conveyor_length' in result['missing']


# ===========================================================================
# 6. evaluate_rules — linear 公式正确计算
# ===========================================================================

def test_evaluate_linear_rules():
    resolved = {
        "box_width": 500.0,
        "end_clearance": 50.0,
        "roller_gap": 10.0,
        "roller_pitch": 100.0,
        "conveyor_length": 2000.0,
        "beam_end_offset": 0.0,
    }
    result = evaluate_rules(SAMPLE_RULESET, resolved)

    by_id = {r['rule_id']: r for r in result['results']}

    # beam_length = 500 + 2 * 50 = 600
    assert by_id['beam_length']['computed_value'] == 600.0
    assert by_id['beam_length']['status'] == 'ok'

    # roller_length = 500 - 2 * 10 = 480
    assert by_id['roller_length']['computed_value'] == 480.0
    assert by_id['roller_length']['status'] == 'ok'

    # mounting_hole_x = 0 + 25 = 25
    assert by_id['mounting_hole_x']['computed_value'] == 25.0

    # end_clearance (fixed) = 50
    assert by_id['end_clearance']['computed_value'] == 50.0


# ===========================================================================
# 7. evaluate_rules — count 公式 + 约束满足
# ===========================================================================

def test_evaluate_count_with_constraint():
    """间距 100mm，有效长度 1900mm → count=20, 实际间距 100mm ∈ [60, 120]"""
    resolved = {
        "box_width": 500.0,
        "end_clearance": 50.0,
        "roller_gap": 10.0,
        "roller_pitch": 100.0,
        "conveyor_length": 2000.0,
        "beam_end_offset": 0.0,
    }
    result = evaluate_rules(SAMPLE_RULESET, resolved)
    by_id = {r['rule_id']: r for r in result['results']}
    rc = by_id['roller_count']

    # effective_length = 2000 - 2 * 50 = 1900
    # count = floor(1900 / 100) + 1 = 20
    assert rc['computed_value'] == 20
    assert rc['status'] == 'ok'
    assert math.isclose(rc['actual_pitch_mm'], 100.0, abs_tol=0.01)


# ===========================================================================
# 8. evaluate_rules — count 公式间距冲突
# ===========================================================================

def test_evaluate_count_conflict():
    """间距 50mm < min_pitch 60mm → 应报告冲突。"""
    resolved = {
        "box_width": 500.0,
        "end_clearance": 50.0,
        "roller_gap": 10.0,
        "roller_pitch": 50.0,         # 过小
        "conveyor_length": 2000.0,
        "beam_end_offset": 0.0,
    }
    result = evaluate_rules(SAMPLE_RULESET, resolved)
    by_id = {r['rule_id']: r for r in result['results']}
    rc = by_id['roller_count']

    # 初始 count = floor(1900/50)+1 = 39, actual_pitch ≈ 50
    # 调整后 count = floor(1900/120)+1 = 16+1=17, actual_pitch = 1900/16 ≈ 118.75 → ok
    # 但original pitch 50 triggers the adjustment path
    # 只要最终 actual_pitch >= 60，不应冲突
    # 如果调整后仍冲突，则有冲突
    # 用更极端的案例来确保冲突
    pass

    # 用极端案例：有效长度很短，使得无论如何间距都太小
    short_ruleset = {
        "machine": "X",
        "rules": [{
            "id": "rc",
            "name": "数量",
            "targets": ["r"],
            "formula": "count",
            "pitch_expression": "p",
            "effective_length_expression": "L",
            "constraint": {"min_pitch_mm": 60, "max_pitch_mm": 120},
        }],
        "variables": {"p": {"label": "p", "unit": "mm"}, "L": {"label": "L", "unit": "mm"}},
    }
    # L=100, p=30 → count = floor(100/30)+1 = 4, actual = 100/3 ≈ 33.3 < 60
    # 调整: count = floor(100/120)+1 = 1+1=2, actual = 100/1 = 100 → ok
    # 再试 L=50, p=30
    # count = floor(50/30)+1 = 2, actual = 50/1 = 50 < 60
    # 调整: count = floor(50/120)+1 = 0+1=1 → max(1,2)=2, actual = 50/1 = 50 < 60 → conflict!
    r2 = evaluate_rules(short_ruleset, {"p": 30.0, "L": 50.0})
    rc2 = r2['results'][0]
    assert rc2['status'] == 'conflict'
    assert '不满足最小间距' in rc2['conflict_reason']
    assert r2['status'] == 'has_conflicts'


# ===========================================================================
# 9. compare_resize — box_width 变化传播
# ===========================================================================

def test_compare_resize_width_change():
    before = {
        "box_width": 500,
        "roller_pitch": 100,
        "conveyor_length": 2000,
    }
    after = {
        "box_width": 600,
        "roller_pitch": 100,
        "conveyor_length": 2000,
    }
    result = compare_resize(SAMPLE_RULESET, before, after)
    assert result['status'] == 'ok'

    changes_by_id = {c['rule_id']: c for c in result['changes']}
    # beam_length: (500+100) → (600+100) = 700, delta = +100
    assert 'beam_length' in changes_by_id
    assert changes_by_id['beam_length']['delta'] == 100.0

    # roller_length: (500-20) → (600-20) = 580, delta = +100
    assert 'roller_length' in changes_by_id
    assert changes_by_id['roller_length']['delta'] == 100.0

    # end_clearance (fixed) 不变
    unchanged_ids = [u['rule_id'] for u in result['unchanged']]
    assert 'end_clearance' in unchanged_ids


# ===========================================================================
# 10. 表达式安全性 — 注入拒绝
# ===========================================================================

@pytest.mark.parametrize("bad_expr", [
    "__import__('os').system('echo pwned')",
    "open('/etc/passwd')",
    "lambda: 1",
    "eval('1+1')",
    "[x for x in range(10)]",
    "x.__class__",
    "{1: 2}",
])
def test_expression_safety(bad_expr):
    with pytest.raises(ValueError):
        _safe_eval(bad_expr, {"x": 1.0})


# ===========================================================================
# 附加：safe_eval 正常运算
# ===========================================================================

def test_safe_eval_basic():
    assert _safe_eval("a + b * 2", {"a": 10, "b": 5}) == 20.0
    assert _safe_eval("(a - b) // 3", {"a": 10, "b": 1}) == 3.0
    assert _safe_eval("-a + b", {"a": 10, "b": 5}) == -5.0


# ===========================================================================
# 附加：validate — 空 rules / 非法 formula
# ===========================================================================

def test_validate_empty_rules():
    bad = {"machine": "X", "rules": [], "variables": {}}
    result = validate_ruleset(bad)
    assert result['valid'] is False


def test_validate_unknown_formula():
    bad = {
        "machine": "X",
        "rules": [{"id": "a", "name": "a", "targets": ["x"], "formula": "magic"}],
        "variables": {},
    }
    result = validate_ruleset(bad)
    assert result['valid'] is False
    assert any('magic' in e for e in result['errors'])
