"""Collect workshop inputs from explicitly selected reports and source files."""
import csv
from hashlib import sha256
from pathlib import Path

from batch_drawing_export import parse_bom_quantities
from cad_checkpoint import digest_file
from project_delivery import read_json

SHEET_ROLES = {'下料.DXF': 'cutting', '折弯参考.DXF': 'bend_reference',
               '尺寸与工艺说明.txt': 'notes'}
DRAWING_ROLES = {'slddrw': 'drawing', 'pdf': 'drawing', 'bom_csv': 'bom'}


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
        if not isinstance(data, dict) or data.get('schema_version') != 1:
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
