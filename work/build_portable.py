"""Build a local Windows x64 Python/Tk/COM portable bundle, excluding customer data."""
import argparse
import hashlib
import json
import os
import shutil
import site
import struct
import sys
from pathlib import Path

_EXCLUDED_DIRS = frozenset({
    '.git', '.github', '.pytest_cache', '__pycache__',
    'runtime', 'out', 'results', 'reports', 'delivery', 'offline_verify',
    'tests', 'v', '.venv', 'venv', 'node_modules',
})
_ALLOWED_EXTS = frozenset({
    '.py', '.pyw', '.json', '.md', '.txt', '.cmd', '.ps1', '.bat', '.ini', '.qss',
})
_CAD_BLOCKED_EXTS = frozenset({
    '.sldprt', '.sldasm', '.slddrw', '.step', '.stp', '.iges', '.igs', '.stl', '.dwg', '.dxf', '.bak',
})


def imports(path):
    """Read PE import names without executing a binary."""
    data = path.read_bytes()
    if data[:2] != b'MZ':
        return []
    pe = struct.unpack_from('<I', data, 60)[0]
    if data[pe:pe + 4] != b'PE\0\0':
        return []
    sections = struct.unpack_from('<H', data, pe + 6)[0]
    opt_size = struct.unpack_from('<H', data, pe + 20)[0]
    opt = pe + 24
    directory = opt + (112 if struct.unpack_from('<H', data, opt)[0] == 0x20B else 96)
    rva, size = struct.unpack_from('<II', data, directory + 8)
    if not rva:
        return []
    table = []
    for i in range(sections):
        start = opt + opt_size + i * 40
        virtual_size, address, raw_size, offset = struct.unpack_from('<IIII', data, start + 8)
        table.append((address, max(virtual_size, raw_size), offset))

    def file_offset(address):
        for base, length, offset in table:
            if base <= address < base + length:
                return offset + address - base
        raise ValueError('unmapped PE RVA')

    result = []
    cursor = file_offset(rva)
    while any(data[cursor:cursor + 20]):
        name = struct.unpack_from('<I', data, cursor + 12)[0]
        start = file_offset(name)
        end = data.index(b'\0', start)
        result.append(data[start:end].decode('ascii'))
        cursor += 20
    return result


def _detect_tcl_tk_layout(base: Path) -> dict:
    """Detect whether host Python uses embedded zipfs Tk, Conda Library/lib, or CPython tcl/."""
    def _scan_dir(folder: Path, layout_name: str, target_rel: str) -> dict | None:
        if not folder.is_dir():
            return None
        tcl_sub = ''
        tk_sub = ''
        copy_subs = []
        for d in sorted(folder.iterdir()):
            if not d.is_dir():
                continue
            low = d.name.lower()
            if low.startswith(('tcl', 'tk', 'dde', 'registry')):
                copy_subs.append(d.name)
            if low.startswith('tcl') and (d / 'init.tcl').is_file():
                tcl_sub = d.name
            elif low.startswith('tk') and (d / 'tk.tcl').is_file():
                tk_sub = d.name
        if tk_sub or tcl_sub:
            return {
                'layout': layout_name,
                'source_dir': str(folder),
                'target_rel': target_rel,
                'tcl_subdir': tcl_sub,
                'tk_subdir': tk_sub,
                'copy_subdirs': copy_subs,
            }
        return None

    return (
        _scan_dir(base / 'Library' / 'lib', 'conda_library_lib', 'Library/lib')
        or _scan_dir(base / 'tcl', 'cpython_tcl_dir', 'tcl')
        or {
            'layout': 'zipfs_embedded',
            'source_dir': '',
            'target_rel': '',
            'tcl_subdir': '',
            'tk_subdir': '',
            'copy_subdirs': [],
        }
    )


