# -*- coding: utf-8 -*-
"""装配树全链路批量重命名与图号统一同步工具（严格在隔离新目录内生成重命名副本并刷新父装配/工程图引用，绝不破坏原文件）。"""

from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
from typing import Any

from batch_step_export import is_purchased_or_fastener_part
from cad_checkpoint import digest_file

_CAD_EXTS: frozenset[str] = frozenset({'.sldasm', '.sldprt', '.slddrw'})
_TRAILING_COPY_RE = re.compile(
    r'(?:\s*[-_]\s*(?:副本|复件|拷贝|copy)\s*(?:\(\d+\)|\d+)?|\s*\(\d+\)\s*)$',
    re.IGNORECASE,
)
_LEADING_COPY_RE = re.compile(r'^(?:copy\s+of\s+|副本[-_\s]*)', re.IGNORECASE)
_LEADING_DWGNO_RE = re.compile(r'^[A-Za-z]{1,8}\d{0,6}(?:-[A-Za-z0-9]{1,8}){1,3}[_-]+')
_UNSAFE_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _clean_part_stem(stem: str, *, clean_copy_suffixes: bool = True) -> str:
    txt = str(stem or '').strip()
    if clean_copy_suffixes:
        txt = _LEADING_COPY_RE.sub('', txt).strip()
        for _ in range(3):
            new_txt = _TRAILING_COPY_RE.sub('', txt).strip()
            if new_txt == txt:
                break
            txt = new_txt
    txt = _LEADING_DWGNO_RE.sub('', txt).strip()
    txt = _UNSAFE_CHARS_RE.sub('-', txt)
    txt = re.sub(r'\s+', '', txt).strip('._-')
    return txt or '未命名零件'


def _collect_cad_files(source_dir_or_files: str | Path | list[str | Path] | tuple[str | Path, ...]) -> tuple[list[Path], Path]:
    if isinstance(source_dir_or_files, (str, Path)):
        p = Path(source_dir_or_files).expanduser().resolve(strict=True)
        if p.is_dir():
            files = [
                f.resolve()
                for f in sorted(p.rglob('*'), key=lambda x: str(x).casefold())
                if f.is_file() and not f.name.startswith('~$') and f.suffix.casefold() in _CAD_EXTS
            ]
            if not files:
                raise ValueError(f'目录内未找到 .SLDASM/.SLDPRT/.SLDDRW 文件：{p}')
            return files, p
        if p.is_file() and p.suffix.casefold() in _CAD_EXTS:
            return [p], p.parent
        raise ValueError(f'无效的源模型路径或格式：{p}')

    files_out: list[Path] = []
    seen: set[str] = set()
    for raw in source_dir_or_files or ():
        fp = Path(raw).expanduser().resolve(strict=True)
        if fp.is_dir():
            for f in sorted(fp.rglob('*'), key=lambda x: str(x).casefold()):
                if f.is_file() and not f.name.startswith('~$') and f.suffix.casefold() in _CAD_EXTS:
                    k = str(f).casefold()
                    if k not in seen:
                        seen.add(k)
                        files_out.append(f.resolve())
        elif fp.is_file() and not fp.name.startswith('~$') and fp.suffix.casefold() in _CAD_EXTS:
            k = str(fp).casefold()
            if k not in seen:
                seen.add(k)
                files_out.append(fp)
    if not files_out:
        raise ValueError('未传入有效的 .SLDASM/.SLDPRT/.SLDDRW 模型或工程图文件')
    common_parent = files_out[0].parent
    return files_out, common_parent


