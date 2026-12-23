# -*- coding: utf-8 -*-
"""外协机加工件 3D 数模（.STEP）按「图号_名称_材质_数量」只读批量导出（严禁改动源模型）。"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
from typing import Any

from cad_checkpoint import digest_file

_HARD_STANDARD_PATTERNS: tuple[str, ...] = (
    'gb/t', 'gb578', 'gb70', 'gb818', 'gb819', 'gb97', 'gb93', 'gb6170', 'din', 'iso',
    '螺栓', '螺钉', '螺丝', '螺母', '垫圈', '平垫', '弹垫', '挡圈', '卡簧', '圆柱销',
    '压铆螺', '拉铆螺', '铆钉', '膨胀栓',
    '带座轴承', '外球面轴承', '深沟球轴承', '滚子轴承', '角接触轴承', '直线轴承',
    'ucp', 'ucf', 'ucfl', 'ucpa', 'ucfc',
)

_PURCHASED_NAME_PATTERNS: tuple[str, ...] = (
    '轴承', '滑块', '轴支座', '链轮',
    '气缸', '无杆缸', '电磁阀', '汇流板', '快插接头', '调速阀', '消声器', '二联件', '磁性开关', '浮动接头',
    '电机', '减速机', '伺服', '步进', '变频器', '光电', '接近开关', '传感器', '编码器',
    '脚杯', '地脚', '脚轮', '万向轮', '拖链', '工业铰链', '合页', '门锁', '把手', '拉手',
    '链条', '连接链节', '环形皮带', '同步带',
)

_PURCHASED_MODEL_RE = re.compile(
    r'(?<![a-z0-9])(?:gh22|my1b|06b|08b)'
    r'|(?<![a-z0-9])(?:shf|scs)(?=$|[^a-z])'
    r'|(?<![a-z])sensor',
    re.IGNORECASE,
)

_MACHINED_MOUNT_MARKERS: tuple[str, ...] = (
    '垫块', '垫板', '安装板', '安装座', '安装块', '固定座', '固定块', '固定板',
    '连接板', '连接块', '连接座', '过渡法兰', '过渡板', '法兰盘', '支撑座', '支架', '支座',
    '端盖', '压盖', '压块', '压板', '隔套', '轴套', '挡块', '定位块',
    '张紧块', '张紧座', '调节块', '调节板', '护罩', '封板', '挂耳', '拨叉',
)

_INVALID_FILE_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _clean_token(text: str, *, fallback: str = '') -> str:
    cleaned = _INVALID_FILE_CHARS.sub('-', str(text or '').strip())
    cleaned = re.sub(r'\s+', '', cleaned).strip('._-')
    return cleaned or fallback


def is_purchased_or_fastener_part(
    name: str,
    properties: dict[str, Any] | None = None,
    *,
    is_sheet_metal: bool = False,
    skip_sheet_metal: bool = False,
) -> tuple[bool, str]:
    """判定零件是否属于应跳过导出的标准紧固件/外购成品件（保留『电机安装座/轴承座垫块/气缸固定块』等自制机加件）。"""
    props = properties or {}
    explicit_self_made = False
    for k in ('备注', '类型', '分类', '零件类别', '采购属性', 'PartType', 'Remark'):
        v = str(props.get(k) or '').strip()
        if any(tag in v for tag in ('外购', '标准件', '客供')):
            return True, f'属性[{k}={v}]标记为外购/标准件'
        if any(tag in v for tag in ('加工', '机加', '自制', '车件', '铣件')):
            explicit_self_made = True

    if not explicit_self_made:
        low_name = str(name or '').strip().casefold()
        for pat in _HARD_STANDARD_PATTERNS:
            if pat in low_name:
                return True, f'名称命中标准件规格词条({pat})'
        # 避免标准“轴支座”被 _MACHINED_MOUNT_MARKERS 中的通用“支座”误杀为自制机加件
        mount_check_name = low_name.replace('轴支座', '')
        if not any(m in mount_check_name for m in _MACHINED_MOUNT_MARKERS):
            for pat in _PURCHASED_NAME_PATTERNS:
                if pat in low_name:
                    return True, f'名称命中外购成品词条({pat})'
            m_code = _PURCHASED_MODEL_RE.search(low_name)
            if m_code:
                return True, f'名称命中外购标准件型号({m_code.group(0).upper()})'

    if skip_sheet_metal and is_sheet_metal:
        return True, '已勾选跳过钣金展开件（走激光DXF通道）'
    return False, ''


def build_machined_step_filename(
    *,
    dwg_no: str = '',
    name: str,
    material: str = '',
    total_qty: int = 1,
) -> str:
    """生成车间/CNC外协规范文件名：{图号_}{零件名}_{材质}_x{数量}.step。"""
    parts: list[str] = []
    d_tok = _clean_token(dwg_no)
    n_tok = _clean_token(name, fallback='未命名机加件')
    m_tok = _clean_token(material, fallback='待定材质')
    if d_tok and d_tok.casefold() not in n_tok.casefold():
        parts.append(d_tok)
    parts.append(n_tok)
    parts.append(m_tok)
    parts.append(f'x{max(1, int(total_qty))}')
    return '_'.join(parts) + '.step'


def _pick_prop(props: dict[str, Any], keys: tuple[str, ...]) -> str:
    for k in keys:
        val = str(props.get(k) or '').strip()
        if val and not val.startswith('SW-'):
            return val
    return ''


def _write_offline_step_stub(step_path: Path, *, name: str, material: str, qty: int) -> None:
    now_iso = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
    content = (
        'ISO-10303-21;\n'
        'HEADER;\n'
        f"FILE_DESCRIPTION(('SolidWorks AI Offline Machined Part STEP Fixture: {name}'),'2;1');\n"
        f"FILE_NAME('{step_path.name}','{now_iso}',('solidworks-ai-v2'),('offline_fixture'),'AP214','','');\n"
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\n"
        'ENDSEC;\n'
        'DATA;\n'
        f"#10=PRODUCT('{name}','{material}','qty={qty}',(#20));\n"
        '#20=PRODUCT_CONTEXT(\'\',#30,\'mechanical\');\n'
        '#30=APPLICATION_CONTEXT(\'automotive design\');\n'
        'ENDSEC;\n'
        'END-ISO-10303-21;\n'
    )
    step_path.write_text(content, encoding='utf-8')


def _prepare_fresh_out_dir(out_dir: str | Path, source_paths: list[Path]) -> Path:
    dst = Path(out_dir).expanduser().resolve()
    for sp in source_paths:
        src_dir = sp if sp.is_dir() else sp.parent
        if dst == src_dir:
            raise ValueError('STEP 导出目录严禁与源模型所在目录相同，必须输出至独立新目录')
    if dst.exists():
        existing = [p for p in dst.iterdir() if p.name != 'batch_step_manifest.json']
        if existing:
            raise ValueError(f'目标输出目录非空，为防覆盖旧版数模请指定全新空目录：{dst}')
    else:
        dst.mkdir(parents=True, exist_ok=True)
    return dst


def export_machined_steps(
    sources: list[str | Path] | str | Path | None,
    out_dir: str | Path,
    *,
    sw_exe: str | Path | None = None,
    sets_qty: int = 1,
    skip_purchased: bool = True,
    skip_sheet_metal: bool = False,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """只读遍历总装或零件列表，自动过滤标准紧固件/外购件并导出机加件 .STEP 数模与核验清单。"""
    sets_i = max(1, int(sets_qty))

    if offline_fixture is not None:
        fx = (
            offline_fixture
            if isinstance(offline_fixture, dict)
            else json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        )
        raw_parts = list(fx.get('parts') or ())
        tracked_files: list[Path] = []
        sha_before: dict[str, str] = {}
        for row in raw_parts:
            if isinstance(row, dict) and row.get('path'):
                p_cand = Path(str(row['path'])).expanduser()
                if p_cand.is_file():
                    rp = p_cand.resolve()
                    tracked_files.append(rp)
                    sha_before[str(rp)] = digest_file(rp)

        dst = _prepare_fresh_out_dir(out_dir, tracked_files)
        exported_items: list[dict[str, Any]] = []
        skipped_items: list[dict[str, Any]] = []
        used_names: set[str] = set()

        for idx, row in enumerate(raw_parts, start=1):
            if not isinstance(row, dict):
                continue
            name = str(row.get('name') or Path(str(row.get('path') or f'part_{idx}')).stem).strip()
            props = dict(row.get('properties') or {})
            is_sm = bool(row.get('is_sheet_metal', False))
            unit_qty = max(1, int(row.get('unit_qty', row.get('qty', 1))))
            total_qty = unit_qty * sets_i

            if skip_purchased or skip_sheet_metal:
                skip_flag, reason = is_purchased_or_fastener_part(
                    name,
                    props if skip_purchased else {},
                    is_sheet_metal=is_sm,
                    skip_sheet_metal=skip_sheet_metal,
                )
                if not skip_purchased and not (skip_sheet_metal and is_sm):
                    skip_flag = False
                if skip_flag:
                    skipped_items.append({'name': name, 'unit_qty': unit_qty, 'reason': reason})
                    continue

            dwg_no = str(row.get('dwg_no') or _pick_prop(props, ('图号', '代号', '零件图号', 'DrawingNo', 'PartNo')))
            material = str(row.get('material') or _pick_prop(props, ('材质', '材料', 'Material')))
            fname = build_machined_step_filename(dwg_no=dwg_no, name=name, material=material, total_qty=total_qty)
            if fname.casefold() in used_names:
                stem = fname[:-5]
                fname = f'{stem}_{idx}.step'
            used_names.add(fname.casefold())

            step_path = dst / fname
            _write_offline_step_stub(step_path, name=name, material=material or '待定材质', qty=total_qty)
            exported_items.append({
                'name': name,
                'dwg_no': dwg_no,
                'material': material or '待定材质',
                'unit_qty': unit_qty,
                'total_qty': total_qty,
                'is_sheet_metal': is_sm,
                'step_filename': fname,
                'step_path': str(step_path),
                'step_sha256': digest_file(step_path),
                'size_bytes': step_path.stat().st_size,
                'status': 'exported',
            })

        for rp_str, old_sha in sha_before.items():
            if digest_file(Path(rp_str)) != old_sha:
                raise RuntimeError(f'源模型哈希异常改变：{rp_str}')

        manifest = {
            'schema_version': 1,
            'kind': 'batch_machined_step_export',
            'mode': 'offline_fixture',
            'out_dir': str(dst),
            'sets_qty': sets_i,
            'exported_count': len(exported_items),
            'skipped_count': len(skipped_items),
            'failed_count': 0,
            'exported_items': exported_items,
            'skipped_items': skipped_items,
            'failed_items': [],
            'source_unchanged': True,
            'production_approved': False,
        }
        (dst / 'batch_step_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        return manifest

    if not sources or not sw_exe:
        raise ValueError('实机批量导出机加件 STEP 需要提供模型路径 sources 与 SolidWorks 路径 sw_exe')

    from batch_custom_properties import _read_props_from_mgr, _resolve_model_sources
    import solidworks_generator as sw
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    resolved_sources = _resolve_model_sources(sources)
    sha_before_live = {str(p): digest_file(p) for p in resolved_sources}
    dst = _prepare_fresh_out_dir(out_dir, resolved_sources)
    sw_exe_path = Path(sw_exe).expanduser().resolve(strict=True)

    def _sta_export() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        exported: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        used_names: set[str] = set()

        with select_sw_session(sw_exe_path, reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)

            part_qty_map: dict[str, tuple[Path, int]] = {}
            for sp in resolved_sources:
                if sp.suffix.casefold() == '.sldprt':
                    key = str(sp).casefold()
                    part_qty_map[key] = (sp, part_qty_map.get(key, (sp, 0))[1] + 1)
                elif sp.suffix.casefold() == '.sldasm':
                    opened = app.OpenDoc6(str(sp), 2, 3, '', 0, 0)
                    raw_asm = opened[0] if isinstance(opened, tuple) else opened
                    if raw_asm is None:
                        failed.append({'name': sp.stem, 'path': str(sp), 'error': '无法只读打开总装'})
                        continue
                    asm_model = sw._as_interface(module, raw_asm, 'IModelDoc2')
                    asm_title = str(sw._com_read(asm_model, 'GetTitle'))
                    lease.note_owned_document(asm_title, handle_id=id(raw_asm))
                    try:
                        asm_doc = sw._as_interface(module, raw_asm, 'IAssemblyDoc')
                        for raw_c in list(asm_doc.GetComponents(False) or ()):
                            comp = sw._as_interface(module, raw_c, 'IComponent2')
                            try:
                                if bool(comp.IsSuppressed()):
                                    continue
                            except Exception:
                                continue
                            cp = str(sw._com_read(comp, 'GetPathName') or '').strip()
                            if cp and cp.casefold().endswith('.sldprt') and Path(cp).is_file():
                                rp = Path(cp).resolve()
                                if str(rp) not in sha_before_live:
                                    sha_before_live[str(rp)] = digest_file(rp)
                                key = str(rp).casefold()
                                part_qty_map[key] = (rp, part_qty_map.get(key, (rp, 0))[1] + 1)
                    finally:
                        close_owned_document(lease, app, asm_title)

            for idx, (_k, (part_path, unit_qty)) in enumerate(sorted(part_qty_map.items(), key=lambda x: x[1][0].name.casefold()), start=1):
                opened_p = app.OpenDoc6(str(part_path), 1, 3, '', 0, 0)
                raw_part = opened_p[0] if isinstance(opened_p, tuple) else opened_p
                if raw_part is None:
                    failed.append({'name': part_path.stem, 'path': str(part_path), 'error': '无法只读打开零件'})
                    continue
                p_model = sw._as_interface(module, raw_part, 'IModelDoc2')
                p_title = str(sw._com_read(p_model, 'GetTitle'))
                lease.note_owned_document(p_title, handle_id=id(raw_part))
                try:
                    props = _read_props_from_mgr(p_model.Extension.CustomPropertyManager(''))
                    is_sm = False
                    try:
                        part_doc = sw._as_interface(module, raw_part, 'IPartDoc')
                        bodies = list(part_doc.GetBodies2(0, True) or ())
                        is_sm = any(bool(sw._as_interface(module, b, 'IBody2').IsSheetMetal()) for b in bodies)
                    except Exception:
                        is_sm = False

                    if skip_purchased or skip_sheet_metal:
                        skip_flag, reason = is_purchased_or_fastener_part(
                            part_path.stem,
                            props if skip_purchased else {},
                            is_sheet_metal=is_sm,
                            skip_sheet_metal=skip_sheet_metal,
                        )
                        if not skip_purchased and not (skip_sheet_metal and is_sm):
                            skip_flag = False
                        if skip_flag:
                            skipped.append({'name': part_path.stem, 'path': str(part_path), 'unit_qty': unit_qty, 'reason': reason})
                            continue

                    dwg_no = _pick_prop(props, ('图号', '代号', '零件图号', 'DrawingNo', 'PartNo'))
                    material = _pick_prop(props, ('材质', '材料', 'Material'))
                    total_qty = unit_qty * sets_i
                    fname = build_machined_step_filename(dwg_no=dwg_no, name=part_path.stem, material=material, total_qty=total_qty)
                    if fname.casefold() in used_names:
                        fname = f'{fname[:-5]}_{idx}.step'
                    used_names.add(fname.casefold())
                    step_path = dst / fname

                    save_ok = False
                    try:
                        res_save = p_model.Extension.SaveAs(str(step_path), 0, 1, None, 0, 0)
                        save_ok = bool(res_save[0] if isinstance(res_save, tuple) else res_save)
                    except Exception:
                        res_s3 = p_model.SaveAs3(str(step_path), 0, 2)
                        save_ok = res_s3 in (0, True, None)

                    if not save_ok or not step_path.is_file() or step_path.stat().st_size < 64:
                        failed.append({'name': part_path.stem, 'path': str(part_path), 'error': 'STEP 导出返回失败或空文件'})
                        continue

                    exported.append({
                        'name': part_path.stem,
                        'path': str(part_path),
                        'dwg_no': dwg_no,
                        'material': material or '待定材质',
                        'unit_qty': unit_qty,
                        'total_qty': total_qty,
                        'is_sheet_metal': is_sm,
                        'step_filename': fname,
                        'step_path': str(step_path),
                        'step_sha256': digest_file(step_path),
                        'size_bytes': step_path.stat().st_size,
                        'status': 'exported',
                    })
                finally:
                    close_owned_document(lease, app, p_title)
        return exported, skipped, failed

    exported_items, skipped_items, failed_items = run_on_task_sta(_sta_export, timeout=600, task_name='batch-machined-step-export')

    for p_str, old_sha in sha_before_live.items():
        if digest_file(Path(p_str)) != old_sha:
            raise RuntimeError(f'只读 STEP 导出后发现源模型被意外修改：{p_str}')

    manifest = {
        'schema_version': 1,
        'kind': 'batch_machined_step_export',
        'mode': 'live_solidworks',
        'out_dir': str(dst),
        'sets_qty': sets_i,
        'exported_count': len(exported_items),
        'skipped_count': len(skipped_items),
        'failed_count': len(failed_items),
        'exported_items': exported_items,
        'skipped_items': skipped_items,
        'failed_items': failed_items,
        'source_unchanged': True,
        'production_approved': False,
    }
    (dst / 'batch_step_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest
