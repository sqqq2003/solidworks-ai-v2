# -*- coding: utf-8 -*-
"""统一 Python / Tk / CAD COM 运行时环境探测、评分排序与修复指引。"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from typing import Any, Callable, Sequence

CORE_MODULES_COMMON: tuple[str, ...] = ('tkinter', 'ezdxf', 'PIL', 'numpy', 'pypdf')
CORE_MODULES_WIN32: tuple[str, ...] = ('pythoncom', 'win32com.client', 'comtypes')
OPTIONAL_MODULES: tuple[str, ...] = ('openpyxl', 'pdfplumber', 'matplotlib')

_PROBE_SCRIPT = r"""
import importlib.util, json, os, struct, sys
mods = {}
for m in ('tkinter','ezdxf','PIL','numpy','pypdf','openpyxl','pdfplumber','matplotlib','pythoncom','win32com.client','comtypes'):
    try:
        mods[m] = importlib.util.find_spec(m) is not None
    except Exception:
        mods[m] = False
tk_ok = False
tk_ver = ''
tcl_lib = ''
tk_lib = ''
tk_err = ''
if mods.get('tkinter'):
    try:
        import tkinter as tk
        r = tk.Tk()
        r.withdraw()
        r.update()
        tk_ver = str(tk.TkVersion)
        tcl_lib = str(r.tk.eval('set tcl_library'))
        tk_lib = str(r.tk.eval('set tk_library'))
        r.destroy()
        tk_ok = True
    except Exception as exc:
        tk_err = str(exc)
