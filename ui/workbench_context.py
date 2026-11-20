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
from pathlib import Path
from typing import Any, Callable

THEME_PALETTES: dict[str, dict[str, str]] = {
    'light': {
        'BG': '#F7F5EF',
        'SURFACE': '#FFFFFF',
        'SURFACE2': '#F1EFE8',
        'SURFACE3': '#E9E7DF',
        'LINE': '#E2DFD6',
        'LINE_STRONG': '#CFCBC0',
        'INK': '#1C211E',
        'INK2': '#5B645E',
        'INK3': '#646D66',
        'ACCENT': '#2F6E5F',
        'ACCENT_SOFT': '#E5F0EB',
        'BTN_BG': '#1C211E',
        'BTN_INK': '#FFFFFF',
        'BTN_HOVER': '#333B36',
        'BTN_PRESSED': '#000000',
        'NAV': '#F1EFE8',
        'NAV_ACTIVE': '#EDEBE3',
        'OK': '#4B8265',
        'OK_SOFT': '#E6EFE8',
        'WARN': '#8F6A27',
        'WARN_SOFT': '#F3EBDA',
        'DANGER': '#A85A50',
        'DANGER_SOFT': '#F5E7E4',
        'CANVAS_BG': '#FFFFFF',
        'CANVAS_LINE': '#1C211E',
    },
    'dark': {
        'BG': '#0A0C0B',
        'SURFACE': '#141715',
        'SURFACE2': '#1B1F1C',
        'SURFACE3': '#252A26',
        'LINE': '#2A302B',
        'LINE_STRONG': '#3A423B',
        'INK': '#F2F5F1',
        'INK2': '#A6B0A8',
        'INK3': '#8A948B',
        'ACCENT': '#7FD8B8',
        'ACCENT_SOFT': '#17302A',
        'BTN_BG': '#F2F5F1',
        'BTN_INK': '#0A0C0B',
        'BTN_HOVER': '#DCE3DC',
        'BTN_PRESSED': '#C7D1C9',
        'NAV': '#1B1F1C',
        'NAV_ACTIVE': '#222722',
        'OK': '#8CCFA4',
        'OK_SOFT': '#16281E',
        'WARN': '#D9B26A',
        'WARN_SOFT': '#2A2316',
        'DANGER': '#DF8E84',
        'DANGER_SOFT': '#2A1A18',
        'CANVAS_BG': '#141715',
        'CANVAS_LINE': '#A6B0A8',
    },
}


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
        self.output_parent: str = str(Path.home() / 'Desktop' / 'text')
        self.drawing_preset: str = ''
        self.last_drawing_output_dir: str = ''
        self.last_order_report: dict[str, Any] | None = None
        self._sw_listeners: list[Callable[[str], Any]] = []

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
        if not self.active_order_dir:
            self.active_order_dir = _existing_dir(wb.get('active_order_dir'))
        if not self.converted_dxf_dir:
            self.converted_dxf_dir = _existing_dir(wb.get('converted_dxf_dir'))

        saved_out = _existing_dir(wb.get('output_parent')) or _existing_dir(drw.get('output_parent'))
        if saved_out:
            self.output_parent = saved_out

        if not self.drawing_preset:
            self.drawing_preset = _existing_file(wb.get('drawing_preset')) or _existing_file(drw.get('preset'))

        return {
            'sw_exe': self.sw_exe,
            'standard_library': self.standard_library,
            'active_order_dir': self.active_order_dir,
            'converted_dxf_dir': self.converted_dxf_dir,
            'output_parent': self.output_parent,
            'drawing_preset': self.drawing_preset,
        }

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
