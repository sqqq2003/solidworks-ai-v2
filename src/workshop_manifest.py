"""Collect workshop inputs from explicitly selected reports and source files."""
import csv
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from batch_drawing_export import parse_bom_quantities
from cad_checkpoint import digest_file
from project_delivery import read_json

SHEET_ROLES = {'下料.DXF': 'cutting', '折弯参考.DXF': 'bend_reference',
               '尺寸与工艺说明.txt': 'notes'}
DRAWING_ROLES = {'slddrw': 'drawing', 'pdf': 'drawing', 'bom_csv': 'bom'}


def scan_workshop_source(source_root: str | Path) -> dict[str, Any]:
    """只读扫描来源目录内合法的出图回执、展开清单、汇总表与独立下料表，自动排除重复引用文件。"""
    root = Path(source_root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f'来源目录不存在：{source_root}')

    reports: list[Path] = []
    referenced_files: set[Path] = set()
    summary_rows: list[str] = []

    def _in_packaged_subdir(cand: Path) -> bool:
        try:
            parts = cand.relative_to(root).parts[:-1]
        except ValueError:
            return False
        return any(part == '05_车间交付包' or part.endswith('-车间交付包') for part in parts)

    for cand in sorted(root.rglob('*.json')):
        if not cand.is_file() or _in_packaged_subdir(cand):
            continue
        if cand.name in {
            'batch_drawing_progress.json',
            'full_delivery_progress.json',
            'job_checkpoint.json',
            'dfm_preflight_report.json',
            'interference_preflight_report.json',
            'revision_diff_report.json',
            'reconstruction_diagnostics_report.json',
            'drawing_layout_report.json',
            '车间交付清单.json',
            'full_delivery_manifest.json',
            'full_visual_review.json',
            'visual_review_report.json',
        }:
            continue
        try:
            data = json.loads(cand.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeError, ValueError):
            continue
        if not isinstance(data, dict) or data.get('schema_version') != 1:
            continue
        if data.get('artifact_type') in {
            'job_checkpoint',
            'dfm_preflight_report',
            'interference_preflight_report',
            'revision_diff_report',
            'reconstruction_diagnostics_report',
            'drawing_layout_report',
            'machine_template_pack',
        }:
            continue
        if cand.name == 'batch_drawing_manifest.json':
            reports.append(cand)
            bindings = data.get('output_bindings') or []
            passed = sum(1 for item in (data.get('items') or []) if item.get('status') == 'passed')
            summary_rows.append(f'出图清单：{cand.relative_to(root).as_posix()}（通过 {passed}/{len(data.get("items") or ())} 件）')
            for b in bindings:
                arts = (b.get('artifacts') or {}) if isinstance(b, dict) else {}
                for art in arts.values():
                    p = (art or {}).get('path') if isinstance(art, dict) else None
                    if p:
                        try:
                            referenced_files.add(Path(p).resolve())
                        except OSError:
                            pass
        elif cand.name == 'five_sheets_manifest.json' or (data.get('kind') == 'company_five_sheets' and data.get('sheets')):
            reports.append(cand)
            pdf_bk = data.get('pdf_booklet')
            has_pdf = isinstance(pdf_bk, dict) and bool(pdf_bk.get('path'))
            summary_rows.append(
                f"五张车间套图：{cand.relative_to(root).as_posix()}（{data.get('machine_name', '')} · {len(data.get('sheets') or ())} 张 DXF{' + 合订本PDF' if has_pdf else ''}）"
            )
            if has_pdf:
                try:
                    referenced_files.add(Path(str(pdf_bk['path'])).resolve())
                except OSError:
                    pass
            for srow in data.get('sheets') or ():
                if not isinstance(srow, dict):
                    continue
                for k in ('path', 'latest', 'latest_alias'):
                    p = srow.get(k)
                    if p:
                        try:
                            referenced_files.add(Path(p).resolve())
                        except OSError:
                            pass
        elif cand.name == 'laser_export_manifest.json' or data.get('kind') == 'assembly_laser_export':
            reports.append(cand)
            summary_rows.append(
                f"整机激光展开：{cand.relative_to(root).as_posix()}（{len(data.get('sheet_parts') or ())} 种钣金 · {len(data.get('thickness_groups') or ())} 个板厚组）"
            )
            for srow in data.get('sheet_parts') or ():
                if not isinstance(srow, dict):
                    continue
                for p_raw in (srow.get('dxf_path'), cand.parent / str(srow.get('dxf_relpath') or ''), cand.parent / str(srow.get('bend_reference_relpath') or '')):
                    if p_raw:
                        try:
                            referenced_files.add(Path(p_raw).resolve())
                        except OSError:
                            pass
            xl = data.get('excel_summary')
            if isinstance(xl, dict):
                if xl.get('path'):
                    try:
                        referenced_files.add(Path(xl['path']).resolve())
                    except OSError:
                        pass
                for cf in xl.get('csv_files') or ():
                    if isinstance(cf, dict) and cf.get('path'):
                        try:
                            referenced_files.add(Path(cf['path']).resolve())
                        except OSError:
                            pass
        elif cand.name == 'excel_summary_manifest.json' or (data.get('format') in {'xlsx', 'csv_fallback'} and data.get('sheets')):
            reports.append(cand)
            fmt = str(data.get('format') or '')
            label = '4-Sheet Excel 汇总' if fmt == 'xlsx' else f"4 张 CSV 汇总（{len(data.get('csv_files') or ())} 个文件）"
            summary_rows.append(f'采购与下料汇总：{cand.relative_to(root).as_posix()}（{label}）')
            if data.get('path'):
                try:
                    p_xl = Path(str(data['path'])).resolve()
                    if p_xl.is_file():
                        referenced_files.add(p_xl)
                except OSError:
                    pass
            for cf in data.get('csv_files') or ():
                if isinstance(cf, dict) and cf.get('path'):
                    try:
                        referenced_files.add(Path(str(cf['path'])).resolve())
                    except OSError:
                        pass
        elif data.get('status') == 'exported_pending_engineering_review' and data.get('model_path') and data.get('artifacts'):
            reports.append(cand)
            summary_rows.append(f'下料展开：{cand.relative_to(root).as_posix()}（{Path(data["model_path"]).stem}）')
            for name in ('下料.DXF', '折弯参考.DXF', '尺寸与工艺说明.txt'):
                if (cand.parent / name).is_file():
                    referenced_files.add((cand.parent / name).resolve())

    # 仅收集未被上述回执引用的独立下料表文件，避免与车间 manifest 冲突
    cut_lists: list[Path] = []
    for cand in sorted(root.rglob('*')):
        if not cand.is_file() or _in_packaged_subdir(cand) or cand.suffix.casefold() not in {'.csv', '.xlsx', '.pdf'}:
            continue
        resolved = cand.resolve()
        if resolved in referenced_files:
            continue
        lower = cand.name.casefold()
        if ('下料' in cand.name or 'cut' in lower) and '交付' not in cand.name:
            cut_lists.append(resolved)
            summary_rows.append(f'独立下料表：{cand.relative_to(root).as_posix()}')

    return {
        'source_root': str(root),
        'reports': [str(p) for p in reports],
        'cut_lists': [str(p) for p in cut_lists],
        'summary_lines': summary_rows,
    }