print(json.dumps({
    'executable': sys.executable,
    'version': sys.version.split()[0],
    'bits': struct.calcsize('P') * 8,
    'tk_ok': tk_ok,
    'tk_version': tk_ver,
    'tcl_library': tcl_lib,
    'tk_library': tk_lib,
    'tk_zipfs_embedded': ('zipfs:' in tk_lib.lower()) or ('zipfs:' in tcl_lib.lower()),
    'tk_error': tk_err,
    'modules': mods,
    'is_conda': ('conda' in sys.version.lower()) or os.path.exists(os.path.join(sys.base_prefix, 'conda-meta')),
}, ensure_ascii=False))
"""


def core_modules_for_platform(platform_name: str | None = None) -> tuple[str, ...]:
    plat = platform_name or sys.platform
    if plat == 'win32':
        return CORE_MODULES_COMMON + CORE_MODULES_WIN32
    return CORE_MODULES_COMMON


def build_install_guidance(
    missing_core: Sequence[str],
    missing_optional: Sequence[str],
    *,
    tk_error: str = '',
    python_exe: str | Path | None = None,
) -> list[str]:
    guidance: list[str] = []
    if tk_error:
        guidance.append(f'Tk 窗口初始化异常（{tk_error}）：请优先使用内嵌 zipfs Tk 的官方 Python（AppData\\Local\\Python）或便携运行时目录。')
    pip_pkgs: list[str] = []
    pkg_map = {
        'PIL': 'Pillow',
        'pypdf': 'pypdf',
        'ezdxf': 'ezdxf',
        'numpy': 'numpy',
        'openpyxl': 'openpyxl',
        'pdfplumber': 'pdfplumber',
        'matplotlib': 'matplotlib',
        'pythoncom': 'pywin32',
        'win32com.client': 'pywin32',
        'comtypes': 'comtypes',
    }
    for m in list(missing_core) + list(missing_optional):
        pkg = pkg_map.get(m)
        if pkg and pkg not in pip_pkgs:
            pip_pkgs.append(pkg)
    if missing_core:
        guidance.append(f'缺少必需核心依赖：{", ".join(missing_core)}。')
    if missing_optional:
        guidance.append(f'缺少可选增强依赖（Excel/PDF导出可用备用方案，建议补全）：{", ".join(missing_optional)}。')
    if pip_pkgs:
        cmd_prefix = f'"{python_exe}"' if python_exe else 'python'
        guidance.append(f'建议执行补全命令：{cmd_prefix} -m pip install {" ".join(pip_pkgs)}')
    return guidance


def score_runtime_info(info: dict[str, Any], *, is_bundled: bool = False) -> int:
    mods = info.get('modules') if isinstance(info.get('modules'), dict) else {}
    core = core_modules_for_platform()
    missing_core = [m for m in core if not mods.get(m)]
    missing_opt = [m for m in OPTIONAL_MODULES if not mods.get(m)]
    tk_ok = bool(info.get('tk_ok'))
    zipfs = bool(info.get('tk_zipfs_embedded'))
    is_conda = bool(info.get('is_conda'))

    score = 0
    if is_bundled:
        score += 50
    if tk_ok:
        score += 40
    else:
        score -= 200
    if zipfs:
        score += 30
    elif is_conda:
        score -= 10
    if int(info.get('bits') or 0) == 64:
        score += 10
    score += 10 * (len(core) - len(missing_core))
    score -= 50 * len(missing_core)
    score += 4 * (len(OPTIONAL_MODULES) - len(missing_opt))
    return score


def inspect_python_runtime(python_exe: str | Path, *, timeout_s: float = 8.0, repo_root: Path | None = None) -> dict[str, Any]:
    """Read-only probe of a Python interpreter's Tk stability, zipfs embedding, and dependencies."""
    exe = Path(python_exe).expanduser()
    is_bundled = False
    if repo_root is not None:
        try:
            is_bundled = exe.resolve().parent == (Path(repo_root).resolve() / 'runtime')
        except OSError:
            is_bundled = False
    if not exe.is_file():
        return {
            'executable': str(exe),
            'exists': False,
            'tk_ok': False,
            'modules': {},
            'missing_core': list(core_modules_for_platform()),
            'missing_optional': list(OPTIONAL_MODULES),
            'score': -999,
            'guidance': [f'未找到 Python 可执行文件：{exe}'],
        }

    try:
        proc = subprocess.run(
            [str(exe), '-X', 'utf8', '-c', _PROBE_SCRIPT],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=float(timeout_s),
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            raise RuntimeError((proc.stderr or proc.stdout or f'exit {proc.returncode}').strip())
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except Exception as exc:
        return {
            'executable': str(exe),
            'exists': True,
            'tk_ok': False,
            'modules': {},
            'missing_core': list(core_modules_for_platform()),
            'missing_optional': list(OPTIONAL_MODULES),
            'score': -900,
            'probe_error': str(exc),
            'guidance': [f'无法探测 Python 环境 {exe}：{exc}'],
        }

    mods = data.get('modules') if isinstance(data.get('modules'), dict) else {}
    missing_core = [m for m in core_modules_for_platform() if not mods.get(m)]
    missing_opt = [m for m in OPTIONAL_MODULES if not mods.get(m)]
    data['exists'] = True
    data['is_bundled'] = is_bundled
    data['missing_core'] = missing_core
    data['missing_optional'] = missing_opt
    data['score'] = score_runtime_info(data, is_bundled=is_bundled)
    data['guidance'] = build_install_guidance(
        missing_core,
        missing_opt,
        tk_error=str(data.get('tk_error') or ''),
        python_exe=exe,
    )
    return data


def discover_local_pythons(repo_root: str | Path | None = None, extra: Sequence[str | Path] = ()) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []

    def _add(p: str | Path | None) -> None:
        if not p:
            return
        cand = Path(p).expanduser()
        if not cand.is_file():
            return
        try:
            key = str(cand.resolve()).casefold()
        except OSError:
            key = str(cand).casefold()
        if key not in seen:
            seen.add(key)
            out.append(cand)

    if repo_root is not None:
        _add(Path(repo_root) / 'runtime' / 'python.exe')
    for e in extra:
        _add(e)
    _add(Path.home() / 'AppData' / 'Local' / 'Python' / 'bin' / 'python.exe')
    _add(Path.home() / 'AppData' / 'Local' / 'Python' / 'pythoncore-3.14-64' / 'python.exe')
    _add(sys.executable)
    _add(shutil.which('python'))
    _add(Path.home() / 'miniconda3' / 'python.exe')
    return out


def resolve_cli_python(executable: str | Path | None = None) -> str:
    """将 pythonw.exe 解析为同目录 python.exe，确保 CLI 子进程拥有正常标准输出流。"""
    exe = Path(str(executable or sys.executable)).expanduser()
    if exe.name.casefold() == 'pythonw.exe':
        cli_cand = exe.with_name('python.exe')
        if cli_cand.is_file():
            return str(cli_cand)
    return str(exe)


def subprocess_hidden_kwargs() -> dict[str, Any]:
    """返回子进程静默启动参数（禁止继承控制台 stdin，Windows 下隐藏黑框）。"""
    kw: dict[str, Any] = {'stdin': subprocess.DEVNULL}
    if sys.platform == 'win32':
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        if flags:
            kw['creationflags'] = flags
    return kw


def select_best_python_runtime(
    candidates: Sequence[str | Path] | None = None,
    *,
    repo_root: str | Path | None = None,
    probe_fn: Callable[[Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Select the highest-scoring stable Python runtime and emit guidance."""
    cand_paths = [Path(c) for c in candidates] if candidates is not None else discover_local_pythons(repo_root)
    evaluated: list[dict[str, Any]] = []
    for p in cand_paths:
        if probe_fn is not None:
            raw = dict(probe_fn(p))
            raw.setdefault('executable', str(p))
            raw.setdefault('exists', True)
            mods = raw.get('modules') if isinstance(raw.get('modules'), dict) else {}
            missing_core = raw.get('missing_core') or [m for m in core_modules_for_platform() if not mods.get(m)]
            missing_opt = raw.get('missing_optional') or [m for m in OPTIONAL_MODULES if not mods.get(m)]
            raw['missing_core'] = list(missing_core)
            raw['missing_optional'] = list(missing_opt)
            is_bundled = bool(raw.get('is_bundled')) or (
                repo_root is not None and p.parent == (Path(repo_root) / 'runtime')
            )
            if 'score' not in raw:
                raw['score'] = score_runtime_info(raw, is_bundled=is_bundled)
            if 'guidance' not in raw:
                raw['guidance'] = build_install_guidance(
                    raw['missing_core'],
                    raw['missing_optional'],
                    tk_error=str(raw.get('tk_error') or ''),
                )
            evaluated.append(raw)
        else:
            evaluated.append(inspect_python_runtime(p, repo_root=Path(repo_root) if repo_root else None))

    ranked = sorted(evaluated, key=lambda r: int(r.get('score') or -9999), reverse=True)
    selected = ranked[0] if ranked else None
    guidance = list(selected.get('guidance') or ()) if isinstance(selected, dict) else ['未发现可用 Python 运行时环境']
    return {
        'selected': selected,
        'candidates': ranked,
        'guidance': guidance,
    }
