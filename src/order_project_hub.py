# -*- coding: utf-8 -*-
"""以订单号为主线的持久化项目总档案（跨重启一键续接订单路径、BOM、红绿灯门禁与产出清单）。"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any

_UNSAFE_ORDER_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f\s]+')


def default_order_projects_dir() -> Path:
    base = os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA')
    root = Path(base) if base else Path.home()
    return root / 'SolidWorksAI' / 'order-projects'


def _project_file(order_id: str, projects_dir: str | Path | None = None) -> Path:
    clean = _UNSAFE_ORDER_RE.sub('_', str(order_id or '').strip()).strip('._-')
    if not clean:
        raise ValueError('订单编号 order_id 不能为空')
    base = Path(projects_dir).expanduser().resolve() if projects_dir is not None else default_order_projects_dir()
    return base / f'{clean}.json'


def save_order_project(
    order_id: str,
    state: dict[str, Any],
    *,
    projects_dir: str | Path | None = None,
) -> dict[str, Any]:
    """原子保存当前订单完整上下文快照，支持关闭软件后下次一键续做。"""
    oid = str(order_id or '').strip()
    if not oid:
        raise ValueError('订单编号 order_id 不能为空')
    if not isinstance(state, dict):
        raise ValueError('订单状态 state 必须是字典')

    fp = _project_file(oid, projects_dir)
    fp.parent.mkdir(parents=True, exist_ok=True)
    now_iso = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    payload = {
        'schema_version': 1,
        'kind': 'order_project_snapshot',
        'order_id': oid,
        'revision': str(state.get('revision') or 'R01').strip(),
        'machine_pack': str(state.get('machine_pack') or '').strip(),
        'order_dir': str(state.get('order_dir') or '').strip(),
        'target_models': [str(p) for p in (state.get('target_models') or ()) if str(p).strip()],
        'editable_bom': [dict(r) for r in (state.get('editable_bom') or ()) if isinstance(r, dict)],
        'delivery_output_dir': str(state.get('delivery_output_dir') or '').strip(),
        'gate_summary': dict(state.get('gate_summary') or {}) if isinstance(state.get('gate_summary'), dict) else {},
        'quote_summary': dict(state.get('quote_summary') or {}) if isinstance(state.get('quote_summary'), dict) else {},
        'artifacts': dict(state.get('artifacts') or {}) if isinstance(state.get('artifacts'), dict) else {},
        'notes': str(state.get('notes') or '').strip(),
        'updated_at': now_iso,
        'production_approved': False,
    }

    tmp = tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=str(fp.parent), prefix='ordproj-', suffix='.tmp', delete=False)
    try:
        json.dump(payload, tmp, ensure_ascii=False, indent=2)
        tmp.flush()
        os.fsync(tmp.fileno())
    finally:
        tmp.close()
    os.replace(tmp.name, fp)
    return {
        'saved': True,
        'order_id': oid,
        'project_file': str(fp),
        'updated_at': now_iso,
        'project': payload,
        'production_approved': False,
    }


def load_order_project(order_id: str, *, projects_dir: str | Path | None = None) -> dict[str, Any]:
    """按订单编号读取持久化项目档案。"""
    fp = _project_file(order_id, projects_dir)
    if not fp.is_file():
        raise FileNotFoundError(f'未找到订单档案 {order_id!r}（{fp}）')
    data = json.loads(fp.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError(f'订单档案损坏：{fp}')
    data['production_approved'] = False
    return {
        'found': True,
        'project_file': str(fp),
        'project': data,
        'production_approved': False,
    }


def list_order_projects(*, keyword: str = '', projects_dir: str | Path | None = None) -> dict[str, Any]:
    """列出本地所有保存的订单项目档案（按最后修改时间倒序排列）。"""
    base = Path(projects_dir).expanduser().resolve() if projects_dir is not None else default_order_projects_dir()
    projects: list[dict[str, Any]] = []
    kw = str(keyword or '').strip().casefold()
    if base.is_dir():
        for fp in base.glob('*.json'):
            try:
                data = json.loads(fp.read_text(encoding='utf-8-sig'))
                if not isinstance(data, dict) or data.get('kind') != 'order_project_snapshot':
                    continue
                if kw and kw not in json.dumps(data, ensure_ascii=False).casefold():
                    continue
                projects.append({
                    'order_id': str(data.get('order_id') or fp.stem),
                    'revision': str(data.get('revision') or ''),
                    'machine_pack': str(data.get('machine_pack') or ''),
                    'model_count': len(data.get('target_models') or ()),
                    'bom_count': len(data.get('editable_bom') or ()),
                    'updated_at': str(data.get('updated_at') or ''),
                    'delivery_output_dir': str(data.get('delivery_output_dir') or ''),
                    'project_file': str(fp),
                })
            except Exception:
                continue
    projects.sort(key=lambda x: x.get('updated_at', ''), reverse=True)
    return {
        'projects_dir': str(base),
        'count': len(projects),
        'projects': projects,
        'production_approved': False,
    }


def delete_order_project(order_id: str, *, projects_dir: str | Path | None = None) -> dict[str, Any]:
    """删除本地订单项目档案索引（不会删除磁盘上的任何 CAD 图纸输出目录）。"""
    fp = _project_file(order_id, projects_dir)
    existed = fp.is_file()
    if existed:
        fp.unlink()
    return {
        'deleted': existed,
        'order_id': order_id,
        'project_file': str(fp),
        'production_approved': False,
    }
