# -*- coding: utf-8 -*-
"""独立 SolidWorks 租约子进程执行器：避免单次 GUI 会话连续启动实机 CAD 时触发 SessionOwnershipError。"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

_RESULT_PREFIX = 'ISOLATED_CAD_WORKER_RESULT '


def _dispatch_action(action: str, payload: dict[str, Any]) -> Any:
    if action == 'inspect_order':
        from order_preflight import inspect_order

        return inspect_order(
            payload['directory'],
            payload.get('converted_directory'),
            check_native=bool(payload.get('check_native', True)),
            standard_directory=payload.get('standard_directory'),
            sw_exe=payload.get('sw_exe'),
        )
    if action == 'run_order_relink':
        from order_relink import run_order_relink

        return run_order_relink(
            payload['plan'],
            payload['directory'],
            payload['sw_exe'],
            approved_sha256=payload['approved_sha256'],
        )
    if action == 'assembly_diagnostics':
        from assembly_reconstruction_diagnostics import run_assembly_reconstruction_diagnostics

        return run_assembly_reconstruction_diagnostics(
            payload['asm_path'],
            sw_exe=payload.get('sw_exe'),
            out_dir=payload.get('out_dir'),
            reuse_existing=bool(payload.get('reuse_existing', False)),
        )
    if action == 'assembly_interference':
        from assembly_interference_preflight import run_assembly_interference_preflight

        return run_assembly_interference_preflight(
            payload['asm_path'],
            sw_exe=payload.get('sw_exe'),
            out_dir=payload.get('out_dir'),
            min_clearance_mm=float(payload.get('min_clearance_mm', 0.5)),
            reuse_existing=bool(payload.get('reuse_existing', False)),
        )
    if action == 'inspect_assembly_master':
        from assembly_mapping_binder import inspect_assembly_master_readonly

        return inspect_assembly_master_readonly(
            payload['assembly_path'],
            sw_exe=payload.get('sw_exe'),
            max_component_docs=int(payload.get('max_component_docs', 250)),
            reuse_existing=bool(payload.get('reuse_existing', True)),
        )
    if action == 'convert_order_dwgs':
        from dwg_converter import convert_order_dwgs_to_dxf

        return convert_order_dwgs_to_dxf(
            payload['order_dir'],
            payload['out_dir'],
            sw_exe=payload.get('sw_exe'),
            reuse_existing=bool(payload.get('reuse_existing', True)),
            max_files=int(payload.get('max_files', 200)),
        )
    if action == 'clone_order_master':
        from order_master_clone import clone_order_from_master

        return clone_order_from_master(
            payload['master_dir'],
            payload['destination_dir'],
            order_prefix=str(payload.get('order_prefix') or ''),
            sw_exe=payload.get('sw_exe'),
            dry_run=bool(payload.get('dry_run', False)),
        )
    if action == 'extract_assembly_holes':
        from assembly_hole_extractor import extract_assembly_holes_and_clearances

        return extract_assembly_holes_and_clearances(
            payload.get('asm_path'),
            sw_exe=payload.get('sw_exe'),
            max_components=int(payload.get('max_components', 80)),
            reuse_existing=bool(payload.get('reuse_existing', True)),
            offline_fixture=payload.get('offline_fixture'),
        )
    raise ValueError(f'未知的隔离 CAD 执行动作：{action}')


def call_isolated_cad_worker(action: str, *, timeout: float | None = 660.0, **kwargs: Any) -> Any:
    """在全新的受控子进程中运行单次实机 SolidWorks 任务，结束后自然释放 OS 锁与进程租约。"""
    from runtime_env_selector import resolve_cli_python

    exe = resolve_cli_python(sys.executable)
    worker_script = Path(__file__).resolve()
    root_dir = worker_script.parents[1]
    completed = subprocess.run(
        [exe, '-X', 'utf8', str(worker_script), str(action)],
        cwd=str(root_dir),
        input=json.dumps(kwargs, ensure_ascii=False, default=str),
        encoding='utf-8',
        errors='replace',
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith(_RESULT_PREFIX):
            response = json.loads(line.removeprefix(_RESULT_PREFIX))
            if 'error' in response:
                raise RuntimeError(response['error'])
            return response['result']
    detail = (completed.stderr or completed.stdout or '').strip()
    raise RuntimeError(detail or f'隔离 CAD 子进程异常结束（退出码 {completed.returncode}）')


if __name__ == '__main__':
    root = Path(__file__).resolve().parents[1]
    for p in (str(root / 'src'), str(root)):
        if p not in sys.path:
            sys.path.insert(0, p)
    try:
        from app_logging import configure_utf8_streams

        configure_utf8_streams()
        act = sys.argv[1]
        raw_payload = json.load(sys.stdin)
        if not isinstance(raw_payload, dict):
            raise ValueError('隔离 CAD 子进程输入必须是 JSON 对象')
        resp: dict[str, Any] = {'result': _dispatch_action(act, raw_payload)}
    except Exception as exc:
        resp = {'error': f'{type(exc).__name__}: {exc}' if str(exc) else type(exc).__name__}
    print(_RESULT_PREFIX + json.dumps(resp, ensure_ascii=False, default=str), flush=True)
