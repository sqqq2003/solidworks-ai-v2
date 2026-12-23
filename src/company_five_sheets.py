"""Read-only, role-by-role comparison of a company DXF set and selected order drawings."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import math
from pathlib import Path, PureWindowsPath
import re
from tempfile import TemporaryDirectory

import ezdxf

from cad_checkpoint import digest_file

SHEETS = ('钣金图', '方管图', '明细图', '总图', '三视图')
ROLE = re.compile(r'(?:^|[_\s-])(' + '|'.join(SHEETS) + r')(?:_latest|_\d{8}_\d{6})?$', re.I)
HEADERS = ('序号', '名称', '规格', '数量', '备注', '图号', '制图', '审核', '材料')
NUMBER = re.compile(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)')
GEOMETRY = {'LINE', 'LWPOLYLINE', 'POLYLINE', 'ARC', 'CIRCLE', 'SPLINE', 'ELLIPSE',
            'INSERT', 'SOLID', '3DSOLID', 'FACE3D', '3DFACE', 'HATCH', 'MESH'}
SCOPE = '核对选定的 DXF 文件、模型空间图元与文字。图块内部、图纸空间标注、视图比例、总装配置与 BOM 数量仍须工程复核。'


def _role(path):
    match = ROLE.search(path.stem)
    return match.group(1) if match and path.suffix.lower() == '.dxf' else None


def _inventory(selection):
    files = {role: [] for role in SHEETS}
    if isinstance(selection, (str, Path)):
        root = Path(selection).resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f'请选择五图所在目录：{root}')
        manifest = root / 'last_run.json'
        if manifest.is_file():
            # The legacy generator keeps differently edited "latest" files alongside the run.
            # Only take recorded run filenames, inside the explicitly selected directory.
            data = json.loads(manifest.read_text(encoding='utf-8-sig'))
            rows = data.get('sheets') if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise ValueError(f'运行清单无法识别，可手选 DXF：{manifest}')
            for row in rows:
                if not isinstance(row, dict) or row.get('name') not in SHEETS or not isinstance(row.get('dxf'), str):
                    raise ValueError(f'运行清单条目无效，可手选 DXF：{manifest}')
                path = root / PureWindowsPath(row['dxf']).name
                if _role(path) != row['name'] or not path.resolve().is_relative_to(root):
                    raise ValueError(f'运行清单图名与角色不符，可手选 DXF：{path}')
                files[row['name']].append(path)
            return files, f'运行清单所列版本 {manifest}'
        paths = [p for p in root.iterdir() if p.is_file()]
        for role in SHEETS:
            folder = root / role
            if folder.is_dir() and folder.resolve().is_relative_to(root):
                paths.extend(p for p in folder.iterdir() if p.is_file())
        paths = [p for p in paths if p.resolve().is_relative_to(root)]
        label = f'所选目录 {root}'
    else:
        paths = [Path(p) for p in selection]
        if not paths or any(_role(p) is None for p in paths):
            raise ValueError('请选用带钣金图、方管图、明细图、总图或三视图名称的 DXF。')
        label = '手动选择的 DXF'
    for path in sorted(paths):
        role = _role(path)
        if role:
            files[role].append(path.resolve())
    return files, label


def _inspect(path):
    if path.stat().st_size > 50 * 1024 * 1024:
        raise ValueError('文件超过 50 MB')
    digest = digest_file(path)
    doc = ezdxf.readfile(path)
    model = doc.modelspace()
    if len(model) > 250_000:
        raise ValueError('模型空间超过 25 万个实体')
    types, layers, texts = Counter(), Counter(), Counter()
    dimensions = []
    for entity in model:
        kind = entity.dxftype()
        types[kind] += 1
        layers[entity.dxf.layer] += 1
        if kind in {'TEXT', 'MTEXT', 'ATTRIB'}:
            value = entity.plain_text() if kind == 'MTEXT' else entity.dxf.text
            value = ' '.join(value.split())
            if value:
                texts[value] += 1
        elif kind == 'DIMENSION' and entity.dimtype in {0, 1, 3, 4}:
            value = (entity.dxf.get('text') or '').strip()
            if NUMBER.fullmatch(value):
                measured = float(entity.get_measurement())
                factor = float(entity.override().get('dimlfac', 1.0))
                if not (math.isfinite(measured) and math.isfinite(factor) and math.isfinite(float(value))):
                    raise ValueError(f'尺寸 {entity.dxf.handle} 含无效数值')
                # A negative DIMLFAC applies only to paper space.
                expected = measured * (factor if factor > 0 else 1.0)
                if abs(float(value) - expected) > 0.05:
                    dimensions.append({'handle': entity.dxf.handle, 'layer': entity.dxf.layer, 'text': value,
                                       'geometry': measured, 'dimlfac': factor, 'scaled_geometry': expected})
    if digest_file(path) != digest:
        raise ValueError(f'读取期间文件已改变：{path}')
    return {'path': str(path), 'sha256': digest, 'units': int(doc.units), 'entity_types': dict(types),
            'geometry_count': sum(types[t] for t in GEOMETRY), 'layers': dict(layers),
            'paper_layouts': [layout.name for layout in doc.layouts if layout.name.lower() != 'model'],
            'texts': dict(texts), 'dimension_differences': dimensions}


def _read_side(paths, label, row):
    if len(paths) != 1:
        row['errors'].append(f'{label}缺图' if not paths else f'{label}有 {len(paths)} 个版本，请用「选文件」指定')
        return None
    path = paths[0]
    try:
        result = _inspect(path)
        if not result['geometry_count']:
            row['errors'].append(f'{label}模型空间无可识别图形')
        receipt = path.parent / 'receipt.json'
        result['receipt_status'] = '无逐张回执'
        if receipt.is_file() and path.parent.name == row['sheet']:
            # The company preview layout uses one role directory and one receipt per sheet.
            digest = digest_file(receipt)
            receipt_data = json.loads(receipt.read_text(encoding='utf-8-sig'))
            if digest_file(receipt) != digest:
                raise ValueError('回执读取期间已变化')
            hashes = receipt_data.get('sha256') if isinstance(receipt_data, dict) else None
            pinned = hashes.get('dxf') if isinstance(hashes, dict) else None
            result.update(receipt_path=str(receipt), receipt_sha256=digest,
                          receipt_status='哈希一致' if pinned == result['sha256'] else '哈希不符')
            if result['receipt_status'] != '哈希一致':
                row['errors'].append(f'{label}与逐张回执的 DXF 哈希不符')
        return result
    except Exception as exc:
        row['errors'].append(f'{label}无法核对 {path.name}：{exc}')
        return None


def compare_five_sheets(reference, order):
    references, ref_label = _inventory(reference)
    orders, order_label = _inventory(order)
    rows = []
    for sheet in SHEETS:
        row = {'sheet': sheet, 'errors': [], 'notes': []}
        rows.append(row)
        sample = row['reference'] = _read_side(references[sheet], '样图', row)
        current = row['order'] = _read_side(orders[sheet], '订单图', row)
        if not sample or not current:
            continue
        if current['units'] != sample['units'] or not current['units']:
            row['notes'].append(f"单位需复核（样图 {sample['units']} / 订单图 {current['units']}，4 为毫米）")
        missing_layers = sorted(sample['layers'].keys() - current['layers'].keys())
        if missing_layers:
            row['notes'].append('缺少样图图层 ' + '、'.join(missing_layers))
        sample_text, order_text = Counter(sample['texts']), Counter(current['texts'])
        row['removed_text'] = dict(sample_text - order_text)
        row['added_text'] = dict(order_text - sample_text)
        if row['removed_text'] or row['added_text']:
            row['notes'].append(f'文字减少 {sum(row["removed_text"].values())} 处，新增 {sum(row["added_text"].values())} 处')
        missing_headers = [h for h in HEADERS if h in sample_text and h not in order_text]
        if missing_headers:
            row['notes'].append('未找到样图栏名 ' + '、'.join(missing_headers))
        if sample['entity_types'].get('DIMENSION', 0) > current['entity_types'].get('DIMENSION', 0):
            row['notes'].append('尺寸标注数量少于样图')
        if current['dimension_differences']:
            row['notes'].append(f'{len(current["dimension_differences"])} 处数字标注与按标注比例换算的几何值相差超过 0.05 图纸单位')
    reference_hashes = {r['reference']['sha256'] for r in rows if r['reference']}
    for side, name in [('reference', '样图'), ('order', '订单图')]:
        hashes = Counter(r[side]['sha256'] for r in rows if r[side])
        for row in rows:
            item = row[side]
            if item and hashes[item['sha256']] > 1:
                row['errors'].append(f'{name}与另一图种的文件内容相同')
            if item and side == 'order' and item['sha256'] in reference_hashes:
                row['errors'].append('与所选公司样图文件内容相同，请确认订单来源')
    return {'schema_version': 1, 'scope': SCOPE, 'compared_at': datetime.now().astimezone().isoformat(),
            'reference_selection': ref_label, 'order_selection': order_label, 'sheets': rows,
            'include_order_drawings': all(not row['errors'] for row in rows),
            'assembly_binding': 'unverified', 'production_approved': False}


def export_comparison(report, parent, order_id, revision):
    """Publish a new directory with a readable summary, detailed evidence and eligible DXFs."""
    import shutil
    from uuid import uuid4

    if not order_id.strip() or not revision.strip():
        raise ValueError('请填写订单编号和版次')
    parent = Path(parent).resolve(strict=True)
    if not parent.is_dir():
        raise ValueError('请选择保存资料的父目录')
    tag = uuid4().hex[:8]
    output = parent / f'五图核对资料-待审-{tag}'
    with TemporaryDirectory(dir=parent) as stage:
        work = Path(stage) / '资料'
        work.mkdir()
        include = report['include_order_drawings']
        if include:
            (work / '订单图-待审').mkdir()
        lines = [
            f'订单 {order_id}　版次 {revision}',
            '工程状态：待审。总装关联尚未验证。', report['scope'],
            '包内有本次选择的五张订单 DXF。' if include else '存在阻断项，包内仅含核对报告。',
            report['reference_selection'], report['order_selection'], '',
        ]
        for row in report['sheets']:
            for side in ('reference', 'order'):
                item = row[side]
                if not item:
                    continue
                path = Path(item['path'])
                if digest_file(path) != item['sha256']:
                    raise ValueError(f'图纸已变化，请重新核对：{path}')
                if item.get('receipt_path') and digest_file(Path(item['receipt_path'])) != item['receipt_sha256']:
                    raise ValueError(f'回执已变化，请重新核对：{item["receipt_path"]}')
                if include and side == 'order':
                    copy = work / '订单图-待审' / (row['sheet'] + '.dxf')
                    shutil.copyfile(path, copy)
                    if digest_file(copy) != item['sha256']:
                        raise ValueError(f'复制期间图纸已变化：{path}')
            lines.append(row['sheet'] + '　' + '；'.join(row['errors'] + row['notes'] or ['已完成文件核对']))
            for side, label in [('reference', '样图'), ('order', '订单图')]:
                if row[side]:
                    lines.append(f'  {label}　{row[side]["path"]}　{row[side]["receipt_status"]}')
        (work / '核对摘要.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8-sig')
        evidence = dict(report, order_id=order_id, revision=revision)
        (work / '核对明细.json').write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding='utf-8')
        work.rename(output)
    return output
