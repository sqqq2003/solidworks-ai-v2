"""Portable runtime self-check; no SolidWorks activation."""
import importlib
import json
import os
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]


def main() -> int:
    from app_logging import bootstrap
    from five_sheet_drawing import detect_default_template_dir
    from project_workbench import discover_installed_solidworks
    from runtime_env_selector import build_install_guidance

    journal = bootstrap(ROOT, 'portable-doctor')
    required_mods = [
        'tkinter', 'ezdxf', 'PIL', 'numpy', 'pypdf', 'desktop_ui',
        'dxf_preview_fast', 'job_checkpoint', 'sw_popup_watchdog',
        'app_logging', 'capability_registry',
    ]
    if sys.platform == 'win32':
        required_mods.extend(['pythoncom', 'win32com.client', 'comtypes'])
    optional_mods = ['openpyxl', 'pdfplumber', 'matplotlib']

    checks: dict[str, str] = {}
    for name in required_mods:
        try:
            importlib.import_module(name)
            checks[name] = 'ok'
        except Exception as error:
            checks[name] = str(error)

    optional_checks: dict[str, str] = {}
    for name in optional_mods:
        try:
            importlib.import_module(name)
            optional_checks[name] = 'ok'
        except Exception as error:
            optional_checks[name] = str(error)

    tk_diag: dict[str, object] = {
        'tk_version': '',
        'tcl_library': '',
        'tk_library': '',
        'tk_zipfs_embedded': False,
    }
    try:
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        root.update()
        tcl_lib = str(root.tk.eval('set tcl_library'))
        tk_lib = str(root.tk.eval('set tk_library'))
        tk_diag = {
            'tk_version': str(tk.TkVersion),
            'tcl_library': tcl_lib,
            'tk_library': tk_lib,
            'tk_zipfs_embedded': ('zipfs:' in tk_lib.lower()) or ('zipfs:' in tcl_lib.lower()),
        }
        root.destroy()
        checks['tk_window'] = 'ok'
    except Exception as error:
        checks['tk_window'] = str(error)

    runtime_dir = ROOT / 'runtime'
    runtime_dir.mkdir(parents=True, exist_ok=True)
    discovered_sw = discover_installed_solidworks()
    tpl_dir = detect_default_template_dir()
    bend_rules = ROOT / 'config' / 'factory_bend_rules.json'
    env_info = {
        'discovered_solidworks': discovered_sw,
        'chutu_template_dir': str(tpl_dir) if tpl_dir else '',
        'bend_rules_readable': bool(bend_rules.is_file()),
        'runtime_writable': bool(os.access(runtime_dir, os.W_OK)),
    }

    missing_core = [k for k, v in checks.items() if v != 'ok' and k != 'tk_window']
    missing_opt = [k for k, v in optional_checks.items() if v != 'ok']
    tk_err = '' if checks.get('tk_window') == 'ok' else str(checks.get('tk_window') or '')
    guidance = build_install_guidance(missing_core, missing_opt, tk_error=tk_err, python_exe=sys.executable)
    if not discovered_sw:
        guidance.append('未在常见路径发现 SLDWORKS.exe：离线模式与五图模板模式仍可用，如需实机导出请在「设置」中指定 SLDWORKS.exe。')
    if not tpl_dir:
        guidance.append('未检测到 D:\\工程\\出图自动化 模板目录：五张套图时请在页面中手动选择模板目录。')
    if not bend_rules.is_file():
        guidance.append('未检测到 config/factory_bend_rules.json：将使用内置默认安全边界，建议同步本厂折弯规则库。')

    status = 'pass' if all(v == 'ok' for v in checks.values()) else 'failed'
    report = {
        'python': sys.version,
        'executable': sys.executable,
        'bits': struct.calcsize('P') * 8,
        'checks': checks,
        'optional_checks': optional_checks,
        'tk_diagnostics': tk_diag,
        'environment': env_info,
        'guidance': guidance,
        'cad_executed': False,
        'status': status,
    }
    journal.record('doctor_completed', level='INFO' if status == 'pass' else 'ERROR', report=report)
    (runtime_dir / 'doctor-latest.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if status != 'pass':
        print('[提示] 环境自检发现缺项，请按上方 guidance 指引补齐后重试。', file=sys.stderr)
    return 0 if status == 'pass' else 1


if __name__ == '__main__':
    raise SystemExit(main())
