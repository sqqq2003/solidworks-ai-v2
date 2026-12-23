# -*- coding: utf-8 -*-
"""受控 SolidWorks 进程弹窗监测、卡死告警与分批防泄漏回收策略。

安全红线：
- 绝不调用 COM；仅通过 Win32 只读窗口枚举与内存查询接口观测经过验证的 owned_pid；
- 含保存/覆盖/删除关键词的弹窗一律阻断，绝不自动确认或关闭；
- 绝不按进程名强杀无关 SolidWorks 窗口。
"""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Any, Callable

DANGEROUS_MODAL_KEYWORDS: tuple[str, ...] = (
    '保存',
    'save',
    'save as',
    '另存',
    '覆盖',
    'overwrite',
    '删除',
    'delete',
    'discard',
    '放弃修改',
)

BENIGN_MODAL_KEYWORDS: tuple[str, ...] = (
    '未来版本',
    '旧版本',
    'future version',
    'older version',
    '只读',
    'read-only',
    'readonly',
    '字体',
    'font',
    '重建',
    'rebuild',
    'missing template',
    '方程式',
    'equation',
)

_WM_CLOSE = 0x0010


def classify_dialog(title: str, body_text: str = '') -> str:
    """Classify a modal dialog; dangerous keywords strictly override benign ones."""
    haystack = f'{title or ""}\n{body_text or ""}'.casefold()
    for kw in DANGEROUS_MODAL_KEYWORDS:
        if kw.casefold() in haystack:
            return 'dangerous_blocked'
    for kw in BENIGN_MODAL_KEYWORDS:
        if kw.casefold() in haystack:
            return 'benign_auto_dismissable'
    return 'unknown_manual_only'


def _default_win32_enum_dialogs(owned_pid: int) -> list[dict[str, Any]]:
    if sys.platform != 'win32' or int(owned_pid or 0) <= 0:
        return []
    from ctypes import wintypes

    user32 = ctypes.WinDLL('user32', use_last_error=True)
    target_pid = int(owned_pid)
    results: list[dict[str, Any]] = []

    def _get_text(hwnd: int) -> str:
        length = int(user32.GetWindowTextLengthW(hwnd) or 0)
        if length <= 0:
            return ''
        buf = ctypes.create_unicode_buffer(length + 2)
        user32.GetWindowTextW(hwnd, buf, length + 2)
        return str(buf.value or '').strip()

    def _get_class(hwnd: int) -> str:
        buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, buf, 256)
        return str(buf.value or '').strip()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            pid_val = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            if int(pid_val.value) != target_pid:
                return True
            cls_name = _get_class(hwnd)
            if cls_name != '#32770':
                return True
            title = _get_text(hwnd)
            child_texts: list[str] = []

            @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
            def _child_cb(chwnd: int, _clparam: int) -> bool:
                txt = _get_text(chwnd)
                if txt and txt not in child_texts:
                    child_texts.append(txt)
                return True

            user32.EnumChildWindows(hwnd, _child_cb, 0)
            results.append({
                'hwnd': int(hwnd),
                'pid': int(pid_val.value),
                'class_name': cls_name,
                'title': title,
                'body_text': '\n'.join(child_texts),
            })
        except Exception:
            pass
        return True

    user32.EnumWindows(_enum_cb, 0)
    return results


def _default_win32_dismiss(hwnd: int) -> bool:
    if sys.platform != 'win32' or int(hwnd or 0) <= 0:
        return False
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    return bool(user32.PostMessageW(int(hwnd), _WM_CLOSE, 0, 0))


def inspect_owned_pid_dialogs(
    owned_pid: int,
    *,
    enum_windows_fn: Callable[[int], list[dict[str, Any]]] | None = None,
) -> list[dict[str, Any]]:
    """Inspect modal dialogs belonging exclusively to owned_pid."""
    pid_int = int(owned_pid or 0)
    if pid_int <= 0:
        return []
    raw_items = enum_windows_fn(pid_int) if enum_windows_fn is not None else _default_win32_enum_dialogs(pid_int)
    out: list[dict[str, Any]] = []
    for row in raw_items or ():
        if not isinstance(row, dict):
            continue
        row_pid = int(row.get('pid') or 0)
        if row_pid != pid_int:
            continue
        title = str(row.get('title') or '')
        body = str(row.get('body_text') or '')
        out.append({
            'hwnd': int(row.get('hwnd') or 0),
            'pid': row_pid,
            'class_name': str(row.get('class_name') or '#32770'),
            'title': title,
            'body_text': body,
            'classification': classify_dialog(title, body),
        })
    return out


def get_process_private_mb(pid: int | None) -> float | None:
    """Query private working-set / commit MB for a single verified PID."""
    if sys.platform != 'win32' or pid is None or int(pid) <= 0:
        return None
    from ctypes import wintypes

    class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
        _fields_ = [
            ('cb', wintypes.DWORD),
            ('PageFaultCount', wintypes.DWORD),
            ('PeakWorkingSetSize', ctypes.c_size_t),
            ('WorkingSetSize', ctypes.c_size_t),
            ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPagedPoolUsage', ctypes.c_size_t),
            ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
            ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
            ('PagefileUsage', ctypes.c_size_t),
            ('PeakPagefileUsage', ctypes.c_size_t),
            ('PrivateUsage', ctypes.c_size_t),
        ]

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    psapi = ctypes.WinDLL('psapi', use_last_error=True)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, int(pid))
    if not handle:
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not handle:
        return None
    try:
        counters = _PROCESS_MEMORY_COUNTERS_EX()
        counters.cb = ctypes.sizeof(counters)
        ok = psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb)
        if not ok:
            return None
        used = int(counters.PrivateUsage or counters.WorkingSetSize or 0)
        return round(used / (1024.0 * 1024.0), 2)
    finally:
        kernel32.CloseHandle(handle)


