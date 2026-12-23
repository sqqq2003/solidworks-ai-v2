# -*- coding: utf-8 -*-
"""Live SolidWorks session probing, window focusing, and safe clean-doc closing.

Design constraints:
- Zero top-level imports of tkinter, PIL, win32com, pythoncom, or solidworks_generator.
- ``probe_running_solidworks_windows()`` uses pure Win32 window enumeration (<5ms, zero COM),
  making it safe for periodic UI badge refreshes.
- ``close_clean_solidworks_documents()`` strictly refuses to close anything if ANY open
  document has unsaved modifications (``is_dirty == True``). Never calls ``ExitApp`` or kills PIDs.
"""

from __future__ import annotations

from pathlib import Path
import queue
import re
import sys
import threading
from typing import Any

_DOC_BRACKET_RE = re.compile(r'\[([^\]]+\.(?:SLDPRT|SLDASM|SLDDRW))', re.IGNORECASE)
_DOC_PLAIN_RE = re.compile(r'([^\r\n/\\]+\.(?:SLDPRT|SLDASM|SLDDRW))', re.IGNORECASE)
_SW_TITLE_RE = re.compile(r'SOLIDWORKS', re.IGNORECASE)


def _snapshot_pids() -> list[int]:
    try:
        from sw_owned_launch import _snapshot_sldworks_pids
        return sorted(int(p) for p in _snapshot_sldworks_pids())
    except Exception:
        return []


def _extract_doc_hint(titles: list[str]) -> str:
    for raw in titles:
        t = str(raw or '').strip()
        if not t:
            continue
        m = _DOC_BRACKET_RE.search(t)
        if m:
            return m.group(1).strip()
        m2 = _DOC_PLAIN_RE.search(t)
        if m2 and _SW_TITLE_RE.search(t):
            return m2.group(1).strip()
    return ''


def _enum_sw_windows(target_pids: set[int] | None = None) -> list[tuple[int, int, str]]:
    """Return list of (hwnd, pid, title) for visible top-level SolidWorks windows."""
    if sys.platform != 'win32':
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    found: list[tuple[int, int, str]] = []
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            pid_val = int(pid.value)
            if target_pids is not None and pid_val not in target_pids:
                return True
            length = int(user32.GetWindowTextLengthW(hwnd))
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = str(buf.value or '').strip()
            if title and (target_pids is not None or _SW_TITLE_RE.search(title)):
                found.append((int(hwnd), pid_val, title))
        except Exception:
            pass
        return True

    user32.EnumWindows(EnumProc(_callback), 0)
    return found


def probe_running_solidworks_windows() -> dict[str, Any]:
    """Pure Win32 probe for running SolidWorks processes and top-level window titles (zero COM)."""
    pids = _snapshot_pids()
    if not pids:
        return {
            'pids': [],
            'count': 0,
            'window_titles': [],
            'likely_has_open_doc': False,
            'doc_title_hint': '',
        }
    wins = _enum_sw_windows(set(pids))
    titles = [title for _hwnd, _pid, title in wins]
    doc_hint = _extract_doc_hint(titles)
    return {
        'pids': pids,
        'count': len(pids),
        'window_titles': titles,
        'likely_has_open_doc': bool(doc_hint),
        'doc_title_hint': doc_hint,
    }


def focus_solidworks_window(pid: int | None = None) -> bool:
    """Restore (if minimized) and bring the SolidWorks main window to the foreground."""
    if sys.platform != 'win32':
        return False
    import ctypes

    pids = [int(pid)] if pid is not None else _snapshot_pids()
    target_set = set(pids) if pids else None
    wins = _enum_sw_windows(target_set)
    if not wins and target_set is not None:
        wins = _enum_sw_windows(None)
    if not wins:
        return False
    # Prefer the main frame window whose title mentions SOLIDWORKS.
    chosen = next((w for w in wins if _SW_TITLE_RE.search(w[2])), wins[0])
    hwnd = chosen[0]
    try:
        user32 = ctypes.windll.user32
        SW_RESTORE = 9
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, SW_RESTORE)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def _run_in_sta_with_timeout(fn: Any, *, timeout_s: float) -> tuple[bool, Any, str]:
    res_q: queue.Queue[tuple[bool, Any, str]] = queue.Queue()

    def _worker() -> None:
        inited = False
        try:
            import pythoncom
            pythoncom.CoInitialize()
            inited = True
            res_q.put((True, fn(), ''))
        except Exception as exc:
            res_q.put((False, None, str(exc)))
        finally:
            if inited:
                try:
                    import pythoncom
                    pythoncom.CoUninitialize()
                except Exception:
                    pass

    t = threading.Thread(target=_worker, daemon=True, name='sw-live-probe-sta')
    t.start()
    try:
        return res_q.get(timeout=max(0.2, float(timeout_s)))
    except queue.Empty:
        return False, None, f'连接 SolidWorks 超时（>{timeout_s:g}s），可能正在弹窗或繁忙'


