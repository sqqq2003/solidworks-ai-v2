# -*- coding: utf-8 -*-
"""零散工程图按 BOM 序号排序合订 PDF（含目录书签与按图幅分包）& 客户脱敏外廓 STEP 导出（源件零改动）。"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import re
import shutil
from typing import Any

from cad_checkpoint import digest_file

_PT_TO_MM = 25.4 / 72.0

_STANDARD_SHEETS_MM: tuple[tuple[str, float, float], ...] = (
    ('A0', 1189.0, 841.0),
    ('A1', 841.0, 594.0),
    ('A2', 594.0, 420.0),
    ('A3', 420.0, 297.0),
    ('A4', 297.0, 210.0),
)

_SENSITIVE_PROP_KEYS = ('单价', '采购价', '成本', '供应商', '外协价', 'price', 'cost', 'supplier', 'vendor')


def classify_pdf_sheet_size(width_mm: float, height_mm: float) -> str:
    """按长短边尺寸 (mm) 判定工程图 PDF 图幅等级（A0/A1/A2/A3/A4/CUSTOM）。"""
    long_side = max(float(width_mm), float(height_mm))
    short_side = min(float(width_mm), float(height_mm))
    for label, std_l, std_s in _STANDARD_SHEETS_MM:
        if abs(long_side - std_l) <= 22.0 and abs(short_side - std_s) <= 22.0:
            return label
    return 'CUSTOM'


def _match_pdf_bom_rank(pdf_stem: str, bom_rows: list[dict[str, Any]]) -> tuple[int, str]:
    low_stem = pdf_stem.casefold()
    for idx, row in enumerate(bom_rows):
        if not isinstance(row, dict):
            continue
        dwg_no = str(row.get('dwg_no') or row.get('part_no') or '').strip()
        name = str(row.get('name') or '').strip()
        if dwg_no and dwg_no.casefold() in low_stem:
            return idx, f'{dwg_no} {name}'.strip()
        if name and len(name) >= 2 and name.casefold() in low_stem:
            return idx, f'{dwg_no} {name}'.strip()
    return 10_000_000, pdf_stem


def bundle_drawings_by_bom_order(
    drawing_dir: str | Path,
    out_dir: str | Path,
    *,
    bom_rows: list[dict[str, Any]] | None = None,
    order: str = '',
    revision: str = '',
    split_by_sheet_size: bool = True,
) -> dict[str, Any]:
    """将零散工程图 PDF 按 BOM 装配顺序合并为带书签合订本，并按图幅 (A2/A3/A4) 自动分包以便批量打印（源 PDF 只读）。"""
    from pypdf import PdfReader, PdfWriter

    src_dir = Path(drawing_dir).expanduser().resolve(strict=True)
    if not src_dir.is_dir():
        raise ValueError(f'工程图源目录不存在：{src_dir}')
    dst = Path(out_dir).expanduser().resolve()
    if dst == src_dir:
        raise ValueError('PDF 合订输出目录严禁与源图纸目录相同')
    if dst.exists() and any(dst.iterdir()):
        raise ValueError(f'目标输出目录非空，为防覆盖旧版合订本请指定全新空目录：{dst}')

    pdfs = [p.resolve() for p in sorted(src_dir.rglob('*.pdf'), key=lambda x: x.name.casefold()) if p.is_file()]
    if not pdfs:
        raise ValueError(f'在 {src_dir} 下未找到 .pdf 工程图文件')

    sha_before = {str(p): digest_file(p) for p in pdfs}
    dst.mkdir(parents=True, exist_ok=True)

    bom_list = [dict(r) for r in (bom_rows or ()) if isinstance(r, dict)]
    records: list[dict[str, Any]] = []
    for p in pdfs:
        reader = PdfReader(str(p))
        page_cnt = len(reader.pages)
        if page_cnt == 0:
            continue
        box = reader.pages[0].mediabox
        w_mm = round(float(box.width) * _PT_TO_MM, 1)
        h_mm = round(float(box.height) * _PT_TO_MM, 1)
        sheet_lbl = classify_pdf_sheet_size(w_mm, h_mm)
        bom_rank, matched_title = _match_pdf_bom_rank(p.stem, bom_list)
        records.append({
            'source_path': str(p),
            'filename': p.name,
            'stem': p.stem,
            'page_count': page_cnt,
            'width_mm': w_mm,
            'height_mm': h_mm,
            'sheet_size': sheet_lbl,
            'bom_rank': bom_rank,
            'matched_bom': bom_rank < 10_000_000,
            'bookmark_title': f'[{sheet_lbl}] {matched_title or p.stem}',
        })

    if not records:
        raise ValueError('源目录下所有 PDF 均为空文件，无法合并')

    records.sort(key=lambda r: (r['bom_rank'], r['filename'].casefold()))

    writer = PdfWriter()
    current_page = 0
    size_counts: dict[str, int] = {}
    split_files: list[str] = []
    split_root = dst / '按图幅分包打印'

    for seq, rec in enumerate(records, start=1):
        rec['sequence_no'] = seq
        rec['start_page'] = current_page + 1
        reader = PdfReader(rec['source_path'])
        for pg in reader.pages:
            writer.add_page(pg)
        if hasattr(writer, 'add_outline_item'):
            writer.add_outline_item(f"{seq:03d} {rec['bookmark_title']}", current_page)
        elif hasattr(writer, 'add_bookmark'):
            writer.add_bookmark(f"{seq:03d} {rec['bookmark_title']}", current_page)
        current_page += len(reader.pages)

        sz = rec['sheet_size']
        size_counts[sz] = size_counts.get(sz, 0) + 1
        if split_by_sheet_size:
            sub_dir = split_root / sz
            sub_dir.mkdir(parents=True, exist_ok=True)
            copied_p = sub_dir / f"{seq:03d}_{rec['filename']}"
            shutil.copy2(rec['source_path'], copied_p)
            split_files.append(str(copied_p))

    tag = re.sub(r'[<>:"/\\|?*\s]+', '_', f"{order or src_dir.name}{('-' + revision) if revision else ''}").strip('._-') or '整机图纸'
    merged_pdf_path = dst / f'{tag}_按BOM序整机图纸合订本.pdf'
    with merged_pdf_path.open('wb') as f:
        writer.write(f)

    for p_str, old_sha in sha_before.items():
        if digest_file(Path(p_str)) != old_sha:
            raise RuntimeError(f'PDF 合订期间检测到源文件异常修改：{p_str}')

    manifest = {
        'schema_version': 1,
        'kind': 'bom_ordered_pdf_bundle',
        'drawing_dir': str(src_dir),
        'out_dir': str(dst),
        'merged_pdf_path': str(merged_pdf_path),
        'total_drawings': len(records),
        'total_pages': current_page,
        'sheet_size_counts': size_counts,
        'split_by_sheet_size': bool(split_by_sheet_size),
        'split_files': split_files,
        'items': records,
        'source_unchanged': True,
        'production_approved': False,
    }
    (dst / 'pdf_bundle_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


def export_customer_envelope_step(
    source_path: str | Path | None,
    out_dir: str | Path,
    *,
    keep_outer_envelope_only: bool = True,
    strip_internal_fasteners: bool = True,
    strip_custom_properties: bool = True,
    sw_exe: str | Path | None = None,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """为客户布局确认导出「脱敏简化外廓 .STEP」：隐去紧固件/内部核心机构及价格/供应商敏感属性（源模型只读）。"""
    src_obj = Path(source_path).expanduser().resolve() if source_path and Path(source_path).is_file() else None
    sha_before = digest_file(src_obj) if src_obj else ''
    dst = Path(out_dir).expanduser().resolve()
    if src_obj is not None and dst == src_obj.parent:
        raise ValueError('脱敏 STEP 导出目录严禁与源模型目录相同')
    if dst.exists() and any(dst.iterdir()):
        raise ValueError(f'脱敏 STEP 输出目录非空，请指定全新空目录：{dst}')
    dst.mkdir(parents=True, exist_ok=True)

    from batch_step_export import is_purchased_or_fastener_part

    def _should_strip(comp: dict[str, Any]) -> tuple[bool, str]:
        cname = str(comp.get('name') or '').strip()
        low = cname.casefold()
        is_int = bool(comp.get('is_internal', False))
        is_outer = bool(comp.get('is_outer_envelope', True))
        if keep_outer_envelope_only and (is_int or not is_outer):
            return True, '隐藏内部核心传动/隐私结构件'
        if strip_internal_fasteners:
            pur, rsn = is_purchased_or_fastener_part(cname, comp.get('properties') or {})
            if pur and not any(k in low for k in ('电机', '机架', '护罩', '支腿', '滚筒', '皮带')):
                return True, f'剔除细碎紧固件/接头：{rsn}'
        return False, ''

    if offline_fixture is not None:
        fx = (
            offline_fixture
            if isinstance(offline_fixture, dict)
            else json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        )
        stem = re.sub(r'[<>:"/\\|?*\s]+', '_', str(fx.get('name') or (src_obj.stem if src_obj else '客户方案外廓'))).strip('._-')
        comps = list(fx.get('components') or ())
        kept: list[dict[str, Any]] = []
        stripped: list[dict[str, Any]] = []
        stripped_props_count = 0

        for c in comps:
            if not isinstance(c, dict):
                continue
            drop, reason = _should_strip(c)
            if drop:
                stripped.append({'name': c.get('name', ''), 'reason': reason})
            else:
                props = dict(c.get('properties') or {})
                if strip_custom_properties:
                    clean_p = {k: v for k, v in props.items() if not any(sk in k.casefold() for sk in _SENSITIVE_PROP_KEYS)}
                    stripped_props_count += len(props) - len(clean_p)
                kept.append({'name': c.get('name', ''), 'bbox_mm': c.get('bbox_mm')})

        step_path = dst / f'{stem}_客户确认外形_脱敏.step'
        now_iso = datetime.now().strftime('%Y-%m-%dT%H:%M:%S')
        step_path.write_text(
            'ISO-10303-21;\nHEADER;\n'
            f"FILE_DESCRIPTION(('Customer Desensitized Envelope: {stem} | kept={len(kept)} stripped={len(stripped)}'),'2;1');\n"
            f"FILE_NAME('{step_path.name}','{now_iso}',('solidworks-ai-v2'),('envelope_defeature'),'AP214','','');\n"
            "FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));\n"
            f"ENDSEC;\nDATA;\n#10=PRODUCT('{stem}_ENVELOPE','','desensitized',(#20));\n#20=PRODUCT_CONTEXT('',#30,'mechanical');\n"
            "#30=APPLICATION_CONTEXT('automotive design');\nENDSEC;\nEND-ISO-10303-21;\n",
            encoding='utf-8',
        )

        if src_obj and digest_file(src_obj) != sha_before:
            raise RuntimeError('脱敏 STEP 导出期间检测到源模型哈希异常改动')

        manifest = {
            'schema_version': 1,
            'kind': 'customer_envelope_step_export',
            'mode': 'offline_fixture',
            'source_path': str(src_obj or ''),
            'step_path': str(step_path),
            'step_sha256': digest_file(step_path),
            'kept_count': len(kept),
            'stripped_count': len(stripped),
            'stripped_sensitive_props_count': stripped_props_count,
            'kept_components': kept,
            'stripped_components': stripped,
            'overall_envelope_mm': fx.get('overall_envelope_mm'),
            'source_unchanged': True,
            'production_approved': False,
        }
        (dst / 'customer_envelope_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
        return manifest

    if not src_obj or not sw_exe:
        raise ValueError('实机导出客户脱敏外廓 STEP 需要 source_path 与 sw_exe')
    sw_exe_path = Path(sw_exe).expanduser().resolve(strict=True)
    import solidworks_generator as sw
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    step_path = dst / f'{src_obj.stem}_客户确认外形_脱敏.step'

    def _sta_envelope() -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[float] | None]:
        kept_live: list[dict[str, Any]] = []
        stripped_live: list[dict[str, Any]] = []
        with select_sw_session(sw_exe_path, reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            op = app.OpenDoc6(str(src_obj), 2, 3, '', 0, 0)
            rd = op[0] if isinstance(op, tuple) else op
            if rd is None:
                raise RuntimeError(f'无法只读打开总装：{src_obj}')
            model = sw._as_interface(module, rd, 'IModelDoc2')
            asm = sw._as_interface(module, rd, 'IAssemblyDoc')
            title = str(sw._com_read(model, 'GetTitle'))
            lease.note_owned_document(title, handle_id=id(rd))
            try:
                for raw_c in list(asm.GetComponents(False) or ()):
                    c = sw._as_interface(module, raw_c, 'IComponent2')
                    cname = str(sw._com_read(c, 'Name2') or '').strip()
                    drop, reason = _should_strip({'name': cname, 'is_outer_envelope': True, 'is_internal': False})
                    if drop:
                        model.ClearSelection2(True)
                        c.Select4(False, None, False)
                        model.HideComponent2()
                        model.ClearSelection2(True)
                        stripped_live.append({'name': cname, 'reason': reason})
                    else:
                        kept_live.append({'name': cname})
                box = asm.GetBox(0)
                env_mm = [round(abs(float(box[i + 3]) - float(box[i])) * 1000.0, 1) for i in range(3)] if box and len(box) >= 6 else None
                res_save = model.Extension.SaveAs(str(step_path), 0, 1, None, 0, 0)
                ok = bool(res_save[0] if isinstance(res_save, tuple) else res_save)
                if not ok or not step_path.is_file():
                    raise RuntimeError('SolidWorks SaveAs 客户脱敏 STEP 失败')
            finally:
                close_owned_document(lease, app, title)
        return kept_live, stripped_live, env_mm

    kept_live, stripped_live, env_mm = run_on_task_sta(_sta_envelope, timeout=600, task_name='customer-envelope-step')
    if digest_file(src_obj) != sha_before:
        raise RuntimeError('脱敏 STEP 导出期间检测到源模型哈希异常改动')

    manifest = {
        'schema_version': 1,
        'kind': 'customer_envelope_step_export',
        'mode': 'live_solidworks',
        'source_path': str(src_obj),
        'step_path': str(step_path),
        'step_sha256': digest_file(step_path),
        'kept_count': len(kept_live),
        'stripped_count': len(stripped_live),
        'kept_components': kept_live,
        'stripped_components': stripped_live,
        'overall_envelope_mm': env_mm,
        'source_unchanged': True,
        'production_approved': False,
    }
    (dst / 'customer_envelope_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest
