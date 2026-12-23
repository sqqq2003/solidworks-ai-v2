"""零件级影响分析引擎离线测试 — 不依赖 SolidWorks。"""
import unittest
from impact_analysis import build_dependency_graph, analyze_impact, format_impact_report


# ---------------------------------------------------------------------------
# 通用测试 fixture
# ---------------------------------------------------------------------------

def _simple_catalog():
    """最小装配树: machine → frame → beam-left, beam-right; machine → conveyor → roller; machine → left_drive → motor."""
    return {
        'machine': {
            'id': 'machine', 'type': 'assembly', 'module': 'machine',
            'component_kind': 'editable',
            'children': [
                {'id': 'frame', 'ref': 'frame'},
                {'id': 'conveyor', 'ref': 'conveyor'},
                {'id': 'left_drive', 'ref': 'left_drive'},
                {'id': 'sealing', 'ref': 'sealing'},
            ],
        },
        'frame': {
            'id': 'frame', 'type': 'assembly', 'module': 'frame',
            'component_kind': 'editable',
            'children': [
                {'id': 'beam-left', 'ref': 'beam-left'},
                {'id': 'beam-right', 'ref': 'beam-right'},
            ],
        },
        'beam-left': {
            'id': 'beam-left', 'type': 'part', 'module': 'frame',
            'component_kind': 'editable', 'children': [],
            'material': 'Q235',
        },
        'beam-right': {
            'id': 'beam-right', 'type': 'part', 'module': 'frame',
            'component_kind': 'editable', 'children': [],
            'material': 'Q235',
        },
        'conveyor': {
            'id': 'conveyor', 'type': 'assembly', 'module': 'conveyor',
            'component_kind': 'editable',
            'children': [{'id': 'roller', 'ref': 'roller'}],
        },
        'roller': {
            'id': 'roller', 'type': 'part', 'module': 'conveyor',
            'component_kind': 'editable', 'children': [],
        },
        'left_drive': {
            'id': 'left_drive', 'type': 'assembly', 'module': 'left_drive',
            'component_kind': 'editable',
            'children': [
                {'id': 'motor', 'ref': 'motor'},
                {'id': 'bearing', 'ref': 'bearing'},
            ],
        },
        'motor': {
            'id': 'motor', 'type': 'part', 'module': 'left_drive',
            'component_kind': 'purchased', 'children': [],
        },
        'bearing': {
            'id': 'bearing', 'type': 'part', 'module': 'left_drive',
            'component_kind': 'purchased', 'children': [],
        },
        'sealing': {
            'id': 'sealing', 'type': 'assembly', 'module': 'sealing',
            'component_kind': 'editable',
            'children': [{'id': 'guard-left', 'ref': 'guard-left'}],
        },
        'guard-left': {
            'id': 'guard-left', 'type': 'part', 'module': 'sealing',
            'component_kind': 'editable', 'children': [],
        },
    }


def _width_rules():
    """箱宽变化规则: 横梁、滚筒和护板都跟随宽度变化。"""
    return [
        {
            'id': 'beam_length', 'name': '横梁长度',
            'targets': ['beam-left', 'beam-right'],
            'depends_on': [],
            'change_type': 'dimension',
        },
        {
            'id': 'roller_length', 'name': '滚筒长度',
            'targets': ['roller'],
            'depends_on': ['beam-left'],  # 滚筒长度取决于横梁
            'change_type': 'dimension',
        },
        {
            'id': 'guard_width', 'name': '护板宽度',
            'targets': ['guard-left'],
            'depends_on': ['beam-left'],
            'change_type': 'dimension',
        },
    ]


def _width_changes():
    return [
        {'rule_id': 'beam_length', 'name': '横梁长度', 'before': 600, 'after': 700, 'delta': 100},
        {'rule_id': 'roller_length', 'name': '滚筒长度', 'before': 580, 'after': 680, 'delta': 100},
        {'rule_id': 'guard_width', 'name': '护板宽度', 'before': 590, 'after': 690, 'delta': 100},
    ]


# ---------------------------------------------------------------------------
# 测试类
# ---------------------------------------------------------------------------

