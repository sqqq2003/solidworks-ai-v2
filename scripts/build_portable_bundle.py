# -*- coding: utf-8 -*-
"""团队便携分发包打包器：导出干净的源码、配置、Skill、启动器与依赖清单，不含运行缓存与私人日志。"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import platform
import sys
from typing import Any
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / 'src') not in sys.path:
    sys.path.insert(0, str(ROOT / 'src'))

from cad_checkpoint import digest_file

_INCLUDE_DIRS: tuple[str, ...] = ('src', 'ui', 'config', 'skills', 'csharp-bridge')
_EXCLUDE_PARTS: frozenset[str] = frozenset({
    '__pycache__', '.git', '.pytest_cache', '.venv', 'runtime', 'node_modules', '_archive',
})


def collect_portable_bundle_files(repo_root: str | Path) -> list[Path]:
    """收集跨机器便携分发所需的全部源码、界面、规则配置与桌面脚本，剔除临时缓存和私有数据。"""
    root = Path(repo_root).expanduser().resolve(strict=True)
    collected: list[Path] = []
    seen: set[Path] = set()

    def _keep(p: Path) -> bool:
        if not p.is_file():
            return False
        if any(part in _EXCLUDE_PARTS for part in p.relative_to(root).parts):
            return False
        if p.suffix.casefold() in {'.pyc', '.pyo', '.log', '.tmp'}:
            return False
        return True

    for d_name in _INCLUDE_DIRS:
        sub = root / d_name
        if sub.is_dir():
            for fp in sorted(sub.rglob('*')):
                if _keep(fp) and fp not in seen:
                    seen.add(fp)
                    collected.append(fp)

    work_proj = root / 'work' / 'project.py'
    if work_proj.is_file() and work_proj not in seen:
        seen.add(work_proj)
        collected.append(work_proj)

    for top_f in sorted(root.iterdir()):
        if top_f.is_file() and (
            top_f.suffix.casefold() in {'.cmd', '.bat', '.ps1', '.txt', '.md', '.toml'}
            or top_f.name in {'desktop_workbench.py'}
        ):
            if top_f not in seen:
                seen.add(top_f)
                collected.append(top_f)

    return collected


def build_portable_bundle(
    repo_root: str | Path,
    out_zip_path: str | Path,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """打团队便携 zip 包，内附环境自检指南与一键部署说明，绝不篡改工作区源文件。"""
    root = Path(repo_root).expanduser().resolve(strict=True)
    zip_out = Path(out_zip_path).expanduser().resolve()
    files = collect_portable_bundle_files(root)
    rel_list = [fp.relative_to(root).as_posix() for fp in files]

    env_snapshot = {
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'python_version': platform.python_version(),
        'platform': platform.platform(),
        'file_count': len(files),
    }
    readme_txt = (
        '# SolidWorks AI 非标设计工作台 — 团队便携分发包\n\n'
        '## 新电脑 3 步快速启用\n'
        '1. 解压本压缩包到英文路径目录（例如 `D:\\Tools\\solidworks-ai-v2`）。\n'
        '2. 确保安装 Python 3.11+（推荐含 `openpyxl` 与 `pdfplumber`）：\n'
        '   `pip install -r requirements.txt`\n'
        '3. 双击 `运行环境检查.cmd` 验证全部绿色通过后，双击 `启动工作台.cmd` 即可使用（或运行 `修复桌面快捷方式.cmd` 生成桌面图标）。\n'
    )

    if dry_run:
        return {
            'schema_version': 1,
            'kind': 'portable_team_bundle',
            'dry_run': True,
            'repo_root': str(root),
            'zip_path': str(zip_out),
            'file_count': len(files),
            'sample_files': rel_list[:15],
            'production_approved': False,
        }

    zip_out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_out, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for fp, rel in zip(files, rel_list):
            zf.write(fp, arcname=f'solidworks-ai-v2/{rel}')
        zf.writestr('solidworks-ai-v2/PORTABLE_INSTALL_README.md', readme_txt)
        zf.writestr('solidworks-ai-v2/environment_snapshot.json', json.dumps(env_snapshot, ensure_ascii=False, indent=2))

    return {
        'schema_version': 1,
        'kind': 'portable_team_bundle',
        'dry_run': False,
        'repo_root': str(root),
        'zip_path': str(zip_out),
        'zip_sha256': digest_file(zip_out),
        'zip_size_kb': round(zip_out.stat().st_size / 1024.0, 1),
        'file_count': len(files),
        'production_approved': False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='打包 SolidWorks AI 团队便携分发包')
    parser.add_argument('--out', default=str(ROOT / 'runtime' / f"SolidWorksAI_便携包_{datetime.now().strftime('%Y%m%d_%H%M%S')}.zip"))
    parser.add_argument('--dry-run', action='store_true')
    ns = parser.parse_args(argv)
    rep = build_portable_bundle(ROOT, ns.out, dry_run=ns.dry_run)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
