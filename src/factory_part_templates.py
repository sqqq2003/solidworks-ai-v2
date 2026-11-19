"""Local, versioned baselines for repeatable original-part resizing."""
import hashlib
import os
from pathlib import Path

from cad_checkpoint import digest_file, json_bytes
from drawing_review import atomic_json
from project_delivery import read_json

POLICIES = ('保持两端局部位置', '孔组保持居中')


def templates_directory():
    return Path(os.environ.get('LOCALAPPDATA', Path.home())) / 'SolidWorksAI' / 'factory-part-templates'


def register_part_template(directory, *, name, revision, preview, dimension, policy):
    name, revision = name.strip(), revision.strip()
    if not name or not revision or len(name) > 120 or len(revision) > 40:
        raise ValueError('请填写模板名称和版次')
    if dimension not in preview['candidates'] or policy not in POLICIES:
        raise ValueError('请先预览并选择驱动尺寸和接口核对方式')
    source = Path(preview['source']).resolve(strict=True)
    if source.suffix.casefold() != '.sldprt' or digest_file(source) != preview['source_sha256']:
        raise ValueError('母版已变化，请重新预览')
    row = {
        'schema_version': 1, 'name': name, 'revision': revision, 'source': str(source),
        'source_sha256': preview['source_sha256'], 'configuration': preview['configuration'],
        'dimension': dimension, 'policy': policy,
    }
    stem = hashlib.sha256(json_bytes([name.casefold(), revision.casefold()])).hexdigest()
    row['record_sha256'] = hashlib.sha256(json_bytes(row)).hexdigest()
    atomic_json(Path(directory).resolve() / f'{stem}.json', row, exclusive=True)
    return row


def list_part_templates(directory):
    rows = []
    for path in Path(directory).glob('*.json'):
        try:
            row = read_json(path)
            checksum = row.pop('record_sha256')
            if row['schema_version'] != 1 or hashlib.sha256(json_bytes(row)).hexdigest() != checksum:
                continue
            rows.append(row)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(rows, key=lambda row: (row['name'].casefold(), row['revision'].casefold()))


def require_current_template(template):
    source = Path(template['source'])
    if not source.is_file() or digest_file(source) != template['source_sha256']:
        raise ValueError('模板原件已移动或修改。请读取当前原件并保存新版本。')
    return source