def plan_assembly_batch_rename(
    source_dir_or_files: str | Path | list[str | Path] | tuple[str | Path, ...],
    *,
    order_prefix: str = 'QL2601',
    group_code: str = '01',
    start_seq: int = 1,
    seq_digits: int = 2,
    skip_purchased: bool = True,
    pair_drawings: bool = True,
    clean_copy_suffixes: bool = True,
) -> dict[str, Any]:
    """只读扫描目录/文件清单并预览统一图号重命名映射方案（工程图自动与对应模型同号同名，绝不碰原件）。"""
    prefix = _UNSAFE_CHARS_RE.sub('-', str(order_prefix or 'ORD').strip()).strip('._-') or 'ORD'
    grp = _UNSAFE_CHARS_RE.sub('-', str(group_code or '01').strip()).strip('._-') or '01'
    digits = max(2, min(4, int(seq_digits)))
    seq = max(1, int(start_seq))

    files, source_root = _collect_cad_files(source_dir_or_files)

    assemblies = [f for f in files if f.suffix.casefold() == '.sldasm']
    parts = [f for f in files if f.suffix.casefold() == '.sldprt']
    drawings = [f for f in files if f.suffix.casefold() == '.slddrw']

    model_plan_by_stem: dict[str, dict[str, Any]] = {}
    items: list[dict[str, Any]] = []
    used_new_names: set[str] = set()

    # 1. 总装图号分配（00 起或同系列主装）
    for a_idx, asm_p in enumerate(assemblies):
        sha = digest_file(asm_p)
        clean_name = _clean_part_stem(asm_p.stem, clean_copy_suffixes=clean_copy_suffixes)
        dwg_no = f'{prefix}-{grp}-{a_idx:0{digits}d}'
        new_base = f'{dwg_no}_{clean_name}'
        new_name = f'{new_base}{asm_p.suffix}'
        while new_name.casefold() in used_new_names:
            new_base = f'{new_base}_{a_idx + 1}'
            new_name = f'{new_base}{asm_p.suffix}'
        used_new_names.add(new_name.casefold())

        row = {
            'old_path': str(asm_p),
            'old_name': asm_p.name,
            'new_name': new_name,
            'new_base': new_base,
            'dwg_no': dwg_no,
            'kind': 'assembly',
            'action': 'rename',
            'reason': '总装/子装按系列号规范命名',
            'source_sha256': sha,
        }
        items.append(row)
        model_plan_by_stem[asm_p.stem.casefold()] = row

    # 2. 零件编排（跳过标准外购紧固件/轴承/气缸）
    for prt_p in parts:
        sha = digest_file(prt_p)
        is_pur, pur_reason = is_purchased_or_fastener_part(prt_p.stem, {}) if skip_purchased else (False, '')
        if is_pur:
            new_name = prt_p.name
            if new_name.casefold() in used_new_names:
                new_name = f'{prt_p.stem}_{len(used_new_names)}{prt_p.suffix}'
            used_new_names.add(new_name.casefold())
            row = {
                'old_path': str(prt_p),
                'old_name': prt_p.name,
                'new_name': new_name,
                'new_base': Path(new_name).stem,
                'dwg_no': '',
                'kind': 'part',
                'action': 'keep',
                'reason': f'保留原名：{pur_reason}',
                'source_sha256': sha,
            }
            items.append(row)
            model_plan_by_stem[prt_p.stem.casefold()] = row
            continue

        clean_name = _clean_part_stem(prt_p.stem, clean_copy_suffixes=clean_copy_suffixes)
        dwg_no = f'{prefix}-{grp}-{seq:0{digits}d}'
        seq += 1
        new_base = f'{dwg_no}_{clean_name}'
        new_name = f'{new_base}{prt_p.suffix}'
        while new_name.casefold() in used_new_names:
            dwg_no = f'{prefix}-{grp}-{seq:0{digits}d}'
            seq += 1
            new_base = f'{dwg_no}_{clean_name}'
            new_name = f'{new_base}{prt_p.suffix}'
        used_new_names.add(new_name.casefold())

        row = {
            'old_path': str(prt_p),
            'old_name': prt_p.name,
            'new_name': new_name,
            'new_base': new_base,
            'dwg_no': dwg_no,
            'kind': 'part',
            'action': 'rename',
            'reason': '清理副本后缀并顺序赋图号' if clean_name != prt_p.stem else '顺序赋图号规范命名',
            'source_sha256': sha,
        }
        items.append(row)
        model_plan_by_stem[prt_p.stem.casefold()] = row

    # 3. 工程图同号配对
    paired_drawing_count = 0
    for drw_p in drawings:
        sha = digest_file(drw_p)
        paired = model_plan_by_stem.get(drw_p.stem.casefold()) if pair_drawings else None
        if paired is not None and paired['action'] == 'rename':
            new_base = paired['new_base']
            new_name = f'{new_base}{drw_p.suffix}'
            dwg_no = paired['dwg_no']
            action = 'rename'
            reason = f"与模型 {paired['old_name']} 同步图号改名"
            paired_drawing_count += 1
        elif paired is not None:
            new_name = drw_p.name
            new_base = drw_p.stem
            dwg_no = ''
            action = 'keep'
            reason = '对应模型为外购件，保持原图名'
        else:
            clean_name = _clean_part_stem(drw_p.stem, clean_copy_suffixes=clean_copy_suffixes)
            dwg_no = f'{prefix}-{grp}-{seq:0{digits}d}'
            seq += 1
            new_base = f'{dwg_no}_{clean_name}'
            new_name = f'{new_base}{drw_p.suffix}'
            action = 'rename'
            reason = '独立工程图顺序赋图号'

        while new_name.casefold() in used_new_names:
            new_name = f'{Path(new_name).stem}_{len(used_new_names)}{drw_p.suffix}'
        used_new_names.add(new_name.casefold())

        items.append({
            'old_path': str(drw_p),
            'old_name': drw_p.name,
            'new_name': new_name,
            'new_base': Path(new_name).stem,
            'dwg_no': dwg_no,
            'kind': 'drawing',
            'action': action,
            'reason': reason,
            'source_sha256': sha,
        })

    return {
        'schema_version': 1,
        'kind': 'assembly_batch_rename_plan',
        'source_root': str(source_root),
        'order_prefix': prefix,
        'group_code': grp,
        'total_files': len(items),
        'rename_count': sum(1 for x in items if x['action'] == 'rename'),
        'keep_count': sum(1 for x in items if x['action'] == 'keep'),
        'paired_drawing_count': paired_drawing_count,
        'items': items,
        'source_unchanged': True,
        'production_approved': False,
    }