class OwnedSwWatchdog:
    """Background daemon watchdog polling strictly one owned SW PID without calling COM."""

    def __init__(
        self,
        owned_pid: int | None,
        *,
        auto_dismiss_benign: bool = False,
        part_timeout_s: float = 90.0,
        poll_interval_s: float = 0.5,
        enum_windows_fn: Callable[[int], list[dict[str, Any]]] | None = None,
        dismiss_fn: Callable[[int], bool] | None = None,
    ) -> None:
        self.owned_pid = int(owned_pid) if owned_pid else 0
        self.auto_dismiss_benign = bool(auto_dismiss_benign)
        self.part_timeout_s = max(1.0, float(part_timeout_s))
        self.poll_interval_s = max(0.05, float(poll_interval_s))
        self.enum_windows_fn = enum_windows_fn
        self.dismiss_fn = dismiss_fn or _default_win32_dismiss
        self.events: list[dict[str, Any]] = []
        self._seen_dialogs: set[tuple[int, str, str]] = set()
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._active_part: str = ''
        self._active_part_started: float = 0.0
        self._slow_alerted: set[str] = set()

    def note_part_start(self, part_name: str) -> None:
        with self._lock:
            self._active_part = str(part_name or '')
            self._active_part_started = time.monotonic()

    def note_part_done(self, part_name: str = '') -> None:
        with self._lock:
            if not part_name or self._active_part == part_name:
                self._active_part = ''
                self._active_part_started = 0.0

    def poll_once(self) -> list[dict[str, Any]]:
        new_events: list[dict[str, Any]] = []
        if self.owned_pid > 0:
            try:
                dialogs = inspect_owned_pid_dialogs(self.owned_pid, enum_windows_fn=self.enum_windows_fn)
            except Exception:
                dialogs = []
            for dlg in dialogs:
                cls = dlg['classification']
                key = (dlg['hwnd'], dlg['title'], cls)
                if key in self._seen_dialogs:
                    continue
                self._seen_dialogs.add(key)
                if cls == 'benign_auto_dismissable' and self.auto_dismiss_benign:
                    dismissed = False
                    try:
                        dismissed = bool(self.dismiss_fn(dlg['hwnd']))
                    except Exception:
                        dismissed = False
                    action = 'auto_dismissed_benign' if dismissed else 'benign_dismiss_failed'
                elif cls == 'dangerous_blocked':
                    action = 'blocked_dangerous_dialog'
                elif cls == 'benign_auto_dismissable':
                    action = 'observed_benign_dialog'
                else:
                    action = 'observed_manual_only'
                ev = {
                    'kind': 'dialog_detected',
                    'pid': dlg['pid'],
                    'hwnd': dlg['hwnd'],
                    'title': dlg['title'],
                    'classification': cls,
                    'action': action,
                    'timestamp': time.time(),
                }
                with self._lock:
                    self.events.append(ev)
                new_events.append(ev)

        with self._lock:
            act = self._active_part
            started = self._active_part_started
            if act and started > 0.0 and act not in self._slow_alerted:
                elapsed = time.monotonic() - started
                if elapsed >= self.part_timeout_s:
                    self._slow_alerted.add(act)
                    ev = {
                        'kind': 'slow_part_alert',
                        'part_name': act,
                        'elapsed_s': round(elapsed, 2),
                        'action': 'slow_warning_logged',
                        'timestamp': time.time(),
                    }
                    self.events.append(ev)
                    new_events.append(ev)
        return new_events

    def _run_loop(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self.poll_interval_s)

    def __enter__(self) -> 'OwnedSwWatchdog':
        if self.owned_pid > 0:
            self._stop.clear()
            self._thread = threading.Thread(target=self._run_loop, daemon=True, name=f'sw-watchdog-{self.owned_pid}')
            self._thread.start()
        return self

    def __exit__(self, *_args: Any) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.5)


class BatchRecyclePolicy:
    """Safe threshold policy deciding when a chunked SW session should cleanly recycle."""

    def __init__(
        self,
        *,
        max_parts_per_session: int = 25,
        max_private_mb: float = 2800.0,
        memory_mb_fn: Callable[[int], float | None] | None = None,
    ) -> None:
        self.max_parts_per_session = max(0, int(max_parts_per_session))
        self.max_private_mb = max(0.0, float(max_private_mb))
        self.memory_mb_fn = memory_mb_fn

    def should_recycle(self, processed_since_recycle: int, owned_pid: int | None = None) -> tuple[bool, str]:
        if self.max_parts_per_session > 0 and int(processed_since_recycle) >= self.max_parts_per_session:
            return True, f'已连续处理 {int(processed_since_recycle)} 个零件，按阈值触发防泄漏会话回收'
        if owned_pid is not None and self.max_private_mb > 0.0:
            mem = self.memory_mb_fn(int(owned_pid)) if self.memory_mb_fn is not None else get_process_private_mb(int(owned_pid))
            if mem is not None and mem >= self.max_private_mb:
                return True, f'受控 SolidWorks 私有内存达 {mem:.0f} MB（阈值 {self.max_private_mb:.0f} MB），触发会话回收'
        return False, ''
