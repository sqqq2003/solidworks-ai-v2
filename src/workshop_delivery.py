"""Build a reviewable workshop package from explicitly selected deliverables."""
from hashlib import sha256
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

from cad_checkpoint import digest_file
from drawing_review import atomic_json

FOLDERS = {
    'sheet': '01-钣金下料',
    'tube': '02-方管锯切',
    'turned': '03-车件加工',
    'weldment': '04-焊接',
    'assembly': '05-总装',
    'unclassified': '06-待分类',
}
ROLES = {
    'cutting': {'.dxf'}, 'bend_reference': {'.dxf'},
    'drawing': {'.pdf', '.slddrw', '.dxf'}, 'bom': {'.csv', '.xlsx'},
    'cut_list': {'.csv', '.xlsx', '.pdf'}, 'notes': {'.pdf', '.txt'},
    'model': {'.sldprt', '.sldasm'},
}


def build_workshop_package(manifest, source_root, destination):
    """Copy pinned files to a fresh directory and keep incomplete inputs visible."""
    if not isinstance(manifest, dict) or manifest.get('schema_version') != 1:
        raise ValueError('需要版本 1 的车间交付清单')
    order = manifest.get('order')
    revision = manifest.get('revision')
    items = manifest.get('items')
    if not all(isinstance(x, str) and x.strip() for x in (order, revision)):
        raise ValueError('请填写订单编号和版次')
    if not isinstance(items, list) or not items:
        raise ValueError('交付清单缺少 items')
    if not str(source_root).strip() or not str(destination).strip():
        raise ValueError('请选择来源目录和新交付目录')
    root = Path(source_root).expanduser().resolve(strict=True)
    output = Path(destination).expanduser().resolve()
    if not root.is_dir() or output.exists() or not output.parent.is_dir():
        raise ValueError('请选择已有来源目录和一个新的交付目录')

    provenance = manifest.get('provenance', [])
    for record in provenance:
        file = (root / record['path']).resolve(strict=True)
        if not file.is_relative_to(root) or not file.is_file() or digest_file(file) != record['sha256']:
            raise ValueError(f"来源回执已变化：{record['path']}")
    entries, issues, targets, cutting_roles = [], list(manifest.get('issues', [])), set(), {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('交付文件条目必须是对象')
        category, role = item.get('category'), item.get('role')
        if category not in FOLDERS or role not in ROLES:
            raise ValueError('交付件缺少有效工序或文件用途')
        part_id = item.get('part_id')
        if not isinstance(part_id, str) or not part_id.strip():
            raise ValueError('每个交付文件必须关联一个零件或装配编号')
        raw_path = item.get('path')
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError('交付文件缺少相对路径')
        relative = Path(raw_path)
        if relative.is_absolute() or relative.drive:
            raise ValueError('交付文件路径须相对于来源目录')
        source = (root / relative).resolve(strict=True)
        if not source.is_relative_to(root) or not source.is_file() or not source.stat().st_size:
            raise ValueError(f'交付文件不在来源目录内或为空：{relative}')
        if source.suffix.casefold() not in ROLES[role]:
            raise ValueError(f'交付文件格式与用途不一致：{relative}')
        file_digest = digest_file(source)
        if file_digest != item.get('sha256'):
            raise ValueError(f'交付文件已变化：{relative}')
        filename = source.name if source.suffix.casefold() in {'.sldprt', '.sldasm', '.slddrw'} else f'{role}-{source.name}'
        target_dir = Path(FOLDERS[category])
        if provenance:
            # Sheet exports and drawing batches commonly reuse fixed filenames.
            group = item.get('model_identity') or item['path']
            group_key = sha256(group.encode('utf-8')).hexdigest()[:16]
            target_dir /= group_key
            if role in {'drawing', 'bom'} and item.get('configuration'):
                cfg_key = sha256(item['configuration'].encode('utf-8')).hexdigest()[:16]
                target_dir /= cfg_key
        target = target_dir / filename
        if filename == source.name and source.suffix.casefold() in {'.sldasm', '.slddrw'}:
            issue = {'part_id': part_id, 'missing': 'native_reference_check'}
            if issue not in issues:
                issues.append(issue)
        if str(target).casefold() in targets:
            raise ValueError(f'交付目录存在重名：{target}')
        targets.add(str(target).casefold())
        entries.append((source, target, {**item, 'package_path': target.as_posix()}))
        if category == 'sheet' and role in {'cutting', 'bend_reference'}:
            cutting_roles.setdefault(part_id, set()).add(role)
        if category in {'sheet', 'tube', 'turned'} and role in {'cutting', 'cut_list', 'drawing'}:
            for field in ('drawing_number', 'material', 'tolerance'):
                if not isinstance(item.get(field), str) or not item[field].strip():
                    issue = {'part_id': part_id, 'missing': field}
                    if issue not in issues:
                        issues.append(issue)
    for part_id, roles in cutting_roles.items():
        if 'bend_reference' in roles and 'cutting' not in roles:
            issues.append({'part_id': part_id, 'missing': 'cutting'})

    report = {'schema_version': 1, 'order': order.strip(), 'revision': revision.strip(),
              'status': 'review_required', 'production_approved': False, 'issues': issues,
              'items': [row for _, _, row in entries], 'provenance': provenance,
              'bom_check': manifest.get('bom_check', []),
              'counts': {**manifest.get('counts', {}), 'files': len(entries), 'issues': len(issues)}}
    with TemporaryDirectory(prefix='.workshop-', dir=output.parent) as staging_dir:
        staging = Path(staging_dir) / 'package'
        staging.mkdir()
        for source, target, record in entries:
            copied = staging / target
            copied.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, copied)
            if digest_file(copied) != record['sha256'] or digest_file(source) != record['sha256']:
                raise RuntimeError(f'交付文件复制期间发生变化：{source.name}')
        atomic_json(staging / '车间交付清单.json', report, exclusive=True)
        lines = [f"订单 {report['order']} · 版次 {report['revision']}", '车间交付待复核', '']
        for _, _, record in entries:
            lines.append(f"{record['part_id']}  {record['package_path']}")
        if issues:
            lines.extend(['', '待补充'])
            lines.extend(f"{row.get('part_id') or row.get('path') or ''}  {row.get('missing') or row.get('code')}"
                         for row in issues)
        folder_counts: dict[str, int] = {}
        for _, target, _ in entries:
            top_folder = target.parts[0] if target.parts else ''
            folder_counts[top_folder] = folder_counts.get(top_folder, 0) + 1
        lines.extend(['', '工序目录归档汇总'])
        for folder_name, cnt in sorted(folder_counts.items()):
            lines.append(f'{folder_name}  {cnt} 份文件')
        (staging / '车间交付说明.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8-sig')
        # Reserve the operator-selected name so a concurrent job cannot replace it.
        output.mkdir(exist_ok=False)
        index_name = '车间交付清单.json'
        for item in staging.iterdir():
            if item.name != index_name:
                item.rename(output / item.name)
        (staging / index_name).rename(output / index_name)
    return {**report, 'report_directory': str(output)}