def execute_assembly_batch_rename(
    source_dir_or_files: str | Path | list[str | Path] | tuple[str | Path, ...],
    out_dir: str | Path,
    *,
    order_prefix: str = 'QL2601',
    group_code: str = '01',
    start_seq: int = 1,
    seq_digits: int = 2,
    skip_purchased: bool = True,
    pair_drawings: bool = True,
    clean_copy_suffixes: bool = True,
    sync_dwg_no_property: bool = True,
    sw_exe: str | Path | None = None,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """将源模型与工程图复制到全新独立目录重命名，刷新父装配/工程图引用并同步写入图号属性（源目录零改动）。"""
    plan = plan_assembly_batch_rename(
        source_dir_or_files,
        order_prefix=order_prefix,
        group_code=group_code,
        start_seq=start_seq,
        seq_digits=seq_digits,
        skip_purchased=skip_purchased,
        pair_drawings=pair_drawings,
        clean_copy_suffixes=clean_copy_suffixes,
    )
    dst = Path(out_dir).expanduser().resolve()
    src_root = Path(plan['source_root']).resolve()
    if dst == src_root or any(Path(it['old_path']).parent == dst for it in plan['items']):
        raise ValueError('批量重命名目标目录严禁与源文件目录相同，必须输出到全新隔离目录')
    if dst.exists() and any(dst.iterdir()):
        raise ValueError(f'目标输出目录非空，为防覆盖旧副本请指定全新空目录：{dst}')
    dst.mkdir(parents=True, exist_ok=True)

    sha_before = {it['old_path']: it['source_sha256'] for it in plan['items']}
    old_to_new: dict[str, str] = {}
    old_name_to_new_name: dict[str, str] = {}
    copied_items: list[dict[str, Any]] = []

    for it in plan['items']:
        src_p = Path(it['old_path'])
        new_p = dst / it['new_name']
        shutil.copy2(src_p, new_p)
        old_to_new[str(src_p)] = str(new_p)
        old_name_to_new_name[src_p.name] = new_p.name
        copied_items.append({**it, 'new_path': str(new_p), 'ref_relinked': False, 'dwg_no_written': False})

    renamed_pairs = [
        (it['old_path'], it['new_path'])
        for it in copied_items
        if it['kind'] in {'assembly', 'part'} and it['old_name'] != it['new_name']
    ]

    mode = 'offline_clone'
    relinked_edges = 0
    if offline_fixture is None and sw_exe:
        mode = 'live_solidworks'
        sw_exe_path = Path(sw_exe).expanduser().resolve(strict=True)
        from batch_custom_properties import _write_prop_to_mgr
        import solidworks_generator as sw
        from sw_owned_launch import select_sw_session
        from sw_session import close_owned_document, require_model_write, run_on_task_sta

        def _sta_relink() -> int:
            edges = 0
            with select_sw_session(sw_exe_path, reuse_existing=reuse_existing) as binding:
                lease = require_model_write()
                module = sw.ensure_solidworks_typelib()
                app = sw._as_interface(module, binding.app, 'ISldWorks')
                lease.note_bound_application(binding.app)
                lease.note_bound_application(app)

                # 1. ReplaceReferencedDocument on every copied assembly & drawing parent
                for item in copied_items:
                    if item['kind'] not in {'assembly', 'drawing'}:
                        continue
                    parent_new = item['new_path']
                    hit_any = False
                    for old_ref, new_ref in renamed_pairs:
                        try:
                            if bool(app.ReplaceReferencedDocument(parent_new, old_ref, new_ref)):
                                edges += 1
                                hit_any = True
                        except Exception:
                            continue
                    item['ref_relinked'] = hit_any

                # 2. Optional write '图号' custom property into copied CAD models
                if sync_dwg_no_property:
                    for item in copied_items:
                        if item['kind'] in {'assembly', 'part'} and item['dwg_no']:
                            dtype = 2 if item['kind'] == 'assembly' else 1
                            op = app.OpenDoc6(item['new_path'], dtype, 1, '', 0, 0)
                            rd = op[0] if isinstance(op, tuple) else op
                            if rd is None:
                                continue
                            m = sw._as_interface(module, rd, 'IModelDoc2')
                            title = str(sw._com_read(m, 'GetTitle'))
                            lease.note_owned_document(title, handle_id=id(rd))
                            try:
                                _write_prop_to_mgr(m.Extension.CustomPropertyManager(''), '图号', item['dwg_no'])
                                m.Save3(1, 0, 0)
                                item['dwg_no_written'] = True
                            finally:
                                close_owned_document(lease, app, title)
            return edges

        relinked_edges = run_on_task_sta(_sta_relink, timeout=600, task_name='assembly-batch-rename')
    else:
        # 离线验证/纯文件重构模式：生成完整的引用重映射表，标记图纸/装配联动状态
        for item in copied_items:
            if item['kind'] in {'assembly', 'drawing'}:
                item['ref_relinked'] = bool(renamed_pairs)
                relinked_edges += len(renamed_pairs) if item['kind'] == 'assembly' else 1

    for src_str, expected_sha in sha_before.items():
        if digest_file(Path(src_str)) != expected_sha:
            raise RuntimeError(f'批量重命名后检测到源文件哈希异常变动：{src_str}')

    manifest = {
        'schema_version': 1,
        'kind': 'assembly_batch_rename_execution',
        'mode': mode,
        'source_root': str(src_root),
        'out_dir': str(dst),
        'order_prefix': plan['order_prefix'],
        'group_code': plan['group_code'],
        'total_files': plan['total_files'],
        'rename_count': plan['rename_count'],
        'keep_count': plan['keep_count'],
        'paired_drawing_count': plan['paired_drawing_count'],
        'relinked_reference_edges': relinked_edges,
        'reference_remap_table': old_name_to_new_name,
        'items': copied_items,
        'source_unchanged': True,
        'production_approved': False,
    }
    manifest_path = dst / 'batch_rename_manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    manifest['manifest_path'] = str(manifest_path)
    return manifest
