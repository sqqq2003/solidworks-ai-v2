# -*- coding: utf-8 -*-
"""全局工作台上下文：一次探测与记忆本机 SolidWorks、标准件库、模板与跨页数据流转。

设计约束：
- 顶层禁止导入 tkinter 或 win32com，保证无界面/无 COM 环境可直接导入与单测。
- 所有路径偏好保存在 user_settings 的 ``workbench`` 键下，不覆盖既有 ``drawing`` / ``sheet`` 配置。
- 只接受真实存在的文件或目录，绝不虚构任何程序或模型路径。
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

THEME_PALETTES: dict[str, dict[str, str]] = {
    'light': {
        'BG': '#EFEFF4',
        'SURFACE': '#FFFFFF',
        'SURFACE2': '#F5F5F7',
        'SURFACE3': '#E5E5EA',
        'SURFACE_ELEVATED': '#FAFAFC',
        'STRIPE': '#F7F7FA',
        'SHADOW': '#DCDCE2',
        'LINE': '#E6E6EC',
        'LINE_STRONG': '#D1D1D6',
        'INK': '#1D1D1F',
        'INK2': '#6E6E73',
        'INK3': '#8E8E93',
        'ACCENT': '#007AFF',
        'ACCENT_SOFT': '#EBF4FF',
        'BTN_BG': '#3291FF',
        'BTN_INK': '#FEFFFF',
        'BTN_HOVER': '#1E80F5',
        'BTN_PRESSED': '#0A6CE0',
        'NAV': '#F4F4F9',
        'NAV_TRACK': '#E8E8EE',
        'NAV_ACTIVE': '#FDFDFF',
        'NAV_HOVER': '#ECECF2',
        'NAV_INK': '#5C5C63',
        'NAV_INK_ACTIVE': '#0066D6',
        'OK': '#248A3D',
        'OK_SOFT': '#E9F9EE',
        'WARN': '#B25000',
        'WARN_SOFT': '#FFF4E5',
        'WARN_BORDER': '#FF9500',
        'DANGER': '#D70015',
        'DANGER_SOFT': '#FFECEB',
        'DANGER_BORDER': '#FF3B30',
        'AI_BG': '#F6F6FB',
        'AI_CARD': '#FCFCFE',
        'AI_BORDER': '#DFDFE7',
        'AI_INK': '#1C1C1E',
        'AI_MUTED': '#636366',
        'CANVAS_BG': '#FFFFFE',
        'CANVAS_LINE': '#1D1D20',
    },
    'dark': {
        'BG': '#121214',
        'SURFACE': '#1C1C1E',
        'SURFACE2': '#252528',
        'SURFACE3': '#323236',
        'SURFACE_ELEVATED': '#28282C',
        'STRIPE': '#202023',
        'SHADOW': '#09090B',
        'LINE': '#2E2E32',
        'LINE_STRONG': '#3E3E44',
        'INK': '#F5F5F7',
        'INK2': '#A1A1A6',
        'INK3': '#86868B',
        'ACCENT': '#0A84FF',
        'ACCENT_SOFT': '#162B45',
        'BTN_BG': '#0A84FE',
        'BTN_INK': '#F7FAFF',
        'BTN_HOVER': '#2B96FF',
        'BTN_PRESSED': '#006EE6',
        'NAV': '#18181B',
        'NAV_TRACK': '#232327',
        'NAV_ACTIVE': '#333338',
        'NAV_HOVER': '#2A2A2F',
        'NAV_INK': '#98989D',
        'NAV_INK_ACTIVE': '#4DA3FF',
        'OK': '#30D158',
        'OK_SOFT': '#143320',
        'WARN': '#FF9F0A',
        'WARN_SOFT': '#362611',
        'WARN_BORDER': '#D48408',
        'DANGER': '#FF453A',
        'DANGER_SOFT': '#3B181A',
        'DANGER_BORDER': '#8E2424',
        'AI_BG': '#161619',
        'AI_CARD': '#222226',
        'AI_BORDER': '#35353B',
        'AI_INK': '#F2F2F7',
        'AI_MUTED': '#9A9AA0',
        'CANVAS_BG': '#1B1B1E',
        'CANVAS_LINE': '#E5E5EA',
    },
}


def default_output_root(subpath: str | Path | None = None) -> Path:
    """统一默认输出根目录解析（委托给 workbench_state.default_output_root）。"""
    try:
        from workbench_state import default_output_root as _impl
    except ImportError:
        from src.workbench_state import default_output_root as _impl
    return _impl(subpath)


def get_palette(theme_name: str = 'light') -> dict[str, str]:
    """返回与主工作台完全一致的色彩 Token 字典。"""
    key = str(theme_name or 'light').strip().lower()
    return dict(THEME_PALETTES.get(key, THEME_PALETTES['light']))


def _is_valid_sw_exe(candidate: str | Path | None) -> str:
    if not candidate:
        return ''
    try:
        path = Path(str(candidate).strip()).expanduser()
        if path.is_file() and path.name.casefold() == 'sldworks.exe':
            return str(path.resolve())
    except OSError:
        return ''
    return ''


def _existing_dir(candidate: str | Path | None) -> str:
    if not candidate:
        return ''
    try:
        path = Path(str(candidate).strip()).expanduser()
        if path.is_dir():
            return str(path.resolve())
    except OSError:
        return ''
    return ''


def _existing_file(candidate: str | Path | None) -> str:
    if not candidate:
        return ''
    try:
        path = Path(str(candidate).strip()).expanduser()
        if path.is_file():
            return str(path.resolve())
    except OSError:
        return ''
    return ''


class WorkbenchContext:
    """跨首页与 4 条核心业务产线共享的上下文、偏好持久化与跳转协调器。"""

    def __init__(
        self,
        *,
        sw_var: Any = None,
        navigator: Callable[[str, dict[str, Any] | None], Any] | None = None,
        journal: Any = None,
        root: Path | None = None,
        task_history_path: str | Path | None = None,
    ) -> None:
        self._sw_var = sw_var
        self._sw_exe: str = ''
        if sw_var is not None:
            try:
                self._sw_exe = str(sw_var.get() or '').strip()
            except Exception:
                self._sw_exe = ''
        self._navigator = navigator
        self.journal = journal
        self.root = Path(root) if root is not None else Path(__file__).resolve().parents[1]

        self.standard_library: str = ''
        self.active_order_dir: str = ''
        self.converted_dxf_dir: str = ''
        self.output_parent: str = str(default_output_root())
        self.drawing_preset: str = ''
        self.last_drawing_output_dir: str = ''
        self.last_order_report: dict[str, Any] | None = None
        self.recent_items: list[dict[str, Any]] = []
        self.window_geometry: str = ''
        self.window_zoomed: bool = False
        self._sw_listeners: list[Callable[[str], Any]] = []
        self._craft_listeners: list[Callable[[], Any]] = []
        self._task_listeners: list[Callable[[], Any]] = []
        self._cad_lock = threading.Lock()
        self._active_cad_job: dict[str, Any] | None = None
        self._task_history: list[dict[str, Any]] = []
        self._task_seq: int = 0
        self._task_history_path: Path | None = None
        if task_history_path is not None:
            self.bind_task_history_path(task_history_path)

    @property
    def sw_exe(self) -> str:
        if self._sw_var is not None:
            try:
                return str(self._sw_var.get() or '').strip()
            except Exception:
                pass
        return self._sw_exe

    @sw_exe.setter
    def sw_exe(self, value: str) -> None:
        cleaned = str(value or '').strip()
        self._sw_exe = cleaned
        if self._sw_var is not None:
            try:
                if str(self._sw_var.get() or '').strip() != cleaned:
                    self._sw_var.set(cleaned)
            except Exception:
                pass
        for cb in list(self._sw_listeners):
            try:
                cb(cleaned)
            except Exception:
                pass

    def add_sw_listener(self, callback: Callable[[str], Any]) -> None:
        if callback not in self._sw_listeners:
            self._sw_listeners.append(callback)

    def add_craft_listener(self, callback: Callable[[], Any]) -> None:
        if callback not in self._craft_listeners:
            self._craft_listeners.append(callback)

    def notify_craft_updated(self) -> None:
        for cb in list(self._craft_listeners):
            try:
                cb()
            except Exception:
                pass

    def add_task_listener(self, callback: Callable[[], Any]) -> None:
        if callback not in self._task_listeners:
            self._task_listeners.append(callback)

    def _notify_task_listeners(self) -> None:
        for cb in list(self._task_listeners):
            try:
                cb()
            except Exception:
                pass

    def _append_task_entry_locked(
        self,
        owner: str,
        title: str,
        status: str,
        *,
        output_dir: str = '',
        detail: str = '',
        task_id: str | None = None,
    ) -> str:
        now_txt = time.strftime('%H:%M:%S')
        if task_id:
            for item in reversed(self._task_history):
                if item.get('id') == task_id:
                    item['status'] = str(status)
                    item['updated_at'] = now_txt
                    if title:
                        item['title'] = str(title)
                    if output_dir:
                        item['output_dir'] = str(output_dir)
                    if detail:
                        item['detail'] = str(detail)
                    return str(task_id)
        self._task_seq += 1
        new_id = str(task_id or f'task-{self._task_seq:04d}')
        self._task_history.append({
            'id': new_id,
            'owner': str(owner),
            'title': str(title),
            'status': str(status),
            'started_at': now_txt,
            'updated_at': now_txt,
            'output_dir': str(output_dir or ''),
            'detail': str(detail or ''),
        })
        if len(self._task_history) > 100:
            self._task_history = self._task_history[-100:]
        return new_id

    def _task_state_helpers(self):
        try:
            from workbench_state import load_task_history, save_task_history
        except ImportError:
            from src.workbench_state import load_task_history, save_task_history
        return load_task_history, save_task_history

    def _persist_task_history_locked(self) -> None:
        if self._task_history_path is None:
            return
        try:
            _, save_fn = self._task_state_helpers()
            save_fn(list(self._task_history), self._task_history_path)
        except Exception:
            pass

    def bind_task_history_path(self, path: str | Path | None) -> list[dict[str, Any]]:
        """绑定跨页面任务历史持久化文件路径并恢复历史记录（残留 running 自动标为 interrupted）。"""
        if not path:
            with self._cad_lock:
                self._task_history_path = None
            return []
        load_fn, _ = self._task_state_helpers()
        target = Path(path).expanduser()
        loaded = load_fn(target)
        with self._cad_lock:
            self._task_history_path = target
            existing_ids = {str(r.get('id') or '') for r in self._task_history if r.get('id')}
            merged = [dict(r) for r in loaded if str(r.get('id') or '') not in existing_ids] + list(self._task_history)
            self._task_history = merged[-100:]
            max_seq = self._task_seq
            for row in self._task_history:
                tid = str(row.get('id') or '')
                if tid.startswith('task-'):
                    tail = tid[5:]
                    if tail.isdigit():
                        max_seq = max(max_seq, int(tail))
            self._task_seq = max_seq
            res = [dict(r) for r in reversed(self._task_history)]
        self._notify_task_listeners()
        return res

    def cleanup_runtime_logs(self, *, keep_runs: int = 50) -> dict[str, int]:
        """清理 runtime/logs 与临时启动日志目录中超出保留数量的历史文件。"""
        try:
            from app_logging import prune_runtime_logs
        except ImportError:
            from src.app_logging import prune_runtime_logs

        total_files = 0
        total_bytes = 0
        for sub in (
            self.root / 'runtime' / 'logs',
            self.root / 'runtime' / 'project-workers',
            self.root / 'runtime' / 'drawing-launches',
        ):
            res = prune_runtime_logs(sub, keep_runs=keep_runs)
            total_files += int(res.get('removed_files', 0))
            total_bytes += int(res.get('removed_bytes', 0))
        return {'removed_files': total_files, 'removed_bytes': total_bytes}

    def external_cad_busy(self) -> bool:
        """只读探测是否存在其他进程（MCP/CLI）持有 SolidWorks OS 写锁。"""
        try:
            from sw_session import is_os_writer_lock_held
        except ImportError:
            try:
                from src.sw_session import is_os_writer_lock_held
            except ImportError:
                return False
        try:
            return bool(is_os_writer_lock_held())
        except Exception:
            return False

    def record_task_event(
        self,
        owner: str,
        title: str,
        status: str,
        *,
        output_dir: str = '',
        detail: str = '',
        task_id: str | None = None,
    ) -> str:
        """记录或更新全局跨页面任务历史条目，并通知任务中心刷新。"""
        with self._cad_lock:
            resolved_id = self._append_task_entry_locked(
                owner,
                title,
                status,
                output_dir=output_dir,
                detail=detail,
                task_id=task_id,
            )
            self._persist_task_history_locked()
        self._notify_task_listeners()
        return resolved_id

    def list_task_history(self) -> list[dict[str, Any]]:
        """返回最新优先的跨页面任务历史列表。"""
        reaped = False
        with self._cad_lock:
            reaped = self._reap_stale_cad_lock_locked()
            res = [dict(row) for row in reversed(self._task_history)]
        if reaped:
            self._notify_task_listeners()
        return res

    def clear_finished_task_history(self) -> int:
        """清理非运行中的历史记录，保留正在执行的任务。"""
        with self._cad_lock:
            before = len(self._task_history)
            self._task_history = [row for row in self._task_history if row.get('status') == 'running']
            removed = before - len(self._task_history)
            if removed:
                self._persist_task_history_locked()
        if removed:
            self._notify_task_listeners()
        return removed

    def _finish_holder_history_locked(self, holder: dict[str, Any] | None, *, status: str = 'finished') -> bool:
        if not holder:
            return False
        tid = holder.get('task_id')
        if not tid:
            return False
        for item in reversed(self._task_history):
            if item.get('id') == tid and item.get('status') == 'running':
                item['status'] = str(status)
                item['updated_at'] = time.strftime('%H:%M:%S')
                return True
        return False

    def _reap_stale_cad_lock_locked(self) -> bool:
        """若锁持有者已通过 liveness 回调报告不再忙碌，自动回收过期的互斥锁。"""
        holder = self._active_cad_job
        if holder is None:
            return False
        is_alive = holder.get('is_alive')
        if callable(is_alive):
            try:
                alive = bool(is_alive())
            except Exception:
                alive = False
            if not alive:
                self._active_cad_job = None
                self._finish_holder_history_locked(holder, status='finished')
                self._persist_task_history_locked()
                return True
        return False

    def acquire_cad_lock(
        self,
        owner: str,
        description: str,
        *,
        is_alive: Callable[[], bool] | None = None,
    ) -> tuple[bool, str]:
        """跨页面全局 SolidWorks 执行互斥锁，防止同时启动多个 CAD 会话冲突。"""
        with self._cad_lock:
            reaped = self._reap_stale_cad_lock_locked()
            holder = self._active_cad_job
            if holder is not None:
                if reaped:
                    pass
                else:
                    return (
                        False,
                        f"当前已有 CAD 任务正在运行（{holder['description']}），请等待完成后再启动，避免多个 SolidWorks 会话冲突。",
                    )
            task_id = self._append_task_entry_locked(owner, description, 'running')
            self._active_cad_job = {
                'owner': str(owner),
                'description': str(description),
                'started_at': time.monotonic(),
                'task_id': task_id,
                'is_alive': is_alive,
            }
            self._persist_task_history_locked()
        self._notify_task_listeners()
        return True, ''

    def release_cad_lock(self, owner: str | None = None) -> None:
        """释放全局 SolidWorks 执行互斥锁；指定 owner 时仅允许持有者自身释放。"""
        changed = False
        with self._cad_lock:
            if self._active_cad_job is None:
                return
            if owner is None or self._active_cad_job.get('owner') == str(owner):
                holder = self._active_cad_job
                self._active_cad_job = None
                self._finish_holder_history_locked(holder, status='finished')
                self._persist_task_history_locked()
                changed = True
        if changed:
            self._notify_task_listeners()

    def active_cad_job(self) -> dict[str, Any] | None:
        reaped = False
        with self._cad_lock:
            reaped = self._reap_stale_cad_lock_locked()
            res = {k: v for k, v in self._active_cad_job.items() if k != 'is_alive'} if self._active_cad_job is not None else None
        if reaped:
            self._notify_task_listeners()
        return res

    def is_cad_busy(self) -> bool:
        reaped = False
        with self._cad_lock:
            reaped = self._reap_stale_cad_lock_locked()
            busy = self._active_cad_job is not None
        if reaped:
            self._notify_task_listeners()
        return busy

    def resolve_output_dir(self, *parts: str) -> Path:
        base_raw = str(getattr(self, 'output_parent', '') or '').strip()
        base = Path(base_raw).expanduser() if base_raw else default_output_root()
        for part in parts:
            if part:
                base = base / part
        return base

    def register_navigator(self, callback: Callable[[str, dict[str, Any] | None], Any] | None) -> None:
        self._navigator = callback

    def navigate(self, page_key: str, payload: dict[str, Any] | None = None) -> Any:
        if self._navigator is None:
            raise RuntimeError(f'工作台导航未绑定，无法切换到页面：{page_key}')
        return self._navigator(page_key, payload)

    def sw_status_summary(self) -> tuple[bool, str]:
        valid = _is_valid_sw_exe(self.sw_exe)
        if valid:
            # 尝试提取年份以便提示（如 SOLIDWORKS 2025 -> SW 2025 已就绪）
            parts = Path(valid).parts
            year = next((p.split()[-1] for p in parts if 'SOLIDWORKS 20' in p.upper() and p.split()[-1].isdigit()), '')
            return True, (f'SW {year} 已就绪' if year else 'SW 已就绪')
        return False, '未配置 SW'

    def detect_and_load_defaults(self) -> dict[str, Any]:
        """读取上次偏好，并在未指定 SLDWORKS.exe 时自动探测本机合法安装路径。"""
        stored: dict[str, Any] = {}
        try:
            from user_settings import load_settings
            raw = load_settings()
            if isinstance(raw, dict):
                stored = raw
        except Exception:
            stored = {}

        wb = stored.get('workbench') if isinstance(stored.get('workbench'), dict) else {}
        drw = stored.get('drawing') if isinstance(stored.get('drawing'), dict) else {}

        if not _is_valid_sw_exe(self.sw_exe):
            detected = (
                _is_valid_sw_exe(wb.get('sw_exe'))
                or _is_valid_sw_exe(drw.get('sw_exe'))
                or self._detect_installed_solidworks()
            )
            if detected:
                self.sw_exe = detected

        if not self.standard_library:
            self.standard_library = _existing_dir(wb.get('standard_library'))
        if not self.standard_library:
            self.standard_library = _existing_dir(r'D:\工程\滚筒工程\滚筒\标准件')
        if not self.active_order_dir:
            self.active_order_dir = _existing_dir(wb.get('active_order_dir'))
        if not self.converted_dxf_dir:
            self.converted_dxf_dir = _existing_dir(wb.get('converted_dxf_dir'))

        saved_out = _existing_dir(wb.get('output_parent')) or _existing_dir(drw.get('output_parent'))
        if saved_out:
            current_default = default_output_root()
            legacy_desktop_text = Path.home() / 'Desktop' / 'text'
            try:
                saved_norm = str(Path(saved_out).resolve()).casefold()
                legacy_norm = str(legacy_desktop_text.resolve()).casefold()
                default_norm = str(current_default.resolve()).casefold()
            except OSError:
                saved_norm = saved_out.casefold()
                legacy_norm = str(legacy_desktop_text).casefold()
                default_norm = str(current_default).casefold()
            if saved_norm == legacy_norm and default_norm != legacy_norm:
                self.output_parent = str(current_default)
            else:
                self.output_parent = saved_out

        if not self.drawing_preset:
            self.drawing_preset = _existing_file(wb.get('drawing_preset')) or _existing_file(drw.get('preset'))
        saved_geom = str(wb.get('window_geometry') or '').strip()
        if saved_geom:
            self.window_geometry = saved_geom
        if isinstance(wb.get('window_zoomed'), bool):
            self.window_zoomed = bool(wb.get('window_zoomed'))

        raw_recent = wb.get('recent_items')
        if isinstance(raw_recent, list):
            cleaned_recent: list[dict[str, Any]] = []
            seen_paths: set[str] = set()
            for item in raw_recent:
                if not isinstance(item, dict):
                    continue
                kind = str(item.get('kind') or '').strip()
                p_raw = str(item.get('path') or '').strip()
                if not p_raw or kind not in {'order', 'drawing', 'part', 'assembly', 'delivery_pack'}:
                    continue
                valid_p = _existing_dir(p_raw) if kind in {'order', 'delivery_pack'} else _existing_file(p_raw)
                if not valid_p:
                    continue
                key = f'{kind}:{valid_p.casefold()}'
                if key in seen_paths:
                    continue
                seen_paths.add(key)
                cleaned_recent.append({
                    'kind': kind,
                    'path': valid_p,
                    'label': str(item.get('label') or Path(valid_p).name),
                    'opened_at': str(item.get('opened_at') or ''),
                })
                if len(cleaned_recent) >= 10:
                    break
            self.recent_items = cleaned_recent

        return {
            'sw_exe': self.sw_exe,
            'standard_library': self.standard_library,
            'active_order_dir': self.active_order_dir,
            'converted_dxf_dir': self.converted_dxf_dir,
            'output_parent': self.output_parent,
            'drawing_preset': self.drawing_preset,
        }

    def record_recent_item(self, kind: str, path: str | Path, label: str = '') -> list[dict[str, Any]]:
        """记录最近打开的订单/图纸/模型/交付目录（最多 10 条），自动去重并持久化。"""
        k = str(kind or '').strip()
        if k not in {'order', 'drawing', 'part', 'assembly', 'delivery_pack'} or not path:
            return list(self.recent_items)
        resolved = _existing_dir(path) if k in {'order', 'delivery_pack'} else _existing_file(path)
        if not resolved:
            return list(self.recent_items)
        entry = {
            'kind': k,
            'path': resolved,
            'label': str(label or Path(resolved).name),
            'opened_at': time.strftime('%m-%d %H:%M'),
        }
        filtered = [
            dict(r)
            for r in self.recent_items
            if not (str(r.get('kind') or '') == k and str(r.get('path') or '').casefold() == resolved.casefold())
        ]
        self.recent_items = [entry] + filtered[:9]
        self.save_preferences()
        return [dict(r) for r in self.recent_items]

    def list_recent_items(self, limit: int = 10) -> list[dict[str, Any]]:
        """返回仍存在于磁盘的最新工作项书签（最多 10 条）。"""
        out: list[dict[str, Any]] = []
        for item in self.recent_items:
            k = str(item.get('kind') or '')
            p_raw = str(item.get('path') or '')
            if not p_raw:
                continue
            valid = _existing_dir(p_raw) if k in {'order', 'delivery_pack'} else _existing_file(p_raw)
            if valid:
                out.append({**item, 'path': valid})
            if len(out) >= max(1, int(limit)):
                break
        return out

    def clear_recent_items(self) -> None:
        self.recent_items = []
        self.save_preferences()

    def _detect_installed_solidworks(self) -> str:
        try:
            from ui.direct_generation import installed_solidworks
            return _is_valid_sw_exe(installed_solidworks())
        except Exception:
            return ''

    def save_preferences(self) -> bool:
        """持久化全局偏好到 user_settings['workbench']，保留既有 keys，失败静默返回 False。"""
        try:
            from user_settings import load_settings, save_settings
            data = load_settings()
            if not isinstance(data, dict):
                data = {}
            wb = dict(data.get('workbench')) if isinstance(data.get('workbench'), dict) else {}
            wb.update({
                'sw_exe': self.sw_exe,
                'standard_library': self.standard_library,
                'active_order_dir': self.active_order_dir,
                'converted_dxf_dir': self.converted_dxf_dir,
                'output_parent': self.output_parent,
                'drawing_preset': self.drawing_preset,
                'last_drawing_output_dir': self.last_drawing_output_dir,
                'recent_items': list(self.recent_items[:10]),
                'window_geometry': self.window_geometry,
                'window_zoomed': bool(self.window_zoomed),
            })
            data['workbench'] = wb
            return bool(save_settings(data))
        except Exception:
            return False

    def open_in_explorer(self, path: str | Path) -> Path:
        target = Path(path).expanduser().resolve(strict=True)
        if sys.platform == 'win32':
            os.startfile(str(target))
        else:
            cmd = 'open' if sys.platform == 'darwin' else 'xdg-open'
            subprocess.Popen([cmd, str(target)], shell=False)
        if self.journal is not None and hasattr(self.journal, 'record'):
            try:
                self.journal.record('explorer_opened', path=str(target))
            except Exception:
                pass
        return target