class TestBuildDependencyGraph(unittest.TestCase):
    def test_build_dependency_graph_basic(self):
        """图结构应包含所有 catalog 节点并正确关联规则。"""
        catalog = _simple_catalog()
        rules = _width_rules()
        graph = build_dependency_graph(catalog, rules)

        self.assertIn('beam-left', graph)
        self.assertIn('roller', graph)
        self.assertIn('motor', graph)
        # beam-left 受 beam_length 规则影响
        self.assertIn('beam_length', graph['beam-left']['rules_affecting'])
        # roller 依赖 beam-left
        self.assertIn('beam-left', graph['roller']['depends_on_parts'])
        # beam-left 被 roller 依赖
        self.assertIn('roller', graph['beam-left']['depended_by'])
        # motor 无规则影响
        self.assertEqual(graph['motor']['rules_affecting'], [])
        # 组件类型保留
        self.assertEqual(graph['motor']['component_kind'], 'purchased')

    def test_empty_rules(self):
        """空规则列表应产生图但无规则关联。"""
        graph = build_dependency_graph(_simple_catalog(), [])
        self.assertTrue(len(graph) > 0)
        for node in graph.values():
            self.assertEqual(node['rules_affecting'], [])


class TestAnalyzeImpact(unittest.TestCase):
    def test_affected_parts_width_change(self):
        """箱宽变化应影响横梁和滚筒。"""
        result = analyze_impact(_simple_catalog(), _width_rules(), _width_changes())
        affected_ids = {p['id'] for p in result['affected_parts']}
        self.assertIn('beam-left', affected_ids)
        self.assertIn('beam-right', affected_ids)
        self.assertIn('roller', affected_ids)
        self.assertIn('guard-left', affected_ids)

    def test_reusable_parts_untouched(self):
        """电机和轴承不受箱宽变化影响，应为可复用。"""
        result = analyze_impact(_simple_catalog(), _width_rules(), _width_changes())
        reusable_ids = {p['id'] for p in result['reusable_parts']}
        self.assertIn('motor', reusable_ids)
        self.assertIn('bearing', reusable_ids)

    def test_remake_vs_modify(self):
        """editable 零件尺寸变化 → remake, count 变化 → modify。"""
        rules = [
            {'id': 'r1', 'name': 'dim_rule', 'targets': ['beam-left'],
             'depends_on': [], 'change_type': 'dimension'},
            {'id': 'r2', 'name': 'count_rule', 'targets': ['beam-right'],
             'depends_on': [], 'change_type': 'count'},
        ]
        changes = [
            {'rule_id': 'r1', 'name': '长度', 'before': 100, 'after': 200, 'delta': 100},
            {'rule_id': 'r2', 'name': '数量', 'before': 2, 'after': 3, 'delta': 1},
        ]
        result = analyze_impact(_simple_catalog(), rules, changes)
        actions = {p['id']: p['action'] for p in result['affected_parts']}
        self.assertEqual(actions['beam-left'], 'remake')
        self.assertEqual(actions['beam-right'], 'modify')

    def test_purchased_always_reusable(self):
        """外购件即使被规则标记也应保持可复用。"""
        rules = [
            {'id': 'motor_rule', 'name': '电机规格', 'targets': ['motor'],
             'depends_on': [], 'change_type': 'dimension'},
        ]
        changes = [
            {'rule_id': 'motor_rule', 'name': '电机', 'before': 1, 'after': 2, 'delta': 1},
        ]
        result = analyze_impact(_simple_catalog(), rules, changes)
        reusable_ids = {p['id'] for p in result['reusable_parts']}
        self.assertIn('motor', reusable_ids)
        affected_ids = {p['id'] for p in result['affected_parts']}
        self.assertNotIn('motor', affected_ids)

    def test_fixed_part_conflict(self):
        """规则修改 fixed 零件应产生冲突。"""
        catalog = _simple_catalog()
        catalog['beam-left']['component_kind'] = 'fixed'
        rules = [
            {'id': 'r1', 'name': '横梁', 'targets': ['beam-left'],
             'depends_on': [], 'change_type': 'dimension'},
        ]
        changes = [
            {'rule_id': 'r1', 'name': '横梁', 'before': 100, 'after': 200, 'delta': 100},
        ]
        result = analyze_impact(catalog, rules, changes)
        self.assertTrue(len(result['conflicts']) > 0)
        self.assertEqual(result['status'], 'conflict')
        conflict_ids = {c['id'] for c in result['conflicts']}
        self.assertIn('beam-left', conflict_ids)

    def test_uncovered_parts_pending(self):
        """未被任何规则覆盖的零件应进入待确认列表。"""
        # 只给 beam-left 规则，roller 无规则
        rules = [
            {'id': 'r1', 'name': '横梁', 'targets': ['beam-left'],
             'depends_on': [], 'change_type': 'dimension'},
        ]
        changes = [
            {'rule_id': 'r1', 'name': '横梁', 'before': 100, 'after': 200, 'delta': 100},
        ]
        result = analyze_impact(_simple_catalog(), rules, changes)
        pending_text = '\n'.join(result['pending_confirmation'])
        # roller 未被规则覆盖
        self.assertIn('roller', pending_text)
        self.assertIn('未被设计规则覆盖', pending_text)

    def test_processing_order_depth(self):
        """加工顺序: 叶零件（深度 0）应排在父组件之前。"""
        result = analyze_impact(_simple_catalog(), _width_rules(), _width_changes())
        order = result['processing_order']
        # beam-left 是叶零件(depth 0), 先于任何依赖它的零件
        if 'beam-left' in order and 'roller' in order:
            self.assertLess(order.index('beam-left'), order.index('roller'))

    def test_empty_changes(self):
        """无变更时所有零件应为可复用，无受影响零件。"""
        result = analyze_impact(_simple_catalog(), _width_rules(), [])
        self.assertEqual(len(result['affected_parts']), 0)
        self.assertEqual(len(result['remake_parts']), 0)
        self.assertTrue(len(result['reusable_parts']) > 0)
        self.assertFalse(result['production_approved'])

    def test_zero_delta_not_affected(self):
        """delta 为零的变更不应标记零件为受影响。"""
        changes = [
            {'rule_id': 'beam_length', 'name': '横梁长度', 'before': 600, 'after': 600, 'delta': 0},
        ]
        result = analyze_impact(_simple_catalog(), _width_rules(), changes)
        affected_ids = {p['id'] for p in result['affected_parts']}
        self.assertNotIn('beam-left', affected_ids)