def _enumerate_open_docs_com() -> tuple[Any, Any, list[dict[str, Any]]]:
    import win32com.client
    import solidworks_generator as sw

    raw_app = win32com.client.GetActiveObject('SldWorks.Application')
    module = sw.ensure_solidworks_typelib()
    app = sw._as_interface(module, raw_app, 'ISldWorks')
    docs: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    cur = sw._com_read(app, 'GetFirstDocument')
    for _ in range(256):
        if cur is None:
            break
        model = sw._as_interface(module, cur, 'IModelDoc2')
        title = str(sw._com_read(model, 'GetTitle') or '').strip()
        path_str = str(sw._com_read(model, 'GetPathName') or '').strip()
        type_code = int(sw._com_read(model, 'GetType') or 0)
        doc_type = {1: 'part', 2: 'assembly', 3: 'drawing'}.get(type_code, 'unknown')
        is_dirty = bool(sw._com_read(model, 'GetSaveFlag'))
        if title and title not in seen_titles:
            seen_titles.add(title)
            docs.append({
                'title': title,
                'path': path_str,
                'doc_type': doc_type,
                'is_dirty': is_dirty,
            })
        cur = sw._com_read(model, 'GetNext')
    return app, module, docs


def _normalize_offline_docs(raw_docs: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    for item in raw_docs or ():
        if not isinstance(item, dict):
            continue
        title = str(item.get('title') or '').strip()
        if not title:
            continue
        docs.append({
            'title': title,
            'path': str(item.get('path') or '').strip(),
            'doc_type': str(item.get('doc_type') or 'part'),
            'is_dirty': bool(item.get('is_dirty', False)),
        })
    return docs


def inspect_live_solidworks_session(
    *,
    timeout_s: float = 3.0,
    offline_fixture: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read-only inspection of live SolidWorks session state (never launches or kills SW)."""
    if offline_fixture is not None:
        fx = dict(offline_fixture)
        pids = [int(p) for p in (fx.get('pids') or ())]
        if 'state' in fx:
            state = str(fx['state'])
        elif not pids:
            state = 'not_running'
        elif len(pids) > 1:
            state = 'multiple_instances'
        else:
            state = 'running_with_docs' if fx.get('open_docs') else 'running_empty'
        docs = _normalize_offline_docs(fx.get('open_docs'))
        has_dirty = any(d['is_dirty'] for d in docs)
        ready = state in {'not_running', 'running_empty'} and not docs
        return {
            'state': state,
            'pids': pids,
            'open_docs': docs,
            'has_dirty_docs': has_dirty,
            'ready_for_exclusive': ready,
            'reason': str(fx.get('reason') or ''),
        }

    win_info = probe_running_solidworks_windows()
    pids = win_info['pids']
    if win_info['count'] == 0:
        return {
            'state': 'not_running',
            'pids': [],
            'open_docs': [],
            'has_dirty_docs': False,
            'ready_for_exclusive': True,
            'reason': '',
        }
    if win_info['count'] > 1:
        return {
            'state': 'multiple_instances',
            'pids': pids,
            'open_docs': [],
            'has_dirty_docs': False,
            'ready_for_exclusive': False,
            'reason': f'检测到 {len(pids)} 个 SolidWorks 窗口（PID: {", ".join(map(str, pids))}），请只保留一个空窗口后继续。',
        }

    ok, payload, err = _run_in_sta_with_timeout(_enumerate_open_docs_com, timeout_s=timeout_s)
    if not ok:
        if win_info['likely_has_open_doc']:
            hint = win_info['doc_title_hint']
            return {
                'state': 'running_with_docs',
                'pids': pids,
                'open_docs': [{'title': hint, 'path': '', 'doc_type': 'unknown', 'is_dirty': True}],
                'has_dirty_docs': True,
                'ready_for_exclusive': False,
                'reason': f'无法读取 SolidWorks 内部状态（{err}），标题显示已打开 {hint}',
            }
        return {
            'state': 'busy_or_unreadable',
            'pids': pids,
            'open_docs': [],
            'has_dirty_docs': False,
            'ready_for_exclusive': False,
            'reason': err or 'SolidWorks 暂时无法响应只读查询（可能正在弹窗或忙）',
        }

    _app, _mod, docs = payload
    has_dirty = any(d['is_dirty'] for d in docs)
    if not docs:
        return {
            'state': 'running_empty',
            'pids': pids,
            'open_docs': [],
            'has_dirty_docs': False,
            'ready_for_exclusive': True,
            'reason': '',
        }
    return {
        'state': 'running_with_docs',
        'pids': pids,
        'open_docs': docs,
        'has_dirty_docs': has_dirty,
        'ready_for_exclusive': False,
        'reason': f'检测到 SolidWorks 中仍打开 {len(docs)} 个文档',
    }


def close_clean_solidworks_documents(
    *,
    timeout_s: float = 6.0,
    offline_fixture: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Close all open SolidWorks documents ONLY if every single open document is saved/clean.

    Never calls ExitApp and never terminates any SolidWorks process.
    """
    if offline_fixture is not None:
        fx = dict(offline_fixture)
        docs = _normalize_offline_docs(fx.get('open_docs'))
        dirty = [d['title'] for d in docs if d['is_dirty']]
        if dirty:
            return {
                'ok': False,
                'closed': [],
                'remaining': [d['title'] for d in docs],
                'blocked_dirty': dirty,
                'reason': '检测到未保存修改的文档，已拒绝自动关闭以保护数据：' + '、'.join(dirty),
            }
        closed = [d['title'] for d in docs]
        return {
            'ok': True,
            'closed': closed,
            'remaining': [],
            'blocked_dirty': [],
            'reason': '',
        }

    def _close_impl() -> dict[str, Any]:
        app, _mod, docs = _enumerate_open_docs_com()
        dirty = [d['title'] for d in docs if d['is_dirty']]
        if dirty:
            return {
                'ok': False,
                'closed': [],
                'remaining': [d['title'] for d in docs],
                'blocked_dirty': dirty,
                'reason': '检测到未保存修改的文档，已拒绝自动关闭以保护数据：' + '、'.join(dirty),
            }
        closed: list[str] = []
        for doc in docs:
            title = doc['title']
            app.CloseDoc(title)
            closed.append(title)
        _app2, _mod2, after_docs = _enumerate_open_docs_com()
        remaining = [d['title'] for d in after_docs]
        return {
            'ok': not remaining,
            'closed': closed,
            'remaining': remaining,
            'blocked_dirty': [],
            'reason': ('仍有文档未关闭：' + '、'.join(remaining)) if remaining else '',
        }

    win_info = probe_running_solidworks_windows()
    if win_info['count'] == 0:
        return {'ok': True, 'closed': [], 'remaining': [], 'blocked_dirty': [], 'reason': ''}
    if win_info['count'] > 1:
        return {
            'ok': False,
            'closed': [],
            'remaining': [],
            'blocked_dirty': [],
            'reason': f'检测到 {win_info["count"]} 个 SolidWorks 实例，请只保留一个窗口后再操作。',
        }

    ok, payload, err = _run_in_sta_with_timeout(_close_impl, timeout_s=timeout_s)
    if not ok:
        return {
            'ok': False,
            'closed': [],
            'remaining': [],
            'blocked_dirty': [],
            'reason': err or '关闭已保存文档失败',
        }
    return payload