def collect_workshop_manifest(source_root, *, order, revision, reports, cut_lists=()):
    """Keep explicit selection, source identity and engineering gaps in one draft."""
    if not order.strip() or not revision.strip() or not source_root:
        raise ValueError('请填写订单编号、版次和来源目录')
    root = Path(source_root).resolve(strict=True)
    if not root.is_dir() or not (reports or cut_lists):
        raise ValueError('请选择来源目录及至少一个出图结果、展开回执或下料表')

    items, issues, provenance = [], [], []
    seen_files, model_versions, sheet_models = {}, {}, set()
    drawing_reports, bom_reports = [], []

    def issue(code, **details):
        issues.append({'code': code, **details})

    def add_file(path, expected, provenance_path, part, category, role, **details):
        try:
            original = Path(path)
            resolved = original.resolve(strict=True)
            relative = resolved.relative_to(root).as_posix()
            if original.is_symlink() or not resolved.is_file() or not resolved.stat().st_size:
                raise ValueError()
            actual = digest_file(resolved)
            if expected != actual:
                raise ValueError()
        except (OSError, TypeError, ValueError):
            issue('文件缺失、超出来源目录或哈希不匹配', path=str(path), part_id=part)
            return None
        key = relative.casefold()
        identity = (part, role)
        if key in seen_files:
            issue('重复引用交付文件', path=relative, part_id=part)
            if seen_files[key][1] is not None and seen_files[key][0] != identity:
                items.remove(seen_files[key][1])
                seen_files[key] = (None, None)
            return None
        item = dict(path=relative, sha256=actual, part_id=part, category=category, role=role,
                    source_receipt=provenance_path, **details)
        items.append(item)
        seen_files[key] = (identity, item)
        return resolved

    def model_key(path, checksum):
        model = Path(path)
        if not model.is_absolute() or not isinstance(checksum, str) or not checksum:
            raise ValueError('结果缺少可核对的模型路径或哈希')
        identity = str(model.resolve()).casefold()
        model_versions.setdefault(identity, set()).add(checksum)
        return identity, checksum

    def provenance_for(path):
        relative = path.relative_to(root).as_posix()
        entry = {'path': relative, 'sha256': digest_file(path)}
        provenance.append(entry)
        return relative

    for path in dict.fromkeys(Path(value).resolve(strict=True) for value in reports):
        receipt = provenance_for(path)
        data = read_json(path)
        if digest_file(path) != provenance[-1]['sha256']:
            raise ValueError(f'读取时结果文件发生变化：{path.name}')
        if (
            not isinstance(data, dict)
            or data.get('schema_version') != 1
            or path.name in {
                'job_checkpoint.json',
                'dfm_preflight_report.json',
                'interference_preflight_report.json',
                'revision_diff_report.json',
                'reconstruction_diagnostics_report.json',
                'drawing_layout_report.json',
            }
            or data.get('artifact_type') in {
                'job_checkpoint',
                'dfm_preflight_report',
                'interference_preflight_report',
                'revision_diff_report',
                'reconstruction_diagnostics_report',
                'drawing_layout_report',
                'machine_template_pack',
            }
        ):
            raise ValueError(f'无法识别结果文件：{path.name}')
        if any(data.get(key) and data[key] != expected
               for key, expected in (('order', order.strip()), ('revision', revision.strip()))):
            issue('结果的订单或版次与当前选择不一致', path=receipt)
            continue
        if not data.get('order') or not data.get('revision'):
            issue('来源结果未记录订单或版次，请核对选件归属', path=receipt)
        if path.name == 'batch_drawing_manifest.json':
            drawing_reports.append((receipt, data))
            continue
        if path.name == 'five_sheets_manifest.json' or data.get('kind') == 'company_five_sheets':
            if not (data.get('validation') or {}).get('passed'):
                issue('五张套图核验未通过', path=receipt, validation=data.get('validation'))
            src_info = data.get('source') or {}
            src_sha = ''
            if isinstance(src_info, dict) and src_info.get('path') and src_info.get('sha256'):
                src_sha = model_key(src_info['path'], src_info['sha256'])[1]
            sheet_roles = {
                '钣金图': ('sheet', 'cutting'),
                '方管图': ('tube', 'cutting'),
                '明细图': ('assembly', 'drawing'),
                '总图': ('assembly', 'drawing'),
                '三视图': ('assembly', 'drawing'),
            }
            machine = str(data.get('machine_name') or '整机').strip() or '整机'
            banjin_mat = str((data.get('banjin') or {}).get('material_text') or '').strip()
            for srow in data.get('sheets') or ():
                if not isinstance(srow, dict):
                    continue
                sname = srow.get('name')
                pair = sheet_roles.get(sname)
                if pair is None:
                    issue('五张套图包含未知图种', path=receipt, sheet=sname)
                    continue
                add_file(
                    srow.get('path'),
                    srow.get('sha256'),
                    receipt,
                    f'{machine}_{sname}',
                    pair[0],
                    pair[1],
                    sheet=sname,
                    model_sha256=src_sha,
                    material=(banjin_mat if sname == '钣金图' else ''),
                )
            pdf_bk = data.get('pdf_booklet')
            if isinstance(pdf_bk, dict) and pdf_bk.get('path') and pdf_bk.get('sha256'):
                add_file(
                    pdf_bk['path'],
                    pdf_bk['sha256'],
                    receipt,
                    f'{machine}_五张套图合订本',
                    'assembly',
                    'drawing',
                    model_sha256=src_sha,
                )
            if data.get('views_geometry_from_template'):
                if data.get('banjin_geometry_from_template') is False:
                    issue('五张套图三视图底图来自公司模板母图（钣金图已采用实机展开几何），投产前须核对三视图变更', path=receipt)
                else:
                    issue('五张套图三视图与钣金图形来自公司模板母图，投产前须核对几何变更', path=receipt)
            continue
        if path.name == 'laser_export_manifest.json' or data.get('kind') == 'assembly_laser_export':
            asm_raw = str(data.get('assembly_path') or '').strip()
            asm_sha = str(data.get('assembly_sha256') or '').strip()
            asm_stem = Path(asm_raw).stem if asm_raw else '整机'
            if data.get('failed_parts'):
                issue(
                    '整机激光展开导出存在失败零件',
                    path=receipt,
                    failed_count=len(data['failed_parts']),
                    failed_parts=data['failed_parts'],
                )
            for srow in data.get('sheet_parts') or ():
                if not isinstance(srow, dict):
                    continue
                pname = str(srow.get('name') or '钣金件').strip() or '钣金件'
                src_sha = str(srow.get('source_sha256') or '').strip()
                ident = str(srow.get('path') or srow.get('dxf_relpath') or pname)
                p_mat = str(srow.get('material') or '').strip()
                t_tag = str(srow.get('thickness_tag') or '').strip()
                if srow.get('path') and src_sha:
                    model_key(srow['path'], src_sha)
                dxf_p = srow.get('dxf_path') or (path.parent / str(srow.get('dxf_relpath') or ''))
                add_file(
                    dxf_p,
                    srow.get('dxf_sha256'),
                    receipt,
                    pname,
                    'sheet',
                    'cutting',
                    model_sha256=src_sha,
                    model_identity=ident,
                    thickness_mm=srow.get('thickness_mm'),
                    material=p_mat,
                    thickness_tag=t_tag,
                    flat_length_mm=srow.get('flat_length_mm'),
                    flat_width_mm=srow.get('flat_width_mm'),
                    unit_qty=srow.get('unit_qty'),
                    total_qty=srow.get('total_qty'),
                )
                if srow.get('bend_reference_relpath') and srow.get('bend_reference_sha256'):
                    ref_p = path.parent / str(srow['bend_reference_relpath'])
                    add_file(
                        ref_p,
                        srow['bend_reference_sha256'],
                        receipt,
                        pname,
                        'sheet',
                        'bend_reference',
                        model_sha256=src_sha,
                        model_identity=ident,
                        thickness_mm=srow.get('thickness_mm'),
                        material=p_mat,
                        thickness_tag=t_tag,
                        flat_length_mm=srow.get('flat_length_mm'),
                        flat_width_mm=srow.get('flat_width_mm'),
                        unit_qty=srow.get('unit_qty'),
                        total_qty=srow.get('total_qty'),
                    )
            xl = data.get('excel_summary')
            if isinstance(xl, dict):
                if xl.get('format') == 'xlsx' and xl.get('path') and xl.get('sha256'):
                    add_file(
                        xl['path'],
                        xl['sha256'],
                        receipt,
                        f'{asm_stem}_采购下料汇总',
                        'assembly',
                        'bom',
                        model_sha256=asm_sha,
                    )
                elif xl.get('format') == 'csv_fallback':
                    for cf in xl.get('csv_files') or ():
                        if isinstance(cf, dict) and cf.get('path') and cf.get('sha256'):
                            add_file(
                                cf['path'],
                                cf['sha256'],
                                receipt,
                                f"{asm_stem}_{Path(cf['path']).stem}",
                                'assembly',
                                'bom',
                                model_sha256=asm_sha,
                            )
            continue
        if path.name == 'excel_summary_manifest.json' or (data.get('format') in {'xlsx', 'csv_fallback'} and data.get('sheets')):
            if data.get('format') == 'xlsx' and data.get('path') and data.get('sha256'):
                add_file(
                    data['path'],
                    data['sha256'],
                    receipt,
                    '采购与下料汇总',
                    'assembly',
                    'bom',
                )
            elif data.get('format') == 'csv_fallback':
                for cf in data.get('csv_files') or ():
                    if isinstance(cf, dict) and cf.get('path') and cf.get('sha256'):
                        add_file(
                            cf['path'],
                            cf['sha256'],
                            receipt,
                            f"采购汇总_{Path(cf['path']).stem}",
                            'assembly',
                            'bom',
                        )
            continue
        if data.get('status') != 'exported_pending_engineering_review':
            raise ValueError(f'请选择批量出图清单或展开下料资料中的 manifest.json：{path.name}')
        key = model_key(data['model_path'], data['model_sha256'])
        part = Path(data['model_path']).stem
        if (path.parent / 'failure.json').exists():
            issue('展开结果未完成', part_id=part, path=receipt)
            continue
        sheet_models.add(key)
        required = ['下料.DXF', '尺寸与工艺说明.txt']
        if data.get('bend_count'):
            required.append('折弯参考.DXF')
        for name in required:
            add_file(path.parent / name, data['artifacts'].get(name), receipt, part, 'sheet',
                     SHEET_ROLES[name], model_sha256=key[1], model_identity=key[0])

    drawing_keys, complete_drawings = set(), set()
    for receipt, data in drawing_reports:
        for row in data['items']:
            if row.get('status') != 'passed':
                issue('出图仍需复核或补跑', part_id=row.get('id'), reason=row.get('failure_category'))
        for binding in data['output_bindings']:
            if binding.get('issues') or binding.get('status') != 'bound_for_review':
                issue('出图文件与模型或配置未绑定', part_id=binding.get('id'), findings=binding.get('issues'))
                continue
            key = model_key(binding['source'], binding['source_sha256'])
            model = Path(binding['source'])
            config = binding['configuration']
            drawing_key = (*key, config)
            if drawing_key in drawing_keys:
                issue('同一模型和配置有多份出图，请核对保留哪一批', part_id=model.stem, configuration=config)
                continue
            drawing_keys.add(drawing_key)
            category = ('assembly' if model.suffix.casefold() == '.sldasm'
                        else 'sheet' if key in sheet_models else 'unclassified')
            required = ['slddrw', 'pdf'] + (['bom_csv'] if category == 'assembly' else [])
            resolved_roles = set()
            for name in required:
                artifact = binding['artifacts'].get(name) or {}
                resolved = add_file(artifact.get('path'), artifact.get('sha256'), receipt, model.stem,
                                    category, DRAWING_ROLES[name], configuration=config,
                                    model_sha256=key[1], model_identity=key[0])
                if resolved:
                    resolved_roles.add(name)
                if resolved and name == 'bom_csv':
                    with resolved.open(encoding='utf-8-sig', newline='') as stream:
                        bom = parse_bom_quantities(list(csv.reader(stream)))
                    if not bom.get('by_part'):
                        issue('BOM 未读到可对账的零件和数量', part_id=model.stem, configuration=config)
                    else:
                        bom_reports.append((model.stem, config, bom['rows']))

            if set(required) == resolved_roles:
                complete_drawings.add(key)

    for path in dict.fromkeys(Path(value).resolve(strict=True) for value in cut_lists):
        if path.suffix.casefold() not in {'.csv', '.xlsx', '.pdf'}:
            raise ValueError('下料表请选 CSV、Excel 或 PDF')
        receipt = provenance_for(path)
        add_file(path, provenance[-1]['sha256'], receipt, path.stem, 'unclassified', 'cut_list')
        issue('下料表工序、零件和数量对应关系待确认', path=receipt)
    for key in sheet_models:
        if key not in complete_drawings:
            issue('展开件缺少同一模型版本的工程图', part_id=Path(key[0]).stem)
    changed_models = {path for path, hashes in model_versions.items() if len(hashes) > 1}
    for path in sorted(changed_models):
        issue('同一模型存在多个来源版本，相关文件暂缓打包', part_id=Path(path).stem)
    items = [item for item in items if item.get('model_identity') not in changed_models]
    candidates = {}
    for item in items:
        if item.get('model_identity') and item['category'] != 'assembly':
            key = item['part_id'].strip().casefold()
            candidates.setdefault(key, set()).add(item['model_identity'])
    bom_check = []
    for assembly, configuration, rows in bom_reports:
        for row in rows:
            part = row['part_key']
            quantity = row['quantity']
            matches = sorted(candidates.get(part.strip().casefold(), ()))
            status = ('quantity_unreadable' if quantity is None or quantity <= 0 else
                      'ambiguous_name' if len(matches) > 1 else
                      'name_match_pending_confirmation' if matches else 'no_name_match')
            bom_check.append({'assembly': assembly, 'configuration': configuration,
                              'item_number': row['item_no'], 'part_id': part, 'quantity': quantity,
                              'candidate_models': matches, 'status': status})
    unresolved_rows = sum(row['status'] != 'name_match_pending_confirmation' for row in bom_check)
    if bom_check:
        issue('BOM 名称初步对账结果待复核', rows=len(bom_check), unresolved_rows=unresolved_rows)
    if any(item['category'] == 'unclassified' for item in items):
        issue('未确认工序的文件集中放在待分类目录')
    issue('没有签认的整单零件与数量基准，整单齐套待复核')
    return {'schema_version': 1, 'order': order.strip(), 'revision': revision.strip(),
            'status': 'review_required', 'production_approved': False, 'items': items,
            'provenance': provenance, 'issues': issues, 'bom_check': bom_check,
            'counts': {'files': len(items), 'issues': len(issues),
                       'bom_rows': len(bom_check), 'bom_rows_unresolved': unresolved_rows}}