class TestFormatReport(unittest.TestCase):
    def test_format_report_chinese(self):
        """报告应包含中文标题和关键字段。"""
        result = analyze_impact(_simple_catalog(), _width_rules(), _width_changes())
        report = format_impact_report(result)
        self.assertIn('变更影响分析报告', report)
        self.assertIn('受影响零件', report)
        self.assertIn('可复用零件', report)
        self.assertIn('加工顺序', report)
        self.assertIn('QL-5050PX', report)
        self.assertIn('投产批准: False', report)


class TestOutputContract(unittest.TestCase):
    def test_production_approved_always_false(self):
        """production_approved 必须始终为 False。"""
        result = analyze_impact(_simple_catalog(), _width_rules(), _width_changes())
        self.assertFalse(result['production_approved'])

    def test_cad_executed_always_false(self):
        """cad_executed 必须始终为 False（离线模块）。"""
        result = analyze_impact(_simple_catalog(), _width_rules(), _width_changes())
        self.assertFalse(result['cad_executed'])

    def test_summary_counts_consistent(self):
        """summary 统计数字应与各列表长度一致。"""
        result = analyze_impact(_simple_catalog(), _width_rules(), _width_changes())
        s = result['summary']
        self.assertEqual(s['affected'], len(result['affected_parts']))
        self.assertEqual(s['reusable'], len(result['reusable_parts']))
        self.assertEqual(s['remake'], len(result['remake_parts']))
        self.assertEqual(s['pending'], len(result['pending_confirmation']))


if __name__ == '__main__':
    unittest.main()
