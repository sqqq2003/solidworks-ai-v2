"""Verify an extracted test bundle before invoking its project code."""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def verify(root):
    root = Path(root).resolve()
    if root.is_file() and root.suffix.lower() == '.zip':
        raise ValueError(f"'{root.name}' 是一个 zip 压缩包，而非解压后的目录。请先解压到独立文件夹后再执行校验。")
    if not root.is_dir():
        zip_candidate = root.with_name(root.name + '.zip')
        if zip_candidate.is_file():
            raise ValueError(f"目录 '{root}' 不存在，但找到了同名压缩包 '{zip_candidate.name}'。请先解压该 zip 包后再执行校验。")
        raise FileNotFoundError(f"指定的校验目录不存在: {root}")
    handoff_file = root / 'HANDOFF.json'
    if not handoff_file.is_file():
        raise FileNotFoundError(f"目录 '{root}' 中未找到 HANDOFF.json。请确认是否为已解压的测试包根目录。")
    data = json.loads(handoff_file.read_text(encoding='utf-8'))
    if (not isinstance(data, dict)
            or type(data.get('schema_version')) is not int or data['schema_version'] != 1
            or not isinstance(data.get('files'), dict) or not data['files']
            or not isinstance(data.get('revision'), str) or not data['revision'].strip()):
        raise ValueError('invalid handoff manifest')
    if any(not isinstance(name, str) or not name
           or not isinstance(checksum, str)
           for name, checksum in data['files'].items()):
        raise ValueError('invalid handoff manifest')
    bad = []
    for name,checksum in data['files'].items():
        path = (root/name).resolve()
        if not path.is_relative_to(root) or not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            bad.append(name)
    return {'status':'verified' if not bad else 'failed','revision':data['revision'],'mismatches':bad,
            'note':'Integrity check is not native CAD acceptance.'}


def main():
    # Standalone verifier: do not import unverified project code to configure IO.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('folder', type=Path, help='已解压的测试包文件夹路径（包含 HANDOFF.json）')
    args = p.parse_args()
    try:
        report = verify(args.folder)
    except (OSError,ValueError,KeyError) as exc:
        report = {'status':'failed','error':str(exc)}
    print(json.dumps(report,ensure_ascii=False,indent=2))
    return 0 if report['status']=='verified' else 1


if __name__ == '__main__':
    raise SystemExit(main())
