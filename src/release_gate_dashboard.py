# -*- coding: utf-8 -*-
"""交付放行前「一页红绿灯总检面板」状态聚合（只读汇总各工序检查结果，绝不跳过人工放行）。"""

from __future__ import annotations

from typing import Any


def _gate(
    gate_id: str,
    title: str,
    status: str,
    summary: str,
    *,
    target_page: str,
    action_label: str,
) -> dict[str, Any]:
    return {
        'id': gate_id,
        'title': title,
        'status': status,
        'summary': summary,
        'target_page': target_page,
        'action_label': action_label,
    }


def evaluate_pre_release_gate(
    *,
    order_report: dict[str, Any] | None = None,
    interference_report: dict[str, Any] | None = None,
    hole_audit: dict[str, Any] | None = None,
    dfm_report: dict[str, Any] | None = None,
    visual_review: dict[str, Any] | None = None,
    delivery_manifest: dict[str, Any] | None = None,
    bom_dirty: bool = False,
    signoff_verification: dict[str, Any] | None = None,
    machine_pack: str | None = None,
    settings_file: str | None = None,
) -> dict[str, Any]:
    """汇总 6 项放行门禁状态，返回红/黄/绿/未检总览与一键跳转指引。"""
    gates: list[dict[str, Any]] = []

    # 1. 订单预检与断链状态
    if isinstance(order_report, dict) and order_report.get('files') is not None:
        files = order_report.get('files') or ()
        rev_cnt = int(order_report.get('review_count') or 0)
        asm_missing = sum(
            int((r.get('reference_audit') or {}).get('missing_count') or 0)
            for r in files
            if r.get('format') == 'assembly'
        )
        if asm_missing > 0:
            gates.append(_gate(
                'order_preflight', '1. 订单预检与装配引用', 'red',
                f'发现 {asm_missing} 处总装缺失引用 / {rev_cnt} 项待核对，请先创建隔离重链副本',
                target_page='order', action_label='去订单页重链 →',
            ))
        elif rev_cnt > 0:
            gates.append(_gate(
                'order_preflight', '1. 订单预检与装配引用', 'yellow',
                f'已扫描 {len(files)} 个文件，仍有 {rev_cnt} 项标记待人工确认',
                target_page='order', action_label='去订单页核对 →',
            ))
        else:
            gates.append(_gate(
                'order_preflight', '1. 订单预检与装配引用', 'green',
                f'已扫描 {len(files)} 个文件，无缺失装配引用（仍待人工复核）',
                target_page='order', action_label='查看预检结果',
            ))
    else:
        gates.append(_gate(
            'order_preflight', '1. 订单预检与装配引用', 'unchecked',
            '尚未运行订单文件夹预检扫描',
            target_page='order', action_label='去扫描订单 →',
        ))

    # 2. 总装 3D 干涉与对接孔同轴度
    if isinstance(interference_report, dict) or isinstance(hole_audit, dict):
        int_err = int((interference_report or {}).get('error_count') or 0)
        int_cnt = int((interference_report or {}).get('interference_count') or 0)
        hole_iss = int((hole_audit or {}).get('issue_count') or 0)
        if int_err > 0 or int_cnt > 0:
            gates.append(_gate(
                'interference_and_holes', '2. 3D 干涉与对接孔对齐', 'red',
                f'3D 干涉 {int_cnt} 处 / 阻断 {int_err} 项，对接孔异常 {hole_iss} 处',
                target_page='resize', action_label='去改型页排查 →',
            ))
        elif hole_iss > 0:
            gates.append(_gate(
                'interference_and_holes', '2. 3D 干涉与对接孔对齐', 'yellow',
                f'对接孔审核检出 {hole_iss} 处偏心/规格警示',
                target_page='resize', action_label='查看对接孔异常 →',
            ))
        else:
            gates.append(_gate(
                'interference_and_holes', '2. 3D 干涉与对接孔对齐', 'green',
                '3D 干涉 / 对接孔审核未见阻断异常',
                target_page='resize', action_label='查看核验台',
            ))
    else:
        gates.append(_gate(
            'interference_and_holes', '2. 3D 干涉与对接孔对齐', 'unchecked',
            '尚未执行总装 3D 干涉预检或对接孔核对',
            target_page='resize', action_label='去改型页预检 →',
        ))

    # 3. 钣金折弯 / 孔边距 DFM
    dfm_src = dfm_report or (((delivery_manifest or {}).get('stages') or {}).get('visual_review') or {}).get('dfm_preflight')
    if isinstance(dfm_src, dict):
        err_cnt = int(dfm_src.get('error_count') or dfm_src.get('violation_count') or 0)
        warn_cnt = int(dfm_src.get('warning_count') or 0)
        if err_cnt > 0:
            gates.append(_gate(
                'sheet_dfm', '3. 钣金折弯 / 孔距 DFM', 'red',
                f'检出 {err_cnt} 项工艺违例（短折弯边/孔距干涉）和 {warn_cnt} 项警示',
                target_page='delivery', action_label='查看 DFM 明细',
            ))
        elif warn_cnt > 0:
            gates.append(_gate(
                'sheet_dfm', '3. 钣金折弯 / 孔距 DFM', 'yellow',
                f'DFM 通过无错误，存在 {warn_cnt} 项工艺警示待确认',
                target_page='delivery', action_label='查看 DFM 警示',
            ))
        else:
            gates.append(_gate(
                'sheet_dfm', '3. 钣金折弯 / 孔距 DFM', 'green',
                '钣金孔径/边距/最小折边 DFM 检查未见异常',
                target_page='delivery', action_label='已核查 DFM',
            ))
    else:
        gates.append(_gate(
            'sheet_dfm', '3. 钣金折弯 / 孔距 DFM', 'unchecked',
            '尚未运行钣金激光包 DFM 工艺预检',
            target_page='delivery', action_label='去执行 DFM 预检 →',
        ))

    # 4. 五张套图 / 视觉确定性自检
    vis_ok = None
    if isinstance(visual_review, dict) and 'passed_deterministic' in visual_review:
        vis_ok = bool(visual_review['passed_deterministic'])
    elif isinstance(delivery_manifest, dict):
        if 'passed_deterministic' in delivery_manifest:
            vis_ok = bool(delivery_manifest['passed_deterministic'])
        elif isinstance(delivery_manifest.get('validation'), dict):
            vis_ok = bool(delivery_manifest['validation'].get('passed'))
    if vis_ok is True:
        gates.append(_gate(
            'visual_review', '4. 五图几何与视觉确定性自检', 'green',
            '尺寸标注、图框留白与视觉裁剪确定性检查通过（仍需人工目视核对）',
            target_page='delivery', action_label='打开五图核验',
        ))
    elif vis_ok is False:
        gates.append(_gate(
            'visual_review', '4. 五图几何与视觉确定性自检', 'red',
            '套图自检发现标注压线/图幅越界/校验未通过项',
            target_page='delivery', action_label='去核对修图 →',
        ))
    else:
        gates.append(_gate(
            'visual_review', '4. 五图几何与视觉确定性自检', 'unchecked',
            '尚未完成五张套图或自动视觉复核',
            target_page='delivery', action_label='去出图页复核 →',
        ))

    # 5. BOM 同步状态
    if bom_dirty:
        gates.append(_gate(
            'bom_sync', '5. BOM 选型修改同步状态', 'yellow',
            '当前 BOM 存在选型新增或现场编辑尚未重出写入五图 DXF',
            target_page='delivery', action_label='去重出五图写入 BOM →',
        ))
    elif isinstance(delivery_manifest, dict):
        gates.append(_gate(
            'bom_sync', '5. BOM 选型修改同步状态', 'green',
            '当前 BOM 与交付清单已保持同步',
            target_page='delivery', action_label='查看 BOM 表',
        ))
    else:
        gates.append(_gate(
            'bom_sync', '5. BOM 选型修改同步状态', 'unchecked',
            '尚未加载带 BOM 的交付清单',
            target_page='delivery', action_label='去加载交付目录 →',
        ))

    # 6. 人工工程签认与 SHA256 封存
    if isinstance(signoff_verification, dict):
        if signoff_verification.get('intact'):
            gates.append(_gate(
                'engineering_signoff', '6. 人工签认与文件防篡改封存', 'green',
                f"已由 {signoff_verification.get('reviewer_name', '')} 签认封存 {signoff_verification.get('verified_file_count', 0)} 份文件，哈希完好",
                target_page='delivery', action_label='已签认封存',
            ))
        else:
            gates.append(_gate(
                'engineering_signoff', '6. 人工签认与文件防篡改封存', 'red',
                '⚠ 检测到签认封存后的文件发生修改、缺失或新增未封存文件！',
                target_page='delivery', action_label='重新核对并签认 →',
            ))
    else:
        gates.append(_gate(
            'engineering_signoff', '6. 人工签认与文件防篡改封存', 'unchecked',
            '尚未执行最终工程师复核签认与 SHA256 封存',
            target_page='delivery', action_label='去签认封存 →',
        ))

    counts = {
        'green': sum(1 for g in gates if g['status'] == 'green'),
        'yellow': sum(1 for g in gates if g['status'] == 'yellow'),
        'red': sum(1 for g in gates if g['status'] == 'red'),
        'unchecked': sum(1 for g in gates if g['status'] == 'unchecked'),
    }
    if counts['red'] > 0:
        overall = 'blocked'
        headline = f"阻断：存在 {counts['red']} 项红灯未通过项，暂不宜放行外协。"
    elif counts['yellow'] > 0 or counts['unchecked'] > 0:
        overall = 'attention'
        headline = f"待核对：绿灯 {counts['green']} 项 · 黄灯 {counts['yellow']} 项 · 未检 {counts['unchecked']} 项。"
    else:
        overall = 'ready_for_human_signoff'
        headline = '全部 6 项门禁绿灯通过（需确认人工最终责任签字）。'

    from shop_lesson_kb import get_lessons_for_machine

    pack_hint = (
        machine_pack
        or ((delivery_manifest or {}).get('machine_pack_id') if isinstance(delivery_manifest, dict) else None)
        or ((delivery_manifest or {}).get('machine_name') if isinstance(delivery_manifest, dict) else None)
    )
    machine_lessons = get_lessons_for_machine(pack_hint, settings_file=settings_file)

    return {
        'schema_version': 1,
        'overall_status': overall,
        'headline': headline,
        'counts': counts,
        'gates': gates,
        'machine_lessons': machine_lessons,
        'production_approved': False,
    }