def _collect_working_sources(repo: Path) -> dict[str, bytes]:
    sources: dict[str, bytes] = {}
    for dirpath, dirnames, filenames in os.walk(repo):
        dirnames[:] = sorted(d for d in dirnames if d not in _EXCLUDED_DIRS and not d.startswith('.'))
        cur = Path(dirpath)
        for fname in sorted(filenames):
            p = cur / fname
            if p.is_symlink():
                continue
            ext = p.suffix.lower()
            if ext in _CAD_BLOCKED_EXTS or ext not in _ALLOWED_EXTS:
                continue
            rel = p.relative_to(repo).as_posix()
            sources[rel] = p.read_bytes()
    return sources


def build(output: str | Path | None = None, *, allow_dirty: bool = False, dry_run: bool = False):
    repo = Path(__file__).resolve().parents[1]
    base = Path(sys.base_prefix)
    if sys.platform != 'win32':
        raise RuntimeError('Windows runtime packaging requires Windows; use work/delivery.py candidate on cloud')

    import subprocess

    revision = 'working-tree'
    try:
        revision = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE).decode().strip()
    except Exception:
        pass

    if allow_dirty:
        sources = _collect_working_sources(repo)
    else:
        if subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=repo, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE).strip():
            raise ValueError('commit tracked source changes before portable packaging (or pass --allow-dirty)')
        from prepare_test_handoff import committed_sources

        revision, sources = committed_sources(repo, revision)

    blocked_found = [k for k in sources if Path(k).suffix.lower() in {'.sldprt', '.sldasm', '.slddrw'}]
    if blocked_found:
        raise ValueError(f'打包清单中禁止包含客户 CAD 模型：{blocked_found[:3]}')

    py_tag = f'python{sys.version_info.major}{sys.version_info.minor}'
    tcl_layout = _detect_tcl_tk_layout(base)

    if dry_run:
        return {
            'status': 'dry_run',
            'output': str(Path(output).resolve()) if output else '(dry-run)',
            'source_revision': revision,
            'allow_dirty': bool(allow_dirty),
            'python': sys.version,
            'py_tag': py_tag,
            'tk_layout': tcl_layout['layout'],
            'tcl_subdir': tcl_layout['tcl_subdir'],
            'tk_subdir': tcl_layout['tk_subdir'],
            'source_count': len(sources),
            'customer_cad_included': False,
            'solidworks_included': False,
        }

    if output is None:
        raise ValueError('正式构建便携包必须提供 --output <输出目录>')

    output_dir = Path(output).resolve()
    output_dir.mkdir(parents=True, exist_ok=False)
    runtime = output_dir / 'runtime'
    runtime.mkdir()
    app = output_dir / 'app'
    app.mkdir()

    ignored = shutil.ignore_patterns('__pycache__', '*.pyc', 'test', 'tests', 'idlelib', 'ensurepip', 'site-packages')
    shutil.copytree(base / 'Lib', runtime / 'Lib', ignore=ignored)
    shutil.copytree(base / 'DLLs', runtime / 'DLLs', ignore=shutil.ignore_patterns('*test*', '__pycache__'))
    for name in (
        'python.exe',
        'pythonw.exe',
        'python3.dll',
        f'{py_tag}.dll',
        f'{py_tag}t.dll',
        'vcruntime140.dll',
        'vcruntime140_1.dll',
        'vcruntime140_threads.dll',
        'LICENSE.txt',
    ):
        if (base / name).is_file():
            shutil.copy2(base / name, runtime / name)

    packages = Path(site.getsitepackages()[-1])
    shutil.copytree(packages, runtime / 'Lib/site-packages', ignore=shutil.ignore_patterns('__pycache__', '*.pyc', 'pip', 'pip-*.dist-info'))

    if tcl_layout['source_dir'] and tcl_layout['copy_subdirs']:
        src_tcl_root = Path(tcl_layout['source_dir'])
        dst_tcl_root = runtime / tcl_layout['target_rel']
        for name in tcl_layout['copy_subdirs']:
            if (src_tcl_root / name).exists():
                shutil.copytree(src_tcl_root / name, dst_tcl_root / name, ignore=shutil.ignore_patterns('__pycache__'))

    # Collect runtime dependencies of the shipped binaries, not all of Anaconda.
    lookup = {p.name.casefold(): p for folder in [base, base / 'DLLs', base / 'Library/bin'] for p in folder.glob('*.dll')}
    for name in ('msvcp140.dll', 'concrt140.dll'):
        path = Path('C:/Windows/System32') / name
        if path.is_file():
            lookup.setdefault(name, path)
    queue = [p for p in runtime.rglob('*') if p.suffix.lower() in ('.dll', '.pyd', '.exe')]
    done = set()
    native = []
    while queue:
        path = queue.pop()
        if path in done:
            continue
        done.add(path)
        for name in imports(path):
            source = lookup.get(name.casefold())
            if source is None:
                continue  # Windows OS DLL or a package-local library.
            target = runtime / 'DLLs' / source.name
            if not target.exists():
                shutil.copy2(source, target)
                queue.append(target)
                native.append(source.name)

    (runtime / f'{py_tag}._pth').write_text('Lib\nDLLs\nLib/site-packages\n../app\n../app/src\nimport site\n', encoding='utf-8')
    sitecustomize_lines = [
        'import os, sys',
        'from pathlib import Path',
        '_root = Path(sys.executable).resolve().parent',
        '_handles = []',
        "for _path in (_root / 'DLLs', _root / 'Lib/site-packages/pywin32_system32'):",
        '    if _path.is_dir():',
        '        _handles.append(os.add_dll_directory(str(_path)))',
    ]
    if tcl_layout['layout'] != 'zipfs_embedded' and tcl_layout['tcl_subdir'] and tcl_layout['tk_subdir']:
        rel_root = tcl_layout['target_rel']
        sitecustomize_lines.append(f"os.environ['TCL_LIBRARY'] = str(_root / '{rel_root}/{tcl_layout['tcl_subdir']}')")
        sitecustomize_lines.append(f"os.environ['TK_LIBRARY'] = str(_root / '{rel_root}/{tcl_layout['tk_subdir']}')")
    (runtime / 'Lib/sitecustomize.py').write_text('\n'.join(sitecustomize_lines) + '\n', encoding='utf-8')

    for relative, data in sources.items():
        target = app / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    examples = app / 'examples'
    examples.mkdir(exist_ok=True)
    import ezdxf

    document = ezdxf.new()
    document.units = 4
    document.modelspace().add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True)
    document.saveas(examples / 'synthetic-100x60.dxf')

    (output_dir / '启动工作台.cmd').write_bytes(
        b'@echo off\r\ncd /d "%~dp0"\r\nstart "" "%~dp0runtime\\pythonw.exe" -X utf8 "%~dp0app\\app.py"\r\n'
    )
    (output_dir / '运行环境检查.cmd').write_bytes(
        b'@echo off\r\ncd /d "%~dp0"\r\n"%~dp0runtime\\python.exe" -X utf8 "%~dp0app\\work\\portable_doctor.py"\r\npause\r\n'
    )
    (output_dir / 'build-info.json').write_text(
        json.dumps(
            {
                'source_revision': revision,
                'allow_dirty': bool(allow_dirty),
                'sw_live_acceptance': 'not_run',
                'python': sys.version,
                'py_tag': py_tag,
                'tk_layout': tcl_layout['layout'],
                'architecture': 'Windows x64',
                'runtime_origin': 'local verified Python/Tk/pywin32/comtypes environment',
                'bundled_additional_dlls': sorted(set(native)),
                'customer_cad_included': False,
                'solidworks_included': False,
                'host_runtime_paths_required': False,
                'source_files': [
                    {'path': str(p.relative_to(app)), 'sha256': hashlib.sha256(p.read_bytes()).hexdigest()}
                    for p in app.rglob('*')
                    if p.is_file()
                ],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding='utf-8',
    )
    return output_dir


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', required=False, default=None)
    parser.add_argument('--allow-dirty', action='store_true', help='允许打包当前工作区代码（自动剔除客户 CAD 与运行日志目录）')
    parser.add_argument('--dry-run', action='store_true', help='仅检测运行时布局与文件清单，不复制文件')
    args = parser.parse_args()
    res = build(args.output, allow_dirty=args.allow_dirty, dry_run=args.dry_run)
    if isinstance(res, dict):
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(res)
