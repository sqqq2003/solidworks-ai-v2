"""Present planned assembly changes and the readbacks recorded by native workflows."""
from math import degrees
from pathlib import Path


def preview_assembly_change(payload):
    if not isinstance(payload, dict):
        raise ValueError('请选择有效的整机改型请求、计划或实机报告')
    stage = next((row['result'] for row in payload.get('stages', [])
                  if row.get('name') == 'drive' and row.get('status') == 'returned'), None)
    if stage:
        payload = stage

    issues = []
    native_report = False
    if payload.get('status') == 'native_changes_readback':
        dimensions = payload['changes']
        mates = payload.get('mate_readback', [])
        source = payload['document']['path']
        config = payload['document']['configuration']
        phase = '副本保存重开后的记录'
        native_report = True
    elif payload.get('status') == 'native_workflow_executed_pending_review':
        dimensions = payload['dimension_readback']
        mates = payload.get('mates', [])
        source = payload['document']
        config = payload.get('configuration')
        phase = '副本保存重开后的记录'
        native_report = True
    elif ('source_sha256' in payload and 'mapping' in payload) or (
            payload.get('status') == 'ready_for_native' and 'edits' in payload and 'source_assembly' in payload):
        from src.a01_next.production import prepare_request

        plan = prepare_request(payload) if 'mapping' in payload else payload
        source, config = plan['source_assembly'], plan['configuration']
        dimensions = [{**row, 'target': row['dimension'], 'after': row['value']} for row in plan['edits']]
        mates = [{**row, 'document': source, 'configuration': config} for row in plan['mates']]
        phase = '计划预览'
    else:
        if 'snapshot' in payload and 'machine_plan' not in payload:
            from ql5050px.integrated import run_integrated

            payload = run_integrated(payload)
        plan = payload.get('machine_plan', payload).get('drive_plan', payload)
        if 'component_modifications' not in plan or 'affected_mates' not in plan:
            raise ValueError('请选择 QL-5050PX 驱动计划、整机规划请求或 A01 映射请求')
        source, config = plan.get('source_assembly'), plan.get('assembly_configuration')
        dimensions = [{**edit, 'component': row['component'], 'document': row['document'],
                       'configuration': row['configuration']}
                      for row in plan['component_modifications'] for edit in row['edits']]
        mates = plan['affected_mates']
        issues.extend({'code': '待绑定', **row} for row in plan.get('pending_mapping', []))
        issues.extend({'code': '冲突', **row} for row in plan.get('conflicts', []))
        phase = '计划预览'

    components = {(row.get('document'), row.get('configuration')) for row in dimensions
                  if row.get('document')}
    lines = [f"{phase} · {Path(source).name if source else '装配待绑定'} · {config or '配置待核对'}"]
    for row in dimensions:
        target = row.get('target', row.get('dimension'))
        if isinstance(target, dict):
            target = f"{target.get('occurrence', '?')} / 轴 {target.get('axis', '?')}"
        location = row.get('document') or row.get('work_copy')
        doc = Path(location).name if location else row.get('component', '零件待绑定')
        name = target or row['parameter']
        if 'reopened_value_si' in row:
            old = row.get('before_value_si', '未记录')
            new = row['reopened_value_si']
            unit = row['unit_si']
            display_unit = row.get('unit')
            if old != '未记录' and unit == 'm' and display_unit == 'mm':
                old, new, unit = old * 1000, new * 1000, 'mm'
            elif old != '未记录' and unit == 'rad':
                old, new, unit = degrees(old), degrees(new), 'deg'
        else:
            old = row.get('before') if row.get('before') is not None else '未记录'
            new = row.get('after', '待确认')
            unit = row.get('unit', '')
            if native_report:
                new = f'未记录实测值（计划 {new}）'
                issues.append({'code': '此报告缺少保存重开后的实测值', 'parameter': row.get('parameter')})
        before_label = f'{old:.9g}' if isinstance(old, (float, int)) else old
        after_label = f'{new:.9g}' if isinstance(new, (float, int)) else new
        lines.append(f"{doc} [{row.get('configuration') or '配置待核对'}] {name}："
                     f"{before_label} → {after_label} {unit}")
    for row in mates:
        native = row.get('native_mate') or row
        refs = [ref if isinstance(ref, str) else
                f"{ref.get('occurrence', '?')} / {ref.get('entity', '?')}"
                for ref in native.get('references', [])]
        result = '保存重开已定位' if row.get('found_after_reopen') else '待核对读回状态'
        lines.append(f"配合 {row.get('id') or row.get('request_id') or '待绑定'}"
                     f" · {'、'.join(refs) or '基准待核对'} · {result}")
    return {'status': 'review_required', 'source_assembly': source, 'configuration': config,
            'scope': phase, 'dimensions': dimensions, 'mates': mates, 'issues': issues,
            'preview_lines': lines, 'production_approved': False,
            'counts': {'documents_and_configurations': len(components), 'dimensions': len(dimensions),
                       'mates': len(mates), 'issues': len(issues)}}
