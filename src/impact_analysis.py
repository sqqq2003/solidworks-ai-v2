"""零件级变更影响分析引擎 — 机器尺寸变化时，分析装配树中哪些零件受影响。

纯离线模块，不依赖 COM / SolidWorks。接收 assembly_builder 的 catalog
和设计规则的评估结果，输出受影响零件清单与加工优先级。
"""
from collections import defaultdict, deque
from copy import deepcopy


# ---------------------------------------------------------------------------
# 1. 依赖图构建
# ---------------------------------------------------------------------------

def build_dependency_graph(catalog, rules_results):
    """从装配 catalog 和已评估规则构建有向依赖图。

    Args:
        catalog: assembly_builder.machine_tree()['catalog']
        rules_results: 规则评估输出列表，每条含
            {'id', 'targets': [part_id, ...], 'depends_on': [part_id, ...], ...}

    Returns:
        dict[part_id -> node_info]  每个节点含:
            module, type, component_kind, rules_affecting,
            depends_on_parts, depended_by, children, parent
    """
    if not isinstance(catalog, dict):
        raise ValueError('catalog must be a dict')

    graph = {}

    # --- 从 catalog 提取所有节点 ---
    parent_map = {}  # child_id -> parent_id
    for node_id, node in catalog.items():
        graph[node_id] = {
            'module': node.get('module', ''),
            'type': node.get('type', 'part'),
            'component_kind': node.get('component_kind', 'editable'),
            'rules_affecting': [],
            'depends_on_parts': [],
            'depended_by': [],
            'children': [c['ref'] for c in node.get('children', [])],
            'parent': None,
        }
        for child in node.get('children', []):
            ref = child.get('ref') or child.get('id')
            parent_map[ref] = node_id

    for child_id, par_id in parent_map.items():
        if child_id in graph:
            graph[child_id]['parent'] = par_id

    # --- 从规则结果建立依赖关系 ---
    for rule in (rules_results or []):
        rule_id = rule.get('id', '')
        targets = rule.get('targets', [])
        deps = rule.get('depends_on', [])

        for tid in targets:
            if tid in graph:
                graph[tid]['rules_affecting'].append(rule_id)
                for dep in deps:
                    if dep != tid and dep not in graph[tid]['depends_on_parts']:
                        graph[tid]['depends_on_parts'].append(dep)

        # 反向: 被依赖方记录谁依赖自己
        for dep in deps:
            if dep in graph:
                for tid in targets:
                    if tid != dep and tid not in graph[dep]['depended_by']:
                        graph[dep]['depended_by'].append(tid)

    return graph


# ---------------------------------------------------------------------------
# 2. 影响分析
# ---------------------------------------------------------------------------

def _resolve_depth(graph):
    """拓扑排序计算各节点深度（叶 → 根）。"""
    depth = {}
    visited = set()
    path = set()

    def visit(nid):
        if nid in path:
            raise ValueError('装配树存在循环依赖: ' + nid)
        if nid in visited:
            return depth.get(nid, 0)
        path.add(nid)
        d = 0
        node = graph.get(nid)
        if node:
            for child in node.get('children', []):
                d = max(d, visit(child) + 1)
        path.discard(nid)
        visited.add(nid)
        depth[nid] = d
        return d

    for nid in graph:
        visit(nid)
    return depth


def _determine_action(component_kind, change_type):
    """根据零件类型和变化类型决定动作。"""
    if component_kind == 'purchased':
        return 'reuse'
    if component_kind == 'fixed':
        return 'conflict'
    # editable
    if change_type in ('dimension', 'position'):
        return 'remake'
    if change_type == 'count':
        return 'modify'
    return 'modify'


def _format_change_summary(change):
    """生成中文变更摘要。"""
    name = change.get('name', change.get('rule_id', ''))
    before = change.get('before', '?')
    after = change.get('after', '?')
    delta = change.get('delta', 0)
    sign = '+' if delta >= 0 else ''
    return f'{name} {before}→{after} ({sign}{delta}mm)'


def analyze_impact(catalog, rules_results, changes):
    """分析尺寸变更对装配体的影响。

    Args:
        catalog: assembly catalog dict
        rules_results: 规则评估结果列表，每条含
            {'id', 'name', 'targets': [part_id], 'change_type', 'depends_on', ...}
        changes: 变更列表
            [{'rule_id', 'name', 'before', 'after', 'delta'}, ...]

    Returns:
        完整影响分析报告 dict (见模块文档)
    """
    if not isinstance(catalog, dict):
        raise ValueError('catalog must be a dict')

    graph = build_dependency_graph(catalog, rules_results)
    depth = _resolve_depth(graph)

    # 索引: rule_id → rule
    rule_index = {r['id']: r for r in (rules_results or [])}

    # 识别哪些 rule_id 有非零 delta
    changed_rule_ids = set()
    change_index = {}  # rule_id → change
    for ch in (changes or []):
        rid = ch.get('rule_id', '')
        delta = ch.get('delta', 0)
        if delta != 0:
            changed_rule_ids.add(rid)
        change_index[rid] = ch

    # 通过 BFS 在依赖图上传播影响
    directly_affected = set()
    for nid, node in graph.items():
        for rid in node['rules_affecting']:
            if rid in changed_rule_ids:
                directly_affected.add(nid)

    # 传播: 被依赖方变化 → 依赖方也变化
    affected = set(directly_affected)
    queue = deque(directly_affected)
    while queue:
        nid = queue.popleft()
        node = graph.get(nid)
        if not node:
            continue
        for dep_by in node['depended_by']:
            if dep_by not in affected:
                affected.add(dep_by)
                queue.append(dep_by)

    # 被任何规则覆盖的零件
    covered_by_rules = set()
    for nid, node in graph.items():
        if node['rules_affecting']:
            covered_by_rules.add(nid)

    affected_parts = []
    reusable_parts = []
    remake_parts = []
    pending_confirmation = []
    conflicts = []

    all_part_ids = [nid for nid in graph if nid != 'machine']

    for nid in sorted(all_part_ids):
        node = graph[nid]
        kind = node['component_kind']

        if nid in affected:
            # 找到触发此零件的规则和变更
            trigger_rules = [rid for rid in node['rules_affecting']
                             if rid in changed_rule_ids]
            if not trigger_rules:
                # 通过传播影响到的
                trigger_rules = node['rules_affecting'][:1] if node['rules_affecting'] else ['propagated']

            for rid in trigger_rules:
                rule = rule_index.get(rid, {})
                ch = change_index.get(rid, {})
                change_type = rule.get('change_type', 'dimension')

                action = _determine_action(kind, change_type)

                if action == 'conflict':
                    conflicts.append({
                        'id': nid,
                        'module': node['module'],
                        'rule_id': rid,
                        'reason': f'固定零件 {nid} 被规则 {rid} 修改，产生冲突',
                    })
                    continue

                if action == 'reuse':
                    # purchased 即使受影响规则也保持可复用
                    reusable_parts.append({
                        'id': nid,
                        'module': node['module'],
                        'reason': f'外购件不受 {ch.get("name", rid)} 变化影响',
                    })
                    continue

                summary = _format_change_summary(ch) if ch else f'受 {rid} 规则影响'

                entry = {
                    'id': nid,
                    'module': node['module'],
                    'change_type': change_type,
                    'change_summary': summary,
                    'rule_id': rid,
                    'rule_name': rule.get('name', ch.get('name', '')),
                    'action': action,
                    'priority': depth.get(nid, 0),
                }
                affected_parts.append(entry)

                if action == 'remake':
                    remake_parts.append({
                        'id': nid,
                        'module': node['module'],
                        'reason': f'{ch.get("name", rid)} 变化，需重新下料',
                    })

        elif kind == 'purchased':
            reusable_parts.append({
                'id': nid,
                'module': node['module'],
                'reason': '外购件，不受尺寸变化影响',
            })

        elif nid not in covered_by_rules and node['type'] == 'part':
            pending_confirmation.append(f'{nid}: 未被设计规则覆盖，需人工确认')
            reusable_parts.append({
                'id': nid,
                'module': node['module'],
                'reason': '未被变更规则涉及',
            })

        else:
            reusable_parts.append({
                'id': nid,
                'module': node['module'],
                'reason': '不受本次变更影响',
            })

    # 冲突信息也进 pending
    for c in conflicts:
        pending_confirmation.append(c['reason'])

    # 加工优先级: 深度小的先加工（叶零件 → 组件）
    processing_order = sorted(
        [p['id'] for p in affected_parts],
        key=lambda nid: depth.get(nid, 0),
    )

    total = len(all_part_ids)
    return {
        'schema_version': 1,
        'machine': 'QL-5050PX',
        'affected_parts': affected_parts,
        'reusable_parts': reusable_parts,
        'remake_parts': remake_parts,
        'pending_confirmation': pending_confirmation,
        'conflicts': conflicts,
        'processing_order': processing_order,
        'summary': {
            'total_parts': total,
            'affected': len(affected_parts),
            'reusable': len(reusable_parts),
            'remake': len(remake_parts),
            'pending': len(pending_confirmation),
        },
        'status': 'conflict' if conflicts else 'review_required',
        'cad_executed': False,
        'production_approved': False,
    }


# ---------------------------------------------------------------------------
# 3. 中文报告格式化
# ---------------------------------------------------------------------------

def format_impact_report(analysis):
    """将影响分析结果格式化为可读的中文文本报告。"""
    lines = []
    s = analysis.get('summary', {})
    lines.append('═' * 50)
    lines.append(f'  变更影响分析报告 — {analysis.get("machine", "")}')
    lines.append('═' * 50)
    lines.append('')
    lines.append(f'零件总数: {s.get("total_parts", 0)}')
    lines.append(f'受影响:   {s.get("affected", 0)}')
    lines.append(f'可复用:   {s.get("reusable", 0)}')
    lines.append(f'需重制:   {s.get("remake", 0)}')
    lines.append(f'待确认:   {s.get("pending", 0)}')
    lines.append('')

    if analysis.get('affected_parts'):
        lines.append('── 受影响零件 ──')
        for p in analysis['affected_parts']:
            lines.append(f'  [{p["action"]}] {p["id"]} ({p["module"]}) — {p["change_summary"]}')
        lines.append('')

    if analysis.get('remake_parts'):
        lines.append('── 需重新下料 ──')
        for p in analysis['remake_parts']:
            lines.append(f'  {p["id"]} — {p["reason"]}')
        lines.append('')

    if analysis.get('reusable_parts'):
        lines.append('── 可复用零件 ──')
        for p in analysis['reusable_parts']:
            lines.append(f'  {p["id"]} — {p["reason"]}')
        lines.append('')

    if analysis.get('conflicts'):
        lines.append('── ⚠ 冲突 ──')
        for c in analysis['conflicts']:
            lines.append(f'  {c["id"]} — {c["reason"]}')
        lines.append('')

    if analysis.get('pending_confirmation'):
        lines.append('── 待确认事项 ──')
        for item in analysis['pending_confirmation']:
            lines.append(f'  • {item}')
        lines.append('')

    if analysis.get('processing_order'):
        lines.append('── 加工顺序 ──')
        lines.append('  → '.join(analysis['processing_order']))
        lines.append('')

    lines.append(f'状态: {analysis.get("status", "")}')
    lines.append(f'CAD 已执行: {analysis.get("cad_executed", False)}')
    lines.append(f'投产批准: {analysis.get("production_approved", False)}')
    lines.append('═' * 50)
    return '\n'.join(lines)
