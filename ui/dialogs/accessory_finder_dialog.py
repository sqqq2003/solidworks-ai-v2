# -*- coding: utf-8 -*-
"""选型配件与 3D 模型查找中心（Apple macOS Pro × Liquid Glass 风格；顶层严禁导入 tkinter / PIL / COM）。

能力：
- 后台异步索引多源本机标准件库（本厂标准件库、IcanToolbox 模板库、SolidWorks Toolbox、AirTAC 3D 离线库及用户自定义目录），绝不卡死 UI；
- 支持按型号/名称即时模糊检索（如 SCS25LUU / GH22 / MY1B32 / 06B）、从 DXF 图纸自动提取外购配件清单、以及接收选型弹窗产出的 BOM 清单；
- 60% / 40% Apple Bento 双栏：左侧 5 列语义着色命中表，右侧详情与一键操作卡（打开所在目录高亮文件、SolidWorks 打开、复制路径、AirTAC 启动、一键活动化、1-Click 网上搜模型、导入下载的 3D 归档入库并实时转绿）；
- 完整浅/深色主题双射适配与独立 `AccFinderLight.*` / `AccFinderDark.*` ttk 样式隔离。
"""

from __future__ import annotations

import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread
from typing import Any, Callable, Sequence
import webbrowser


_CAD_SUFFIXES: frozenset[str] = frozenset({
    '.sldprt', '.sldasm', '.step', '.stp', '.igs', '.iges', '.x_t', '.x_b',
})

_MOBILIZABLE_HINTS: tuple[str, ...] = (
    '气缸', '无杆', '滑块', '导轨', '直线', '缸', '推包', '阻挡', '顶升', '铰链',
    'cylinder', 'rodless', 'slider', 'guide', 'rail', 'linear',
    'my1b', 'cy3b', 'rmh', 'rms', 'rmt', 'scs', 'hgh', 'hgr', 'mgn', 'lmf', 'lm',
    'sda', 'tn', 'mgp', 'mal', 'sc', 'mac', 'bsc',
)

_STATUS_META: dict[str, tuple[str, str, str]] = {
    'local_ready': ('✓ 本地有 3D', 'ok', 'local_ready'),
    'template_or_alt': ('◈ 参数库/模板', 'accent', 'template_or_alt'),
    'missing': ('○ 本地缺件', 'warn', 'missing'),
}

_FILTER_CHOICES: tuple[tuple[str, str], ...] = (
    ('all', '全部'),
    ('local_ready', '✓ 有 3D'),
    ('template_or_alt', '◈ 模板/替代'),
    ('missing', '○ 缺件'),
)


def _load_backend() -> Any:
    """按需懒加载 `src/accessory_finder.py` 后端模块。"""
    try:
        import accessory_finder as mod
        return mod
    except ImportError:
        from src import accessory_finder as mod
        return mod


def _compact_display_path(raw_path: str, *, max_len: int = 66) -> str:
    """将超长本机路径做中间省略以便右侧详情卡 1~2 行展示（不影响实际打开/复制的完整路径）。"""
    text = str(raw_path or '').strip()
    if len(text) <= max_len:
        return text
    p = Path(text)
    parts = p.parts
    if len(parts) >= 4:
        head = str(Path(*parts[:2]))
        tail = str(Path(*parts[-2:]))
        candidate = f'{head}\\…\\{tail}'
        if len(candidate) <= max_len + 12:
            return candidate
    keep_head = max(16, int(max_len * 0.42))
    keep_tail = max(18, max_len - keep_head - 3)
    return f'{text[:keep_head]}…{text[-keep_tail:]}'


def _format_mounting_hint(hint: Any) -> str:
    """将 `mounting_hint`（str 或 dict）规范化为适合侧栏卡片阅读的简洁文本。"""
    if not hint:
        return ''
    if isinstance(hint, str):
        return hint.strip()
    if isinstance(hint, dict):
        parts: list[str] = []
        title = str(hint.get('name') or hint.get('component_name') or hint.get('id') or '').strip()
        if title:
            parts.append(title)
        pattern = str(hint.get('hole_pattern') or hint.get('summary') or hint.get('description') or '').strip()
        if pattern and pattern != title:
            parts.append(pattern)
        holes = hint.get('holes') or hint.get('mounting_holes')
        if isinstance(holes, (list, tuple)) and holes:
            parts.append(f'配孔 {len(holes)} 处')
        fastener = str(hint.get('fastener') or hint.get('screw') or '').strip()
        if fastener:
            parts.append(f'推荐紧固件：{fastener}')
        note = str(hint.get('note') or hint.get('notes') or '').strip()
        if note:
            parts.append(note)
        return ' · '.join(p for p in parts if p)
    return str(hint).strip()


def _is_mobilizable_candidate(item: dict[str, Any] | None, match: dict[str, Any] | None) -> bool:
    """判断当前命中是否为适合「一键活动化」的 3D 气缸 / 滑块 / 导轨类标准件。"""
    if not isinstance(match, dict):
        return False
    raw_path = str(match.get('path') or '').strip()
    suffix = str(match.get('suffix') or (Path(raw_path).suffix if raw_path else '')).strip().lower()
    if suffix not in _CAD_SUFFIXES:
        return False
    hay_parts = [
        str(match.get('name') or ''),
        str(match.get('stem') or ''),
        str(match.get('category') or ''),
        str(match.get('norm_code') or ''),
    ]
    if isinstance(item, dict):
        hay_parts.extend([
            str(item.get('code') or ''),
            str(item.get('name') or ''),
            str(item.get('category') or ''),
        ])
    hay = ' '.join(hay_parts).casefold()
    return any(tok in hay for tok in _MOBILIZABLE_HINTS)


def _reveal_in_explorer(path: str | Path) -> bool:
    """在系统文件管理器中打开所在目录并高亮选中目标文件。"""
    p = Path(str(path)).expanduser()
    if not p.exists():
        parent = p.parent
        if not parent.exists():
            return False
        p = parent
    resolved = p.resolve()
    if sys.platform == 'win32':
        if resolved.is_file():
            subprocess.Popen(['explorer', f'/select,{resolved}'], shell=False)
        else:
            os.startfile(str(resolved))
        return True
    if sys.platform == 'darwin':
        cmd = ['open', '-R', str(resolved)] if resolved.is_file() else ['open', str(resolved)]
        subprocess.Popen(cmd, shell=False)
        return True
    target = resolved.parent if resolved.is_file() else resolved
    subprocess.Popen(['xdg-open', str(target)], shell=False)
    return True


def _open_with_solidworks(path: str | Path, *, ctx: Any = None) -> tuple[bool, str]:
    """用本机 SolidWorks 或系统默认关联安全打开 3D 模型文件（不阻塞 UI）。"""
    p = Path(str(path)).expanduser()
    if not p.is_file():
        return False, f'文件不存在：{p}'
    resolved = p.resolve()
    sw_exe = str(getattr(ctx, 'sw_exe', '') or '').strip() if ctx is not None else ''
    if sw_exe:
        try:
            sw_path = Path(sw_exe).expanduser()
            if sw_path.is_file() and sw_path.name.casefold() == 'sldworks.exe':
                subprocess.Popen([str(sw_path), str(resolved)], shell=False)
                return True, f'已使用 SolidWorks 打开：{resolved.name}'
        except Exception:
            pass
    if sys.platform == 'win32':
        os.startfile(str(resolved))
        return True, f'已调用系统关联打开：{resolved.name}'
    cmd = 'open' if sys.platform == 'darwin' else 'xdg-open'
    subprocess.Popen([cmd, str(resolved)], shell=False)
    return True, f'已打开：{resolved.name}'


def _launch_external_tool(launcher_path: str | Path) -> tuple[bool, str]:
    """启动外部 3D 目录程序（如 AirTAC cdstart.exe），工作目录切至其所在目录。"""
    p = Path(str(launcher_path)).expanduser()
    if not p.is_file():
        return False, f'未找到启动程序：{p}'
    resolved = p.resolve()
    if sys.platform == 'win32':
        subprocess.Popen([str(resolved)], cwd=str(resolved.parent), shell=False)
        return True, f'已启动：{resolved.name}'
    cmd = 'open' if sys.platform == 'darwin' else 'xdg-open'
    subprocess.Popen([cmd, str(resolved)], cwd=str(resolved.parent), shell=False)
    return True, f'已启动：{resolved.name}'


def _adapt_search_hits_to_items(
    query: str,
    hits: Sequence[dict[str, Any]],
    *,
    backend: Any,
) -> list[dict[str, Any]]:
    """将 `search_local_accessories` 结果统一转换为表格与详情卡通用的条目结构。"""
    q_clean = str(query or '').strip()
    items: list[dict[str, Any]] = []
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        kind = str(hit.get('kind') or 'local_3d')
        status = 'local_ready' if kind == 'local_3d' else 'template_or_alt'
        status_label = _STATUS_META[status][0]
        stem = str(hit.get('stem') or hit.get('name') or hit.get('norm_code') or q_clean or '标准件').strip()
        norm_code = str(hit.get('norm_code') or stem).strip()
        cat = str(hit.get('category') or '标准件').strip()
        lookup_q = q_clean or norm_code or stem
        try:
            online_links = list(backend.build_online_lookup_links(lookup_q, category=cat))
        except Exception:
            online_links = []
        items.append({
            'code': norm_code or stem,
            'name': str(hit.get('name') or stem),
            'category': cat,
            'quantity': 1,
            'source_text': '',
            'status': status,
            'status_label': status_label,
            'best_match': dict(hit),
            'matches': [dict(hit)],
            'online_links': online_links,
            'mounting_hint': '',
        })

    if not items and q_clean:
        try:
            norm = backend.normalize_model_code(q_clean) or q_clean
        except Exception:
            norm = q_clean.upper()
        try:
            online_links = list(backend.build_online_lookup_links(q_clean))
        except Exception:
            online_links = []
        items.append({
            'code': norm,
            'name': q_clean,
            'category': '外购标准件',
            'quantity': 1,
            'source_text': '',
            'status': 'missing',
            'status_label': _STATUS_META['missing'][0],
            'best_match': None,
            'matches': [],
            'online_links': online_links,
            'mounting_hint': '',
        })
    return items


def _adapt_index_browse_items(index: dict[str, Any], *, backend: Any, limit: int = 60) -> list[dict[str, Any]]:
    """无指定查询/图纸时，展示本机标准件库精选浏览列表（现成 3D 优先）。"""
    entries = list(index.get('entries') or ())
    local_first = [e for e in entries if e.get('kind') == 'local_3d']
    others = [e for e in entries if e.get('kind') != 'local_3d']
    picked = (local_first + others)[:max(1, int(limit))]
    items: list[dict[str, Any]] = []
    for ent in picked:
        kind = str(ent.get('kind') or 'local_3d')
        status = 'local_ready' if kind == 'local_3d' else 'template_or_alt'
        stem = str(ent.get('stem') or ent.get('name') or '标准件').strip()
        norm_code = str(ent.get('norm_code') or stem).strip()
        cat = str(ent.get('category') or '标准件').strip()
        try:
            links = list(backend.build_online_lookup_links(norm_code or stem, category=cat))
        except Exception:
            links = []
        hit = {
            **ent,
            'score': 1.0,
            'match_level': 'local_3d' if status == 'local_ready' else 'parametric_template',
            'match_reason': str(ent.get('library_label') or '本机库现成模型'),
        }
        items.append({
            'code': norm_code or stem,
            'name': str(ent.get('name') or stem),
            'category': cat,
            'quantity': 1,
            'source_text': '',
            'status': status,
            'status_label': _STATUS_META[status][0],
            'best_match': hit,
            'matches': [hit],
            'online_links': links,
            'mounting_hint': '',
        })
    return items


def _summarize_items(items: Sequence[dict[str, Any]]) -> dict[str, int]:
    local_ready = sum(1 for it in items if it.get('status') == 'local_ready')
    template_or_alt = sum(1 for it in items if it.get('status') == 'template_or_alt')
    missing = sum(1 for it in items if it.get('status') == 'missing')
    return {
        'total': len(items),
        'local_ready': local_ready,
        'template_or_alt': template_or_alt,
        'missing': missing,
    }


class AccessoryFinderDialog:
    """Apple macOS Pro × Liquid Glass 风格「选型配件与 3D 模型查找」独立窗口控制器。"""

    def __init__(
        self,
        parent: Any,
        *,
        ctx: Any = None,
        tokens: dict[str, str] | None = None,
        family: str = 'Microsoft YaHei UI',
        mono_family: str = 'Cascadia Mono',
        initial_dxf: str | Path | None = None,
        initial_query: str = '',
        initial_bom_rows: Sequence[dict[str, Any]] | None = None,
        modal: bool = False,
    ) -> None:
        import tkinter as tk
        from tkinter import ttk
        from ui.apple_ui import apply_dwm_chrome, is_dark_hex, present_modal_dialog, resolve_toplevel, run_modal_wait
        from ui.workbench_context import get_palette

        self.tk = tk
        self.ttk = ttk
        self.parent = parent
        self.ctx = ctx
        self.tokens = dict(tokens) if tokens is not None else get_palette('light')
        self.family = family
        self.mono_family = mono_family
        self._modal = bool(modal)
        self._dark_mode = is_dark_hex(self._c('BG'))
        self._style_prefix = 'AccFinderDark' if self._dark_mode else 'AccFinderLight'

        # 业务状态
        self._extra_roots: list[str] = []
        self._index: dict[str, Any] | None = None
        self._mode: str = 'browse'  # 'browse' | 'search' | 'dxf' | 'bom'
        self._current_dxf: str = str(initial_dxf).strip() if initial_dxf else ''
        self._current_bom_rows: list[dict[str, Any]] = [dict(r) for r in (initial_bom_rows or ())]
        self._active_filter: str = 'all'
        self.items: list[dict[str, Any]] = []
        self._visible_items: list[dict[str, Any]] = []
        self._item_by_iid: dict[str, dict[str, Any]] = {}
        self.selected_item: dict[str, Any] | None = None
        self._selected_match_idx: int = 0
        self._last_selected_code: str = ''

        # 异步后台任务队列与防竞态 token
        self._queue: Queue[tuple[int, str, Any, Exception | None]] = Queue()
        self._job_token: int = 0
        self._busy_count: int = 0
        self._poll_after_id: str | None = None

        # Tk 窗口初始化
        self.window = tk.Toplevel(parent)
        self.window.title('选型配件与 3D 模型查找')
        self.window.configure(bg=self._c('BG'))
        self.window._controller = self  # type: ignore[attr-defined]

        top = resolve_toplevel(parent)
        if top is not None:
            try:
                self.window.transient(top)
            except Exception:
                pass

        self._setup_scoped_ttk_styles()

        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(2, weight=1)

        # Tk 变量
        self.search_var = tk.StringVar(value=str(initial_query or '').strip())
        self.subtitle_var = tk.StringVar(value='正在连接本机标准件库索引…')
        self.lib_badge_var = tk.StringVar(value='正在扫描本机库…')
        self.list_title_var = tk.StringVar(value='配件与 3D 模型命中清单')
        self.status_var = tk.StringVar(value='就绪 · 支持按型号/名称检索或导入 DXF / 选型清单')
        self.detail_title_var = tk.StringVar(value='未选中配件')
        self.detail_status_var = tk.StringVar(value='待选择')
        self.detail_meta_var = tk.StringVar(value='在左侧列表点选任意配件，右侧即时展示本地 3D 与一键下载/入库操作。')
        self.detail_source_var = tk.StringVar(value='')
        self.detail_mount_var = tk.StringVar(value='')
        self.match_path_var = tk.StringVar(value='')
        self.match_reason_var = tk.StringVar(value='')

        self._lib_badge_ready = False
        self._detail_status_tone = 'neutral'
        self._online_highlight = False
        self._filter_buttons: dict[str, Any] = {}
        self._online_link_buttons: list[Any] = []
        self._context_action_buttons: list[Any] = []

        # 构建三大区域：顶部页头 / 单行搜索卡 / 60%-40% Bento 双栏
        self._build_header()
        self._build_search_bar()
        self._build_bento_body()

        self.window.protocol('WM_DELETE_WINDOW', self.close)
        self.window.bind('<Escape>', lambda _e: self.close())
        self.window.bind('<Destroy>', self._on_destroy, add='+')

        self._fit_window_geometry()

        # 启动首次异步加载（优先级：initial_dxf -> initial_bom_rows -> initial_query -> browse）
        if self._current_dxf:
            self._mode = 'dxf'
            self.load_dxf(self._current_dxf)
        elif self._current_bom_rows:
            self._mode = 'bom'
            self.load_bom_rows(self._current_bom_rows)
        elif self.search_var.get().strip():
            self._mode = 'search'
            self.run_search(self.search_var.get().strip())
        else:
            self._mode = 'browse'
            self._start_initial_browse()

        theme_name = 'dark' if self._dark_mode else 'light'
        if self._modal:
            run_modal_wait(
                self.window,
                parent,
                focus_widget=self.search_entry,
                theme_name=theme_name,
                palette=self.tokens,
            )
        else:
            present_modal_dialog(
                self.window,
                parent,
                focus_widget=self.search_entry,
                modal=False,
                theme_name=theme_name,
                palette=self.tokens,
            )
            apply_dwm_chrome(self.window, theme_name, self.tokens)

    # ------------------------------------------------------------------
    # 生命周期与辅助工具
    # ------------------------------------------------------------------
    def _is_alive(self) -> bool:
        try:
            return bool(self.window is not None and self.window.winfo_exists())
        except Exception:
            return False

    def is_busy(self) -> bool:
        return self._busy_count > 0

    def close(self) -> None:
        self._cancel_poll()
        if self._is_alive():
            try:
                self.window.destroy()
            except Exception:
                pass

    def _on_destroy(self, event: Any = None) -> None:
        if event is not None and getattr(event, 'widget', None) is not self.window:
            return
        self._cancel_poll()

    def _cancel_poll(self) -> None:
        aid = self._poll_after_id
        if aid is not None:
            self._poll_after_id = None
            try:
                if self.window is not None and self.window.winfo_exists():
                    self.window.after_cancel(aid)
            except Exception:
                pass

    def _fit_window_geometry(self) -> None:
        try:
            self.window.update_idletasks()
            sw = int(self.window.winfo_screenwidth())
            sh = int(self.window.winfo_screenheight())
            max_w = max(920, sw - 60)
            max_h = max(620, sh - 70)
            init_w = min(1080, max_w)
            init_h = min(720, max_h)
            self.window.geometry(f'{init_w}x{init_h}')
            self.window.minsize(min(900, max_w), min(580, max_h))
        except Exception:
            self.window.geometry('1080x720')
            self.window.minsize(900, 580)

    def _collect_extra_roots(self) -> tuple[str, ...]:
        roots: list[str] = []
        seen: set[str] = set()

        def _add(raw: Any) -> None:
            s = str(raw or '').strip()
            if not s:
                return
            try:
                p = Path(s).expanduser()
                if not p.is_dir():
                    return
                resolved = str(p.resolve())
            except OSError:
                return
            key = resolved.casefold()
            if key not in seen:
                seen.add(key)
                roots.append(resolved)

        if self.ctx is not None:
            _add(getattr(self.ctx, 'standard_library', ''))
        for r in self._extra_roots:
            _add(r)
        return tuple(roots)

    # ------------------------------------------------------------------
    # 色彩、独立 ttk 样式与 Liquid Glass 控件工厂
    # ------------------------------------------------------------------
    def _c(self, key: str) -> str:
        if key in self.tokens:
            return self.tokens[key]
        if key == 'STRIPE':
            return self.tokens.get('SURFACE2', '#F5F5F7')
        if key == 'NAV_TRACK':
            return '#232327' if self._dark_mode else '#E8E8EE'
        if key == 'NAV_ACTIVE':
            return '#333338' if self._dark_mode else '#FDFDFF'
        if key == 'NAV_HOVER':
            return '#2A2A2F' if self._dark_mode else '#ECECF2'
        return self.tokens.get('SURFACE', '#FFFFFF')

    def _blend(self, c1_hex: str, c2_hex: str, ratio: float) -> str:
        from ui.apple_ui import blend_rgb, hex_to_rgb, rgb_to_hex

        return rgb_to_hex(blend_rgb(hex_to_rgb(c1_hex), hex_to_rgb(c2_hex), ratio))

    def _setup_scoped_ttk_styles(self) -> None:
        style = self.ttk.Style(self.window)
        try:
            if style.theme_use() in ('vista', 'xpnative', 'winnative'):
                style.theme_use('clam')
        except Exception:
            pass
        pfx = self._style_prefix
        surface = self._c('SURFACE')
        surface2 = self._c('SURFACE2')
        surface3 = self._c('SURFACE3')
        line = self._c('LINE')
        line_strong = self._c('LINE_STRONG')
        ink = self._c('INK')
        ink2 = self._c('INK2')
        ink3 = self._c('INK3')
        accent = self._c('ACCENT')
        accent_soft = self._c('ACCENT_SOFT')

        style.configure(
            f'{pfx}.Treeview',
            rowheight=32,
            background=surface,
            fieldbackground=surface,
            foreground=ink,
            borderwidth=0,
            bordercolor=line,
            lightcolor=line,
            darkcolor=line,
            relief='flat',
            font=(self.family, 9),
        )
        style.configure(
            f'{pfx}.Treeview.Heading',
            font=(self.family, 8, 'bold'),
            background=surface2,
            foreground=ink2,
            bordercolor=line,
            lightcolor=surface2,
            darkcolor=surface2,
            relief='flat',
            padding=(6, 6),
        )
        style.map(
            f'{pfx}.Treeview',
            background=[('selected', accent_soft)],
            foreground=[('selected', ink)],
        )
        style.map(
            f'{pfx}.Treeview.Heading',
            background=[('active', surface2)],
            foreground=[('active', ink)],
        )

        style.configure(
            f'{pfx}.TEntry',
            fieldbackground=surface2,
            background=surface,
            foreground=ink,
            insertcolor=ink,
            bordercolor=line_strong,
            lightcolor=line,
            darkcolor=line,
            padding=(10, 6),
            font=(self.family, 10),
        )
        style.map(
            f'{pfx}.TEntry',
            bordercolor=[('focus', accent)],
            fieldbackground=[('focus', surface), ('disabled', surface3)],
        )

        style.configure(
            f'{pfx}.Vertical.TScrollbar',
            background=line_strong,
            troughcolor=surface,
            borderwidth=0,
            arrowsize=9,
        )
        style.map(f'{pfx}.Vertical.TScrollbar', background=[('active', ink3)])

    def _glass_card(self, parent: Any, *, padx: int = 14, pady: int = 12, radius: int = 14) -> Any:
        from ui.apple_ui import attach_glass_bg, is_dark_hex

        box = self.tk.Frame(parent, bg=self._c('BG'), highlightthickness=0, bd=0, padx=padx, pady=pady)
        attach_glass_bg(
            box,
            radius=radius,
            fill_getter=lambda: self._c('SURFACE'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: self._c('BG'),
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=True,
            top_highlight=True,
            shadow_pad=3,
        )
        return box

    def _rounded_panel(
        self,
        parent: Any,
        *,
        fill_getter: Callable[[], str],
        border_getter: Callable[[], str],
        parent_bg_getter: Callable[[], str],
        radius: int = 11,
        padx: int = 12,
        pady: int = 10,
        shadow: bool = False,
        top_highlight: bool = True,
        shadow_pad: int = 1,
    ) -> Any:
        from ui.apple_ui import attach_glass_bg, is_dark_hex

        box = self.tk.Frame(
            parent,
            bg=parent_bg_getter(),
            highlightthickness=0,
            bd=0,
            padx=padx,
            pady=pady,
        )
        attach_glass_bg(
            box,
            radius=radius,
            fill_getter=fill_getter,
            border_getter=border_getter,
            parent_bg_getter=parent_bg_getter,
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=shadow,
            top_highlight=top_highlight,
            shadow_pad=shadow_pad,
        )
        return box

    def _pill_btn(
        self,
        parent: Any,
        text: str,
        command: Callable[[], Any],
        *,
        variant: str = 'chip',
        padx: int = 12,
        pady: int = 5,
        size: int = 9,
        radius: float | None = None,
        bold: bool | None = None,
    ) -> Any:
        from ui.pill_button import PillButton

        t = self.tokens
        accent_rim = self._blend(self._c('ACCENT'), self._c('SURFACE'), 0.45)
        soft_accent_hover = self._blend(self._c('ACCENT_SOFT'), self._c('ACCENT'), 0.14)
        soft_accent_press = self._blend(self._c('ACCENT_SOFT'), self._c('ACCENT'), 0.24)
        warn_rim = self._blend(self._c('WARN_BORDER'), self._c('SURFACE'), 0.35)
        glass_style: str | None = 'clear'

        if variant == 'primary':
            bg, fg, hover, pressed, border = (
                self._c('BTN_BG'), self._c('BTN_INK'), self._c('BTN_HOVER'), self._c('BTN_PRESSED'), self._c('BTN_BG'),
            )
            glass_style = 'primary'
            is_bold = True if bold is None else bold
        elif variant in {'accent', 'soft_accent'}:
            bg, fg, hover, pressed, border = (
                self._c('ACCENT_SOFT'), self._c('ACCENT'), soft_accent_hover, soft_accent_press, accent_rim,
            )
            is_bold = True if bold is None else bold
        elif variant == 'warn_accent':
            bg, fg, hover, pressed, border = (
                self._c('WARN_SOFT'), self._c('WARN'), self._c('SURFACE2'), self._c('SURFACE3'), warn_rim,
            )
            is_bold = True if bold is None else bold
        elif variant == 'quiet_chip':
            bg, fg, hover, pressed, border = (
                self._c('SURFACE2'), self._c('INK2'), self._c('SURFACE3'), self._c('LINE'), self._c('LINE'),
            )
            is_bold = False if bold is None else bold
        elif variant == 'segment_active':
            bg, fg, hover, pressed, border = (
                self._c('NAV_ACTIVE'), self._c('ACCENT'), self._c('NAV_ACTIVE'), self._c('SURFACE3'), self._c('LINE'),
            )
            glass_style = 'segment_active'
            is_bold = True if bold is None else bold
        elif variant == 'segment_idle':
            bg, fg, hover, pressed, border = (
                self._c('NAV_TRACK'), self._c('INK2'), self._c('NAV_HOVER'), self._c('NAV_ACTIVE'), self._c('NAV_TRACK'),
            )
            glass_style = 'flat'
            is_bold = False if bold is None else bold
        else:
            bg, fg, hover, pressed, border = (
                self._c('SURFACE2'), self._c('INK'), self._c('ACCENT_SOFT'), self._c('SURFACE3'), self._c('LINE_STRONG'),
            )
            is_bold = False if bold is None else bold

        btn = PillButton(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            disabledforeground=self._c('INK3'),
            relief='flat',
            bd=0,
            highlightthickness=0,
            highlightbackground=border,
            highlightcolor=self._c('ACCENT'),
            padx=padx,
            pady=pady,
            cursor='hand2',
            font=(self.family, size, 'bold' if is_bold else 'normal'),
            takefocus=True,
            theme_getter=lambda k, _t=t: _t.get(k, self._c(k)),
        )
        btn._sw_border = border
        btn._sw_glass_style = glass_style
        if radius is not None:
            btn._sw_radius = radius
        btn._idle_bg = bg
        btn._hover_bg = hover
        btn._pressed_bg = pressed
        btn._inside = False

        def enabled() -> bool:
            try:
                return bool(btn.winfo_exists()) and str(btn.cget('state')) != 'disabled'
            except Exception:
                return False

        def set_bg(color: str) -> None:
            try:
                if btn.winfo_exists() and str(btn.cget('bg')) != str(color):
                    btn.configure(bg=color)
            except Exception:
                pass

        btn.bind('<Enter>', lambda _e: (setattr(btn, '_inside', True), enabled() and set_bg(btn._hover_bg)))
        btn.bind('<Leave>', lambda _e: (setattr(btn, '_inside', False), enabled() and set_bg(btn._idle_bg)))
        btn.bind('<ButtonPress-1>', lambda _e: enabled() and set_bg(btn._pressed_bg))
        btn.bind('<ButtonRelease-1>', lambda _e: enabled() and set_bg(btn._hover_bg if btn._inside else btn._idle_bg))
        return btn

    def _restyle_pill_btn(self, btn: Any, variant: str, *, size: int = 8) -> None:
        """切换已有 PillButton 的视觉变体（例如过滤分段或主按钮高亮切换）。"""
        accent_rim = self._blend(self._c('ACCENT'), self._c('SURFACE'), 0.45)
        soft_accent_hover = self._blend(self._c('ACCENT_SOFT'), self._c('ACCENT'), 0.14)
        soft_accent_press = self._blend(self._c('ACCENT_SOFT'), self._c('ACCENT'), 0.24)
        if variant == 'primary':
            bg, fg, hover, pressed, border, gstyle, is_bold = (
                self._c('BTN_BG'), self._c('BTN_INK'), self._c('BTN_HOVER'), self._c('BTN_PRESSED'),
                self._c('BTN_BG'), 'primary', True,
            )
        elif variant in {'accent', 'soft_accent'}:
            bg, fg, hover, pressed, border, gstyle, is_bold = (
                self._c('ACCENT_SOFT'), self._c('ACCENT'), soft_accent_hover, soft_accent_press,
                accent_rim, 'clear', True,
            )
        elif variant == 'segment_active':
            bg, fg, hover, pressed, border, gstyle, is_bold = (
                self._c('NAV_ACTIVE'), self._c('ACCENT'), self._c('NAV_ACTIVE'), self._c('SURFACE3'),
                self._c('LINE'), 'segment_active', True,
            )
        elif variant == 'segment_idle':
            bg, fg, hover, pressed, border, gstyle, is_bold = (
                self._c('NAV_TRACK'), self._c('INK2'), self._c('NAV_HOVER'), self._c('NAV_ACTIVE'),
                self._c('NAV_TRACK'), 'flat', False,
            )
        else:
            bg, fg, hover, pressed, border, gstyle, is_bold = (
                self._c('SURFACE2'), self._c('INK'), self._c('ACCENT_SOFT'), self._c('SURFACE3'),
                self._c('LINE_STRONG'), 'clear', False,
            )
        btn._idle_bg = bg
        btn._hover_bg = hover
        btn._pressed_bg = pressed
        btn._sw_border = border
        btn._sw_glass_style = gstyle
        btn._sw_dirty = True
        btn.configure(
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            highlightbackground=border,
            font=(self.family, size, 'bold' if is_bold else 'normal'),
        )

    def _set_btn_enabled(self, btn: Any, enabled: bool) -> None:
        target = 'normal' if enabled else 'disabled'
        try:
            if btn is not None and btn.winfo_exists() and str(btn.cget('state')) != target:
                btn.configure(state=target)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # UI 构建：0 页头 / 1 单行搜索卡 / 2 左右 60%-40% Bento 双栏
    # ------------------------------------------------------------------
    def _build_header(self) -> None:
        tk = self.tk
        bg = self._c('BG')

        header = tk.Frame(self.window, bg=bg)
        header.grid(row=0, column=0, sticky='ew', padx=14, pady=(12, 6))
        header.columnconfigure(0, weight=1)

        title_col = tk.Frame(header, bg=bg)
        title_col.grid(row=0, column=0, sticky='w')
        tk.Label(
            title_col,
            text='选型配件与 3D 模型查找',
            bg=bg,
            fg=self._c('INK'),
            font=(self.family, 14, 'bold'),
            anchor='w',
        ).pack(anchor='w')
        self.subtitle_label = tk.Label(
            title_col,
            textvariable=self.subtitle_var,
            bg=bg,
            fg=self._c('INK2'),
            font=(self.family, 9),
            anchor='w',
        )
        self.subtitle_label.pack(anchor='w', pady=(2, 0))

        def _badge_fill() -> str:
            return self._c('OK_SOFT') if self._lib_badge_ready else self._c('SURFACE2')

        def _badge_border() -> str:
            if self._lib_badge_ready:
                return self._blend(self._c('OK'), self._c('BG'), 0.48)
            return self._c('LINE_STRONG')

        self._lib_badge_panel = self._rounded_panel(
            header,
            fill_getter=_badge_fill,
            border_getter=_badge_border,
            parent_bg_getter=lambda: self._c('BG'),
            radius=13,
            padx=12,
            pady=5,
            shadow=False,
            top_highlight=True,
            shadow_pad=0,
        )
        self._lib_badge_panel.grid(row=0, column=1, sticky='e', padx=(12, 0))
        self._lib_badge_lbl = tk.Label(
            self._lib_badge_panel,
            textvariable=self.lib_badge_var,
            bg=_badge_fill(),
            fg=self._c('INK2'),
            font=(self.family, 8, 'bold'),
            cursor='hand2',
        )
        self._lib_badge_lbl.pack()
        self._lib_badge_lbl.bind('<Button-1>', lambda _e: self.open_library_settings_dialog())

    def _build_search_bar(self) -> None:
        tk, ttk = self.tk, self.ttk
        pfx = self._style_prefix

        search_card = self._glass_card(self.window, padx=14, pady=9, radius=13)
        search_card.grid(row=1, column=0, sticky='ew', padx=14, pady=(0, 8))
        search_card.columnconfigure(0, weight=1)

        row = tk.Frame(search_card, bg=self._c('SURFACE'))
        row.grid(row=0, column=0, sticky='ew')
        row.columnconfigure(1, weight=1)

        tk.Label(
            row,
            text='型号 / 名称',
            bg=self._c('SURFACE'),
            fg=self._c('INK2'),
            font=(self.family, 9, 'bold'),
        ).grid(row=0, column=0, sticky='w', padx=(0, 8))

        self.search_entry = ttk.Entry(
            row,
            textvariable=self.search_var,
            style=f'{pfx}.TEntry',
        )
        self.search_entry.grid(row=0, column=1, sticky='ew', padx=(0, 8))
        self.search_entry.bind('<Return>', lambda _e: self.run_search())

        self.search_btn = self._pill_btn(
            row,
            '搜索',
            self.run_search,
            variant='primary',
            padx=16,
            pady=5,
            size=9,
        )
        self.search_btn.grid(row=0, column=2, padx=(0, 6))

        self.dxf_btn = self._pill_btn(
            row,
            '从 DXF 提取配件…',
            self.choose_dxf_file,
            variant='accent',
            padx=12,
            pady=5,
            size=9,
        )
        self.dxf_btn.grid(row=0, column=3, padx=(0, 6))

        self.refresh_btn = self._pill_btn(
            row,
            '刷新索引',
            self.refresh_index,
            variant='chip',
            padx=11,
            pady=5,
            size=8,
        )
        self.refresh_btn.grid(row=0, column=4, padx=(0, 6))

        self.settings_btn = self._pill_btn(
            row,
            '本机库设置…',
            self.open_library_settings_dialog,
            variant='quiet_chip',
            padx=11,
            pady=5,
            size=8,
        )
        self.settings_btn.grid(row=0, column=5)

    def _build_bento_body(self) -> None:
        tk, ttk = self.tk, self.ttk
        pfx = self._style_prefix

        body = tk.Frame(self.window, bg=self._c('BG'))
        body.grid(row=2, column=0, sticky='nsew', padx=14, pady=(0, 12))
        # 62% / 38% Apple Bento 比例：保证 1080x720 下左表 5 列零截断、右卡完整舒展
        body.columnconfigure(0, weight=62, uniform='acc_bento')
        body.columnconfigure(1, weight=38, uniform='acc_bento')
        body.rowconfigure(0, weight=1)

        # ---------------- 左侧 62% 主表卡片 ----------------
        left_card = self._glass_card(body, padx=10, pady=10, radius=14)
        left_card.grid(row=0, column=0, sticky='nsew', padx=(0, 10))
        left_card.columnconfigure(0, weight=1)
        left_card.rowconfigure(1, weight=1)

        lhead = tk.Frame(left_card, bg=self._c('SURFACE'))
        lhead.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        lhead.columnconfigure(0, weight=1)

        tk.Label(
            lhead,
            textvariable=self.list_title_var,
            bg=self._c('SURFACE'),
            fg=self._c('INK'),
            font=(self.family, 10, 'bold'),
            anchor='w',
        ).grid(row=0, column=0, sticky='w')

        # 紧凑过滤分段胶囊轨道
        filter_track = self._rounded_panel(
            lhead,
            fill_getter=lambda: self._c('NAV_TRACK'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: self._c('SURFACE'),
            radius=10,
            padx=3,
            pady=3,
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        filter_track.grid(row=0, column=1, sticky='e')
        for idx, (fkey, flbl) in enumerate(_FILTER_CHOICES):
            fb = self._pill_btn(
                filter_track,
                flbl,
                lambda k=fkey: self.set_filter(k),
                variant='segment_active' if fkey == 'all' else 'segment_idle',
                padx=8,
                pady=2,
                size=8,
                radius=8,
            )
            fb.pack(side='left', padx=(0 if idx == 0 else 2, 0))
            self._filter_buttons[fkey] = fb

        tree_wrap = tk.Frame(left_card, bg=self._c('SURFACE'))
        tree_wrap.grid(row=1, column=0, sticky='nsew')
        tree_wrap.columnconfigure(0, weight=1)
        tree_wrap.rowconfigure(0, weight=1)

        cols = ('model', 'category', 'qty', 'status', 'suggestion')
        self.tree = ttk.Treeview(
            tree_wrap,
            columns=cols,
            show='headings',
            selectmode='browse',
            style=f'{pfx}.Treeview',
        )
        col_specs = (
            ('model', '型号 / 配件', 152, 'w', True),
            ('category', '品类', 116, 'w', False),
            ('qty', '数量', 46, 'center', False),
            ('status', '3D 状态', 112, 'w', False),
            ('suggestion', '本地命中 / 建议', 186, 'w', True),
        )
        for ck, ct, cw, anchor, stretch in col_specs:
            self.tree.heading(ck, text=ct, anchor=anchor)
            self.tree.column(ck, width=cw, minwidth=min(cw, 44), anchor=anchor, stretch=stretch)
        self.tree.grid(row=0, column=0, sticky='nsew')

        t_scroll = ttk.Scrollbar(
            tree_wrap,
            orient='vertical',
            command=self.tree.yview,
            style=f'{pfx}.Vertical.TScrollbar',
        )
        t_scroll.grid(row=0, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=t_scroll.set)

        self.tree.tag_configure('local_ready', foreground=self._c('OK'))
        self.tree.tag_configure('template_or_alt', foreground=self._c('ACCENT'))
        self.tree.tag_configure('missing', foreground=self._c('WARN'))
        self.tree.tag_configure('stripe', background=self._c('STRIPE'))

        self.tree.bind('<<TreeviewSelect>>', self._on_tree_select)
        self.tree.bind('<Double-1>', self._on_tree_double_click)

        # 左卡底部轻提示栏
        lfoot = tk.Frame(left_card, bg=self._c('SURFACE'))
        lfoot.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        tk.Label(
            lfoot,
            textvariable=self.status_var,
            bg=self._c('SURFACE'),
            fg=self._c('INK3'),
            font=(self.family, 8),
            anchor='w',
        ).pack(side='left', fill='x', expand=True)

        # ---------------- 右侧 38% 详情与一键操作卡 ----------------
        right_card = self._glass_card(body, padx=10, pady=10, radius=14)
        right_card.grid(row=0, column=1, sticky='nsew')
        right_card.columnconfigure(0, weight=1)
        right_card.rowconfigure(0, weight=1)

        self._detail_canvas = tk.Canvas(
            right_card,
            bg=self._c('SURFACE'),
            highlightthickness=0,
            bd=0,
        )
        self._detail_canvas.grid(row=0, column=0, sticky='nsew')
        d_scroll = ttk.Scrollbar(
            right_card,
            orient='vertical',
            command=self._detail_canvas.yview,
            style=f'{pfx}.Vertical.TScrollbar',
        )
        d_scroll.grid(row=0, column=1, sticky='ns')
        self._detail_canvas.configure(yscrollcommand=d_scroll.set)

        self._detail_body = tk.Frame(self._detail_canvas, bg=self._c('SURFACE'), padx=4, pady=2)
        self._detail_body.columnconfigure(0, weight=1)
        self._detail_win = self._detail_canvas.create_window((0, 0), window=self._detail_body, anchor='nw')

        def _sync_detail_width(event: Any) -> None:
            w = max(240, int(event.width))
            self._detail_canvas.itemconfigure(self._detail_win, width=w)
            wrap_px = max(200, w - 36)
            for lbl in (
                self._detail_meta_lbl,
                self._detail_source_lbl,
                self._detail_mount_lbl,
                self._match_path_lbl,
                self._match_reason_lbl,
            ):
                try:
                    lbl.configure(wraplength=wrap_px)
                except Exception:
                    pass

        self._detail_canvas.bind('<Configure>', _sync_detail_width, add='+')
        self._detail_body.bind(
            '<Configure>',
            lambda _e: self._detail_canvas.configure(scrollregion=self._detail_canvas.bbox('all')),
            add='+',
        )
        self._bind_detail_wheel(self._detail_canvas)
        self._bind_detail_wheel(self._detail_body)

        self._build_detail_sections(self._detail_body)

    def _bind_detail_wheel(self, widget: Any) -> None:
        def _on_wheel(event: Any) -> None:
            if not self._is_alive():
                return
            delta = getattr(event, 'delta', 0)
            if delta:
                self._detail_canvas.yview_scroll(int(-1 * (delta / 120)), 'units')

        widget.bind('<MouseWheel>', _on_wheel, add='+')

    def _build_detail_sections(self, parent: Any) -> None:
        tk = self.tk
        surf = self._c('SURFACE')

        # 1. 配件身份头 + 状态胶囊
        id_row = tk.Frame(parent, bg=surf)
        id_row.pack(fill='x', pady=(0, 4))
        id_row.columnconfigure(0, weight=1)

        tk.Label(
            id_row,
            textvariable=self.detail_title_var,
            bg=surf,
            fg=self._c('INK'),
            font=(self.family, 12, 'bold'),
            anchor='w',
            justify='left',
        ).grid(row=0, column=0, sticky='w', padx=(0, 8))

        def _st_fill() -> str:
            return {
                'ok': self._c('OK_SOFT'),
                'accent': self._c('ACCENT_SOFT'),
                'warn': self._c('WARN_SOFT'),
            }.get(self._detail_status_tone, self._c('SURFACE2'))

        def _st_border() -> str:
            return {
                'ok': self._blend(self._c('OK'), surf, 0.45),
                'accent': self._blend(self._c('ACCENT'), surf, 0.45),
                'warn': self._blend(self._c('WARN_BORDER'), surf, 0.40),
            }.get(self._detail_status_tone, self._c('LINE_STRONG'))

        self._detail_status_pill = self._rounded_panel(
            id_row,
            fill_getter=_st_fill,
            border_getter=_st_border,
            parent_bg_getter=lambda: surf,
            radius=10,
            padx=9,
            pady=3,
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        self._detail_status_pill.grid(row=0, column=1, sticky='e')
        self._detail_status_lbl = tk.Label(
            self._detail_status_pill,
            textvariable=self.detail_status_var,
            bg=_st_fill(),
            fg=self._c('INK2'),
            font=(self.family, 8, 'bold'),
        )
        self._detail_status_lbl.pack()

        self._detail_meta_lbl = tk.Label(
            parent,
            textvariable=self.detail_meta_var,
            bg=surf,
            fg=self._c('INK2'),
            font=(self.family, 8),
            anchor='w',
            justify='left',
            wraplength=340,
        )
        self._detail_meta_lbl.pack(fill='x', pady=(0, 6))

        # 2. DXF 原文摘录 / 安装孔位参考区（无数据时自动隐藏）
        self._context_panel = self._rounded_panel(
            parent,
            fill_getter=lambda: self._c('SURFACE2'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: surf,
            radius=10,
            padx=10,
            pady=6,
            shadow=False,
            top_highlight=True,
            shadow_pad=1,
        )
        self._detail_source_lbl = tk.Label(
            self._context_panel,
            textvariable=self.detail_source_var,
            bg=self._c('SURFACE2'),
            fg=self._c('INK'),
            font=(self.mono_family, 8),
            anchor='w',
            justify='left',
            wraplength=320,
        )
        self._detail_mount_lbl = tk.Label(
            self._context_panel,
            textvariable=self.detail_mount_var,
            bg=self._c('SURFACE2'),
            fg=self._c('INK2'),
            font=(self.family, 8),
            anchor='w',
            justify='left',
            wraplength=320,
        )

        # 3. 动态重排容器（本地命中区 vs 网上找模型与归档入库区）
        self._sections_host = tk.Frame(parent, bg=surf)
        self._sections_host.pack(fill='x', expand=True)

        # ---- 区块 A：本地命中与一键操作区 ----
        self._local_section = self._rounded_panel(
            self._sections_host,
            fill_getter=lambda: self._c('SURFACE2'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: surf,
            radius=12,
            padx=10,
            pady=8,
            shadow=False,
            top_highlight=True,
            shadow_pad=1,
        )
        self._local_hdr_lbl = tk.Label(
            self._local_section,
            text='本地 3D 命中与快捷操作',
            bg=self._c('SURFACE2'),
            fg=self._c('INK'),
            font=(self.family, 9, 'bold'),
            anchor='w',
        )
        self._local_hdr_lbl.pack(fill='x', pady=(0, 5))

        self._local_empty_lbl = tk.Label(
            self._local_section,
            text='本机标准件库暂无直接匹配的 3D 模型；可从上方平台下载 STEP 后一键归档入库。',
            bg=self._c('SURFACE2'),
            fg=self._c('INK3'),
            font=(self.family, 8),
            anchor='w',
            justify='left',
            wraplength=320,
        )

        self._local_content = tk.Frame(self._local_section, bg=self._c('SURFACE2'))
        self.match_listbox = tk.Listbox(
            self._local_content,
            height=3,
            bg=self._c('SURFACE'),
            fg=self._c('INK'),
            selectbackground=self._c('ACCENT_SOFT'),
            selectforeground=self._c('INK'),
            activestyle='none',
            relief='flat',
            highlightthickness=1,
            highlightbackground=self._c('LINE'),
            highlightcolor=self._c('ACCENT'),
            font=(self.family, 8),
            exportselection=False,
        )
        self.match_listbox.pack(fill='x', pady=(0, 5))
        self.match_listbox.bind('<<ListboxSelect>>', self._on_match_listbox_select)

        self._match_reason_lbl = tk.Label(
            self._local_content,
            textvariable=self.match_reason_var,
            bg=self._c('SURFACE2'),
            fg=self._c('INK2'),
            font=(self.family, 8),
            anchor='w',
            justify='left',
            wraplength=320,
        )
        self._match_reason_lbl.pack(fill='x')

        self._match_path_lbl = tk.Label(
            self._local_content,
            textvariable=self.match_path_var,
            bg=self._c('SURFACE2'),
            fg=self._c('INK3'),
            font=(self.mono_family, 8),
            anchor='w',
            justify='left',
            wraplength=320,
        )
        self._match_path_lbl.pack(fill='x', pady=(2, 6))

        self._act_row1 = tk.Frame(self._local_content, bg=self._c('SURFACE2'))
        self._act_row1.pack(fill='x')
        self.open_dir_btn = self._pill_btn(
            self._act_row1,
            '打开所在目录',
            self._action_open_folder,
            variant='accent',
            padx=9,
            pady=4,
            size=8,
        )
        self.open_sw_btn = self._pill_btn(
            self._act_row1,
            '用 SolidWorks 打开',
            self._action_open_sw,
            variant='primary',
            padx=9,
            pady=4,
            size=8,
        )
        self.airtac_primary_btn = self._pill_btn(
            self._act_row1,
            '启动 AirTAC 3D 导出…',
            self._action_launch_airtac,
            variant='primary',
            padx=10,
            pady=4,
            size=8,
        )
        self.copy_path_btn = self._pill_btn(
            self._act_row1,
            '复制路径',
            self._action_copy_path,
            variant='chip',
            padx=8,
            pady=4,
            size=8,
        )
        self.open_dir_btn.pack(side='left', padx=(0, 5))
        self.open_sw_btn.pack(side='left', padx=(0, 5))
        self.copy_path_btn.pack(side='left')

        # 上下文专属快捷按钮行（AirTAC 启动 / 一键活动化）
        self._context_actions_row = tk.Frame(self._local_content, bg=self._c('SURFACE2'))

        # ---- 区块 B：网上找模型 & 归档入库区 ----
        def _online_fill() -> str:
            return self._c('WARN_SOFT') if self._online_highlight else self._c('SURFACE2')

        def _online_border() -> str:
            if self._online_highlight:
                return self._blend(self._c('WARN_BORDER'), surf, 0.25)
            return self._c('LINE')

        self._online_section = self._rounded_panel(
            self._sections_host,
            fill_getter=_online_fill,
            border_getter=_online_border,
            parent_bg_getter=lambda: surf,
            radius=12,
            padx=12,
            pady=10,
            shadow=False,
            top_highlight=True,
            shadow_pad=1,
        )
        self._online_hdr_lbl = tk.Label(
            self._online_section,
            text='网上找 3D 模型 & 归档入库',
            bg=_online_fill(),
            fg=self._c('INK'),
            font=(self.family, 9, 'bold'),
            anchor='w',
        )
        self._online_hdr_lbl.pack(fill='x')

        self._online_sub_lbl = tk.Label(
            self._online_section,
            text='一键直达主流工业件平台下载 STEP / SLDPRT，再导入本机标准件库即可永久复用。',
            bg=_online_fill(),
            fg=self._c('INK2'),
            font=(self.family, 8),
            anchor='w',
            justify='left',
            wraplength=320,
        )
        self._online_sub_lbl.pack(fill='x', pady=(2, 8))

        self._online_links_frame = tk.Frame(self._online_section, bg=_online_fill())
        self._online_links_frame.pack(fill='x', pady=(0, 8))
        self._online_links_frame.columnconfigure(0, weight=1, uniform='olinks')
        self._online_links_frame.columnconfigure(1, weight=1, uniform='olinks')

        self.import_model_btn = self._pill_btn(
            self._online_section,
            '导入下载的 3D 入库…',
            self._action_import_model,
            variant='accent',
            padx=14,
            pady=5,
            size=9,
        )
        self.import_model_btn.pack(fill='x')

        # 初始默认顺序：本地命中在上，网上找模型在下
        self._pack_detail_sections(missing_first=False)
        self._render_detail(None)

    def _pack_detail_sections(self, *, missing_first: bool) -> None:
        self._local_section.pack_forget()
        self._online_section.pack_forget()
        self._online_highlight = bool(missing_first)

        obg = self._c('WARN_SOFT') if missing_first else self._c('SURFACE2')
        ofg = self._c('WARN') if missing_first else self._c('INK')
        self._online_hdr_lbl.configure(
            text='本地缺件 · 一键网上找模型并归档入库' if missing_first else '网上找 3D 模型 & 归档入库',
            bg=obg,
            fg=ofg,
        )
        self._online_sub_lbl.configure(bg=obg)
        self._online_links_frame.configure(bg=obg)
        self._restyle_pill_btn(self.import_model_btn, 'primary' if missing_first else 'accent', size=9)
        if hasattr(self._online_section, '_refresh_glass'):
            try:
                self._online_section._refresh_glass()
            except Exception:
                pass

        if missing_first:
            self._online_section.pack(fill='x', pady=(0, 8))
            self._local_section.pack(fill='x', pady=(0, 4))
        else:
            self._local_section.pack(fill='x', pady=(0, 8))
            self._online_section.pack(fill='x', pady=(0, 4))

    # ------------------------------------------------------------------
    # 异步任务调度与队列消费（零阻塞 UI）
    # ------------------------------------------------------------------
    def _run_async(
        self,
        tag: str,
        work_fn: Callable[[], Any],
        *,
        status_msg: str = '',
    ) -> int:
        self._job_token += 1
        token = self._job_token
        self._busy_count += 1
        if status_msg:
            self.status_var.set(status_msg)
        self._sync_busy_ui()

        def _worker() -> None:
            try:
                res = work_fn()
                self._queue.put((token, tag, res, None))
            except Exception as exc:
                self._queue.put((token, tag, None, exc))

        Thread(target=_worker, daemon=True, name=f'acc-finder-{tag}').start()
        self._ensure_polling()
        return token

    def _ensure_polling(self) -> None:
        if self._poll_after_id is None and self._is_alive():
            self._poll_after_id = self.window.after(50, self._poll_queue)

    def _poll_queue(self) -> None:
        self._poll_after_id = None
        if not self._is_alive():
            return
        while True:
            try:
                token, tag, payload, err = self._queue.get_nowait()
            except Empty:
                break
            self._busy_count = max(0, self._busy_count - 1)
            self._sync_busy_ui()
            if token != self._job_token:
                continue
            if err is not None:
                self.status_var.set(f'操作失败：{err}')
                if self._index is None:
                    self.lib_badge_var.set('本机库暂不可用')
                continue
            self._handle_async_result(tag, payload)

        if self._busy_count > 0 and self._is_alive():
            self._poll_after_id = self.window.after(50, self._poll_queue)

    def _sync_busy_ui(self) -> None:
        busy = self.is_busy()
        self._set_btn_enabled(self.refresh_btn, not busy)
        self._set_btn_enabled(self.search_btn, not busy)
        self._set_btn_enabled(self.dxf_btn, not busy)

    def _handle_async_result(self, tag: str, payload: dict[str, Any]) -> None:
        index = payload.get('index')
        if isinstance(index, dict):
            self._index = index
            self._update_library_badge(index)

        items = list(payload.get('items') or ())
        self.items = items
        summary = payload.get('summary') or _summarize_items(items)
        mode = str(payload.get('mode') or self._mode)
        self._mode = mode

        if mode == 'dxf':
            src_name = Path(str(payload.get('source') or self._current_dxf)).name
            self.subtitle_var.set(
                f"当前图纸：{src_name} · 共 {summary['total']} 项配件"
                f"（✓ {summary['local_ready']} 本地有 3D · ◈ {summary['template_or_alt']} 模板/替代 · ○ {summary['missing']} 缺件）"
            )
            self.list_title_var.set(f"图纸外购配件 ({summary['total']})")
            self.status_var.set(f"已提取 {summary['total']} 项外购配件 · 选中右侧查看详情，双击定位本地目录")
        elif mode == 'bom':
            self.subtitle_var.set(
                f"选型清单找件 · 共 {summary['total']} 项选型配件"
                f"（✓ {summary['local_ready']} 本地有 3D · ◈ {summary['template_or_alt']} 模板/替代 · ○ {summary['missing']} 缺件）"
            )
            self.list_title_var.set(f"选型清单命中 ({summary['total']})")
            self.status_var.set(f"已核对 {summary['total']} 项选型配件的本机 3D 模型")
        elif mode == 'search':
            q = str(payload.get('query') or self.search_var.get()).strip()
            self.subtitle_var.set(
                f"关键词「{q}」· 共 {summary['total']} 条"
                f"（✓ {summary['local_ready']} 本地有 3D · ◈ {summary['template_or_alt']} 模板/替代 · ○ {summary['missing']} 缺件）"
            )
            self.list_title_var.set(f"搜索结果 ({summary['total']})")
            self.status_var.set(f"搜索「{q}」完成 · 双击命中行可快速定位文件目录")
        else:
            stats = (self._index or {}).get('stats') or {}
            total_all = int(stats.get('total_entries') or len(items))
            self.subtitle_var.set('输入型号/名称回车即搜，或点击「从 DXF 提取配件…」批量核对图纸外购件')
            self.list_title_var.set(f"本机标准件库浏览 (显示 {len(items)} / {total_all})")
            self.status_var.set('就绪 · 可按 SCS25LUU / GH22 / MY1B32 / 06B 或中文品类搜索')

        preferred_code = str(payload.get('select_code') or self._last_selected_code or '')
        self._render_table(select_code=preferred_code)

        toast = str(payload.get('toast') or '').strip()
        if toast:
            self.status_var.set(toast)

    def _update_library_badge(self, index: dict[str, Any]) -> None:
        libs = list(index.get('libraries') or ())
        stats = dict(index.get('stats') or {})
        local_cnt = int(stats.get('local_3d_count') or 0)
        total_cnt = int(stats.get('total_entries') or 0)
        if libs:
            self._lib_badge_ready = True
            count_txt = f'{local_cnt} 现成 3D' if local_cnt > 0 else f'{total_cnt} 条索引'
            self.lib_badge_var.set(f'已接入 {len(libs)} 个本机库 · {count_txt}')
            fill = self._c('OK_SOFT')
            fg = self._c('OK')
        else:
            self._lib_badge_ready = False
            self.lib_badge_var.set('未检测到本机库 · 点击设置')
            fill = self._c('SURFACE2')
            fg = self._c('INK2')
        self._lib_badge_lbl.configure(bg=fill, fg=fg)
        if hasattr(self._lib_badge_panel, '_refresh_glass'):
            try:
                self._lib_badge_panel._refresh_glass()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 公开业务动作（搜索 / DXF 提取 / BOM 找件 / 刷新索引 / 过滤）
    # ------------------------------------------------------------------
    def _start_initial_browse(self, *, force_refresh: bool = False) -> None:
        extra_roots = self._collect_extra_roots()

        def _work() -> dict[str, Any]:
            backend = _load_backend()
            idx = backend.build_accessory_index(extra_roots=extra_roots, force_refresh=force_refresh)
            items = _adapt_index_browse_items(idx, backend=backend, limit=60)
            return {'mode': 'browse', 'index': idx, 'items': items, 'summary': _summarize_items(items)}

        self._run_async('browse', _work, status_msg='⏳ 正在后台扫描本机标准件库…')

    def run_search(self, query: str | None = None, *, force_refresh: bool = False, select_code: str = '') -> None:
        if query is not None:
            self.search_var.set(str(query).strip())
        q = self.search_var.get().strip()
        if not q:
            self._mode = 'browse'
            self._start_initial_browse(force_refresh=force_refresh)
            return
        self._mode = 'search'
        extra_roots = self._collect_extra_roots()
        cached_idx = None if force_refresh else self._index

        def _work() -> dict[str, Any]:
            backend = _load_backend()
            idx = cached_idx if cached_idx is not None else backend.build_accessory_index(
                extra_roots=extra_roots,
                force_refresh=force_refresh,
            )
            hits = backend.search_local_accessories(q, index=idx, extra_roots=extra_roots, limit=40)
            items = _adapt_search_hits_to_items(q, hits, backend=backend)
            return {
                'mode': 'search',
                'query': q,
                'index': idx,
                'items': items,
                'summary': _summarize_items(items),
                'select_code': select_code,
            }

        self._run_async('search', _work, status_msg=f'⏳ 正在检索「{q}」…')

    def load_dxf(self, dxf_path: str | Path, *, force_refresh: bool = False, select_code: str = '') -> None:
        src = str(dxf_path or '').strip()
        if not src:
            return
        self._current_dxf = src
        self._mode = 'dxf'
        self._active_filter = 'all'
        self._sync_filter_pills()
        self.subtitle_var.set(f'当前图纸：{Path(src).name} · 正在后台解析外购配件并匹配本机 3D 库…')
        extra_roots = self._collect_extra_roots()
        cached_idx = None if force_refresh else self._index

        def _work() -> dict[str, Any]:
            backend = _load_backend()
            idx = cached_idx if cached_idx is not None else backend.build_accessory_index(
                extra_roots=extra_roots,
                force_refresh=force_refresh,
            )
            res = backend.extract_accessories_from_dxf(src, index=idx, extra_roots=extra_roots)
            return {
                'mode': 'dxf',
                'source': res.get('source') or src,
                'index': idx,
                'items': list(res.get('items') or ()),
                'summary': res.get('summary') or _summarize_items(res.get('items') or ()),
                'select_code': select_code,
            }

        self._run_async('dxf', _work, status_msg=f'⏳ 正在从 {Path(src).name} 提取外购配件…')

    def load_bom_rows(
        self,
        rows: Sequence[dict[str, Any]],
        *,
        force_refresh: bool = False,
        select_code: str = '',
    ) -> None:
        self._current_bom_rows = [dict(r) for r in (rows or ())]
        self._mode = 'bom'
        self._active_filter = 'all'
        self._sync_filter_pills()
        self.subtitle_var.set(f'选型清单找件 · 正在后台核对 {len(self._current_bom_rows)} 项选型配件…')
        extra_roots = self._collect_extra_roots()
        cached_idx = None if force_refresh else self._index
        snapshot = [dict(r) for r in self._current_bom_rows]

        def _work() -> dict[str, Any]:
            backend = _load_backend()
            idx = cached_idx if cached_idx is not None else backend.build_accessory_index(
                extra_roots=extra_roots,
                force_refresh=force_refresh,
            )
            res = backend.extract_accessories_from_bom_rows(snapshot, index=idx, extra_roots=extra_roots)
            return {
                'mode': 'bom',
                'source': res.get('source') or '选型清单',
                'index': idx,
                'items': list(res.get('items') or ()),
                'summary': res.get('summary') or _summarize_items(res.get('items') or ()),
                'select_code': select_code,
            }

        self._run_async('bom', _work, status_msg='⏳ 正在核对选型清单的本机 3D 模型…')

    def refresh_index(self, *, select_code: str = '', toast: str = '') -> None:
        """强制刷新本机索引缓存，并按当前模式重新匹配所有行。"""
        keep_code = select_code or (str(self.selected_item.get('code') or '') if self.selected_item else '')
        extra_roots = self._collect_extra_roots()
        mode = self._mode
        cur_dxf = self._current_dxf
        cur_bom = [dict(r) for r in self._current_bom_rows]
        cur_q = self.search_var.get().strip()

        def _work() -> dict[str, Any]:
            backend = _load_backend()
            idx = backend.build_accessory_index(extra_roots=extra_roots, force_refresh=True)
            if mode == 'dxf' and cur_dxf:
                res = backend.extract_accessories_from_dxf(cur_dxf, index=idx, extra_roots=extra_roots)
                items = list(res.get('items') or ())
                summary = res.get('summary') or _summarize_items(items)
                return {
                    'mode': 'dxf',
                    'source': res.get('source') or cur_dxf,
                    'index': idx,
                    'items': items,
                    'summary': summary,
                    'select_code': keep_code,
                    'toast': toast or '索引已刷新并重新匹配图纸配件',
                }
            if mode == 'bom' and cur_bom:
                res = backend.extract_accessories_from_bom_rows(cur_bom, index=idx, extra_roots=extra_roots)
                items = list(res.get('items') or ())
                summary = res.get('summary') or _summarize_items(items)
                return {
                    'mode': 'bom',
                    'source': res.get('source') or '选型清单',
                    'index': idx,
                    'items': items,
                    'summary': summary,
                    'select_code': keep_code,
                    'toast': toast or '索引已刷新并重新核对选型清单',
                }
            if mode == 'search' and cur_q:
                hits = backend.search_local_accessories(cur_q, index=idx, extra_roots=extra_roots, limit=40)
                items = _adapt_search_hits_to_items(cur_q, hits, backend=backend)
                return {
                    'mode': 'search',
                    'query': cur_q,
                    'index': idx,
                    'items': items,
                    'summary': _summarize_items(items),
                    'select_code': keep_code,
                    'toast': toast or f'索引已刷新，已重新检索「{cur_q}」',
                }
            items = _adapt_index_browse_items(idx, backend=backend, limit=60)
            return {
                'mode': 'browse',
                'index': idx,
                'items': items,
                'summary': _summarize_items(items),
                'select_code': keep_code,
                'toast': toast or '本机标准件库索引已刷新',
            }

        self._run_async('refresh', _work, status_msg='⏳ 正在重建本机标准件库索引…')

    def choose_dxf_file(self) -> None:
        from tkinter import filedialog

        chosen = filedialog.askopenfilename(
            parent=self.window,
            title='选择要提取外购配件的 DXF 图纸（严格只读）',
            filetypes=[('DXF 图纸', '*.dxf'), ('所有文件', '*.*')],
        )
        if chosen:
            self.load_dxf(chosen)

    def set_filter(self, filter_key: str) -> None:
        if filter_key not in {'all', 'local_ready', 'template_or_alt', 'missing'}:
            return
        self._active_filter = filter_key
        self._sync_filter_pills()
        keep_code = str(self.selected_item.get('code') or '') if self.selected_item else ''
        self._render_table(select_code=keep_code)

    def _sync_filter_pills(self) -> None:
        for k, btn in self._filter_buttons.items():
            self._restyle_pill_btn(btn, 'segment_active' if k == self._active_filter else 'segment_idle', size=8)

    # ------------------------------------------------------------------
    # 表格与右侧详情卡渲染
    # ------------------------------------------------------------------
    def _format_suggestion_cell(self, item: dict[str, Any]) -> str:
        best = item.get('best_match')
        if isinstance(best, dict):
            stem = str(best.get('stem') or '').strip()
            name = str(best.get('name') or stem).strip()
            lib = str(best.get('library_label') or '').strip()
            lib_id = str(best.get('library_id') or '').strip().lower()
            if item.get('status') == 'local_ready':
                return stem or name or lib
            if lib_id == 'airtac_3d' or 'airtac' in lib.casefold() or name.startswith('AirTAC'):
                compact = name.replace('磁偶无杆气缸', '磁偶无杆缸').replace(' 系列', '').strip()
                if stem and stem.upper() not in compact.upper():
                    compact = f'{compact} {stem}'
                return compact or f'AirTAC {stem} 离线库'
            if 'ican' in lib.casefold():
                short_name = name.split('(', 1)[0].split('（', 1)[0].strip() or stem
                return f'IcanToolbox {short_name}模板' if '模板' not in short_name else f'IcanToolbox {short_name}'
            if 'toolbox' in lib.casefold():
                short_name = name.split('(', 1)[0].split('（', 1)[0].strip() or stem
                return f'SW Toolbox {short_name}'
            short_name = name.split('(', 1)[0].split('（', 1)[0].strip()
            return short_name or stem or lib or '参数库模板'
        links = item.get('online_links') or ()
        if links:
            short_sites: list[str] = []
            for x in links[:2]:
                s = str(x.get('site') or '').strip()
                if not s:
                    continue
                if '米思米' in s:
                    s = '米思米'
                elif '嘉立创' in s:
                    s = '嘉立创 FA'
                short_sites.append(s)
            if short_sites:
                return ' / '.join(short_sites)
        return '网上下载并入库'

    def _render_table(self, *, select_code: str = '') -> None:
        self.tree.delete(*self.tree.get_children(''))
        self._item_by_iid.clear()
        if self._active_filter == 'all':
            visible = list(self.items)
        else:
            visible = [it for it in self.items if it.get('status') == self._active_filter]
        if self._mode in {'dxf', 'bom'}:
            _status_rank = {'local_ready': 0, 'template_or_alt': 1, 'missing': 2}
            visible.sort(key=lambda it: _status_rank.get(str(it.get('status') or 'missing'), 3))
        self._visible_items = visible

        target_iid: str | None = None
        for idx, it in enumerate(visible):
            iid = f'acc_{idx}'
            code = str(it.get('code') or '').strip()
            name = str(it.get('name') or '').strip()
            if name and (not code or code.casefold() in name.casefold()):
                display_model = name
            elif code and code.upper() == 'SENSOR' and name:
                display_model = f'光电传感器 {code}' if '传感器' in name else f'{name} {code}'
            elif code and name:
                display_model = f'{name} {code}' if len(f'{name} {code}') <= 16 else f'{code} {name}'
            else:
                display_model = code or name or '未命名配件'
            cat = str(it.get('category') or '标准件')
            qty_raw = it.get('quantity', 1)
            qty_txt = str(qty_raw) if qty_raw not in (None, '') else '1'
            st = str(it.get('status') or 'missing')
            st_lbl, _tone, st_tag = _STATUS_META.get(st, _STATUS_META['missing'])
            sugg = self._format_suggestion_cell(it)

            tags: list[str] = [st_tag]
            if idx % 2 == 1:
                tags.append('stripe')

            self.tree.insert(
                '',
                'end',
                iid=iid,
                values=(display_model, cat, qty_txt, st_lbl, sugg),
                tags=tuple(tags),
            )
            self._item_by_iid[iid] = it
            if select_code and code and code.casefold() == select_code.casefold() and target_iid is None:
                target_iid = iid

        if visible:
            pick = target_iid or 'acc_0'
            self.tree.selection_set(pick)
            self.tree.focus(pick)
            self.tree.see(pick)
            self._render_detail(self._item_by_iid.get(pick))
        else:
            self._render_detail(None)

    def _on_tree_select(self, _event: Any = None) -> None:
        sel = self.tree.selection()
        if not sel:
            self._render_detail(None)
            return
        item = self._item_by_iid.get(sel[0])
        self._render_detail(item)

    def _on_tree_double_click(self, _event: Any = None) -> None:
        match = self._current_match()
        if not isinstance(match, dict):
            return
        launcher = str(match.get('launcher_path') or '').strip()
        if launcher and Path(launcher).is_file():
            self._action_launch_airtac()
            return
        path = str(match.get('path') or '').strip()
        if path:
            self._action_open_folder()

    def _current_match(self) -> dict[str, Any] | None:
        item = self.selected_item
        if not isinstance(item, dict):
            return None
        matches = list(item.get('matches') or ())
        if not matches and isinstance(item.get('best_match'), dict):
            matches = [item['best_match']]
        if not matches:
            return None
        idx = max(0, min(self._selected_match_idx, len(matches) - 1))
        cand = matches[idx]
        return cand if isinstance(cand, dict) else None

    def _render_detail(self, item: dict[str, Any] | None) -> None:
        self.selected_item = item
        self._selected_match_idx = 0

        if item is None:
            self._detail_status_tone = 'neutral'
            self.detail_title_var.set('未选中配件')
            self.detail_status_var.set('待选择')
            self.detail_meta_var.set('在左侧列表点选任意配件，右侧即时展示本地 3D 与一键下载/入库操作。')
            self._refresh_detail_status_badge()
            self._context_panel.pack_forget()
            self._pack_detail_sections(missing_first=False)
            self._render_matches_section(None)
            self._render_online_section(None)
            return

        code = str(item.get('code') or '').strip()
        name = str(item.get('name') or code or '未命名配件').strip()
        self._last_selected_code = code or name
        cat = str(item.get('category') or '标准件').strip()
        qty = item.get('quantity', 1)
        st = str(item.get('status') or 'missing')
        st_lbl, tone, _tag = _STATUS_META.get(st, _STATUS_META['missing'])

        self.detail_title_var.set(name if name else code)
        self.detail_status_var.set(st_lbl)
        self._detail_status_tone = tone
        self._refresh_detail_status_badge()

        meta_parts = []
        if code:
            meta_parts.append(f'规范型号：{code}')
        meta_parts.append(f'品类：{cat}')
        meta_parts.append(f'数量：{qty}')
        self.detail_meta_var.set('  ·  '.join(meta_parts))

        # DXF 原文摘录 & 安装孔位参考
        src_txt = str(item.get('source_text') or '').strip()
        mount_txt = _format_mounting_hint(item.get('mounting_hint'))
        self._detail_source_lbl.pack_forget()
        self._detail_mount_lbl.pack_forget()
        if src_txt or mount_txt:
            self._context_panel.pack(fill='x', pady=(0, 7), before=self._sections_host)
            if src_txt:
                self.detail_source_var.set(f'DXF 原文：{src_txt}')
                self._detail_source_lbl.pack(fill='x', pady=(0, 3 if mount_txt else 0))
            if mount_txt:
                self.detail_mount_var.set(f'安装孔位参考：{mount_txt}')
                self._detail_mount_lbl.pack(fill='x')
        else:
            self._context_panel.pack_forget()

        # 缺失件时置顶高亮网上找模型 & 归档入库区
        self._pack_detail_sections(missing_first=(st == 'missing'))
        self._render_matches_section(item)
        self._render_online_section(item)

        try:
            self._detail_canvas.yview_moveto(0.0)
        except Exception:
            pass

    def _refresh_detail_status_badge(self) -> None:
        tone_map = {
            'ok': (self._c('OK_SOFT'), self._c('OK')),
            'accent': (self._c('ACCENT_SOFT'), self._c('ACCENT')),
            'warn': (self._c('WARN_SOFT'), self._c('WARN')),
        }
        bg, fg = tone_map.get(self._detail_status_tone, (self._c('SURFACE2'), self._c('INK2')))
        self._detail_status_lbl.configure(bg=bg, fg=fg)
        if hasattr(self._detail_status_pill, '_refresh_glass'):
            try:
                self._detail_status_pill._refresh_glass()
            except Exception:
                pass

    def _render_matches_section(self, item: dict[str, Any] | None) -> None:
        matches: list[dict[str, Any]] = []
        if isinstance(item, dict):
            matches = [dict(m) for m in (item.get('matches') or ()) if isinstance(m, dict)]
            if not matches and isinstance(item.get('best_match'), dict):
                matches = [dict(item['best_match'])]

        self.match_listbox.delete(0, 'end')
        if not matches:
            self._local_content.pack_forget()
            self._local_empty_lbl.pack(fill='x')
            self.match_path_var.set('')
            self.match_reason_var.set('')
            return

        self._local_empty_lbl.pack_forget()
        self._local_content.pack(fill='x')
        self.match_listbox.configure(height=min(3, max(1, len(matches))))
        for m in matches:
            icon = '✓' if m.get('kind') == 'local_3d' else '◈'
            m_name = str(m.get('name') or m.get('stem') or Path(str(m.get('path') or '')).name or '候选模型')
            lib = str(m.get('library_label') or '').strip()
            line = f'{icon} {m_name}  [{lib}]' if lib else f'{icon} {m_name}'
            self.match_listbox.insert('end', line)

        self.match_listbox.selection_clear(0, 'end')
        self.match_listbox.selection_set(0)
        self.match_listbox.activate(0)
        self._selected_match_idx = 0
        self._render_selected_match_actions()

    def _on_match_listbox_select(self, _event: Any = None) -> None:
        sel = self.match_listbox.curselection()
        if not sel:
            return
        self._selected_match_idx = int(sel[0])
        self._render_selected_match_actions()

    def _render_selected_match_actions(self) -> None:
        match = self._current_match()
        for btn in self._context_action_buttons:
            try:
                btn.destroy()
            except Exception:
                pass
        self._context_action_buttons.clear()
        self._context_actions_row.pack_forget()

        if not isinstance(match, dict):
            self.match_path_var.set('')
            self.match_reason_var.set('')
            for b in (self.open_dir_btn, self.open_sw_btn, self.airtac_primary_btn, self.copy_path_btn):
                b.pack_forget()
            self.open_dir_btn.pack(side='left', padx=(0, 5))
            self.open_sw_btn.pack(side='left', padx=(0, 5))
            self.copy_path_btn.pack(side='left')
            self._set_btn_enabled(self.open_dir_btn, False)
            self._set_btn_enabled(self.open_sw_btn, False)
            self._set_btn_enabled(self.copy_path_btn, False)
            return

        raw_path = str(match.get('path') or '').strip()
        reason = str(match.get('match_reason') or match.get('library_label') or '').strip()
        launcher = str(match.get('launcher_path') or '').strip()
        p_obj = Path(raw_path).expanduser() if raw_path else None
        path_exists = bool(p_obj is not None and p_obj.exists())
        is_cad_file = bool(
            p_obj is not None
            and p_obj.is_file()
            and p_obj.suffix.lower() in _CAD_SUFFIXES
        )

        self.match_reason_var.set(f'匹配依据：{reason}' if reason else '')
        display_path = _compact_display_path(raw_path) if raw_path else (_compact_display_path(launcher) if launcher else '（参数库目录条目）')
        self.match_path_var.set(display_path)

        # 智能排布首行核心按钮：AirTAC 离线库命中（非现成 CAD 文件）隐藏禁用 SW 按钮，直接将 AirTAC 启动提至首行主按钮！
        for b in (self.open_dir_btn, self.open_sw_btn, self.airtac_primary_btn, self.copy_path_btn):
            b.pack_forget()

        promote_airtac = bool(launcher and not is_cad_file)
        if promote_airtac:
            self.airtac_primary_btn.pack(side='left', padx=(0, 5))
            self._set_btn_enabled(self.airtac_primary_btn, True)
            self.open_dir_btn.pack(side='left', padx=(0, 5))
            self.copy_path_btn.pack(side='left')
        else:
            self.open_dir_btn.pack(side='left', padx=(0, 5))
            self.open_sw_btn.pack(side='left', padx=(0, 5))
            self.copy_path_btn.pack(side='left')

        self._set_btn_enabled(self.open_dir_btn, bool(raw_path and path_exists))
        self._set_btn_enabled(self.open_sw_btn, is_cad_file)
        self._set_btn_enabled(self.copy_path_btn, bool(raw_path or launcher))

        has_context_btn = False
        if launcher and not promote_airtac:
            air_btn = self._pill_btn(
                self._context_actions_row,
                '启动 AirTAC 3D 导出…',
                self._action_launch_airtac,
                variant='accent',
                padx=11,
                pady=4,
                size=8,
            )
            air_btn.pack(side='left', padx=(0, 6))
            self._context_action_buttons.append(air_btn)
            has_context_btn = True

        if is_cad_file and _is_mobilizable_candidate(self.selected_item, match):
            mob_btn = self._pill_btn(
                self._context_actions_row,
                '一键活动化…',
                self._action_mobilize_selected,
                variant='warn_accent',
                padx=11,
                pady=4,
                size=8,
            )
            mob_btn.pack(side='left')
            self._context_action_buttons.append(mob_btn)
            has_context_btn = True

        if has_context_btn:
            self._context_actions_row.pack(fill='x', pady=(6, 0))

    def _render_online_section(self, item: dict[str, Any] | None) -> None:
        for btn in self._online_link_buttons:
            try:
                btn.destroy()
            except Exception:
                pass
        self._online_link_buttons.clear()

        links: list[dict[str, str]] = []
        if isinstance(item, dict):
            links = [dict(x) for x in (item.get('online_links') or ()) if isinstance(x, dict) and x.get('url')]
            if not links:
                q = str(item.get('code') or item.get('name') or '').strip()
                cat = str(item.get('category') or '').strip()
                if q:
                    try:
                        links = list(_load_backend().build_online_lookup_links(q, category=cat))
                    except Exception:
                        links = []

        if not links:
            q_fallback = self.search_var.get().strip() or '标准件'
            try:
                links = list(_load_backend().build_online_lookup_links(q_fallback))
            except Exception:
                links = []

        for idx, lk in enumerate(links):
            site = str(lk.get('site') or '在线查找').strip()
            url = str(lk.get('url') or '').strip()
            if not url:
                continue
            r, c = divmod(idx, 2)
            btn = self._pill_btn(
                self._online_links_frame,
                f'{site} ↗',
                lambda u=url, s=site: self._action_open_url(u, s),
                variant='chip',
                padx=10,
                pady=4,
                size=8,
            )
            btn.grid(row=r, column=c, sticky='ew', padx=(0 if c == 0 else 4, 4 if c == 0 else 0), pady=(0, 5))
            self._online_link_buttons.append(btn)

    # ------------------------------------------------------------------
    # 右侧详情卡一键操作实现
    # ------------------------------------------------------------------
    def _action_open_folder(self) -> None:
        from tkinter import messagebox

        match = self._current_match()
        raw_path = str((match or {}).get('path') or '').strip()
        if not raw_path:
            return
        try:
            ok = _reveal_in_explorer(raw_path)
            if ok:
                self.status_var.set(f'已在资源管理器定位：{Path(raw_path).name}')
            else:
                messagebox.showwarning('路径不存在', f'未能找到目录或文件：\n{raw_path}', parent=self.window)
        except Exception as exc:
            messagebox.showerror('打开目录失败', str(exc), parent=self.window)

    def _action_open_sw(self) -> None:
        from tkinter import messagebox

        match = self._current_match()
        raw_path = str((match or {}).get('path') or '').strip()
        if not raw_path:
            return
        try:
            ok, msg = _open_with_solidworks(raw_path, ctx=self.ctx)
            if ok:
                self.status_var.set(msg)
            else:
                messagebox.showwarning('无法打开模型', msg, parent=self.window)
        except Exception as exc:
            messagebox.showerror('打开模型失败', str(exc), parent=self.window)

    def _action_copy_path(self) -> None:
        match = self._current_match()
        raw = str((match or {}).get('path') or (match or {}).get('launcher_path') or '').strip()
        if not raw:
            return
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(raw)
            self.status_var.set(f'已复制路径到剪贴板：{raw}')
        except Exception:
            pass

    def _action_launch_airtac(self) -> None:
        from tkinter import messagebox

        match = self._current_match()
        launcher = str((match or {}).get('launcher_path') or '').strip()
        if not launcher:
            return
        try:
            ok, msg = _launch_external_tool(launcher)
            if ok:
                self.status_var.set(f'{msg}（导出 STEP 后可点击右侧「导入下载的 3D 入库…」归档）')
            else:
                messagebox.showwarning('无法启动 AirTAC 离线库', msg, parent=self.window)
        except Exception as exc:
            messagebox.showerror('启动失败', str(exc), parent=self.window)

    def _action_mobilize_selected(self) -> None:
        from tkinter import messagebox

        match = self._current_match()
        raw_path = str((match or {}).get('path') or '').strip()
        if not raw_path:
            return
        # 先复制路径，方便直接粘贴或核对
        try:
            self.window.clipboard_clear()
            self.window.clipboard_append(raw_path)
        except Exception:
            pass

        wb = getattr(self.ctx, 'workbench', None) if self.ctx is not None else None
        if wb is not None and hasattr(wb, 'switch_page'):
            try:
                from ui.dialogs.mobilizer_dialogs import open_standard_part_mobilizer_dialog

                resize_page = wb.switch_page('resize')
                before = set(resize_page.frame.winfo_children())
                open_standard_part_mobilizer_dialog(resize_page)
                # 尝试自动将模型路径填入新打开的活动化改造器首行 Entry
                for child in resize_page.frame.winfo_children():
                    if child not in before and isinstance(child, self.tk.Toplevel):
                        self._prefill_first_entry(child, raw_path)
                        break
                self.status_var.set(f'已打开标准件一键活动化改造器（路径已填入并复制）：{Path(raw_path).name}')
                return
            except Exception:
                pass

        messagebox.showinfo(
            '标准件一键活动化',
            f'已将 3D 模型路径复制到剪贴板：\n{raw_path}\n\n请在工作台「工具 ▾ → ⑤ 标准件活动化与力学公差 → 外部标准件一键活动化」中粘贴使用。',
            parent=self.window,
        )

    def _prefill_first_entry(self, container: Any, value: str) -> bool:
        for child in container.winfo_children():
            if isinstance(child, self.ttk.Entry):
                try:
                    var_name = str(child.cget('textvariable') or '')
                    if var_name:
                        child.tk.globalsetvar(var_name, value)
                    else:
                        child.delete(0, 'end')
                        child.insert(0, value)
                    return True
                except Exception:
                    return False
            if self._prefill_first_entry(child, value):
                return True
        return False

    def _action_open_url(self, url: str, site: str) -> None:
        try:
            webbrowser.open(url)
            self.status_var.set(f'已在浏览器打开 {site} 检索页 · 下载后点击「导入下载的 3D 入库…」即可归档')
        except Exception as exc:
            self.status_var.set(f'打开浏览器失败：{exc}')

    def _resolve_import_target_root(self) -> Path | None:
        if self.ctx is not None:
            raw = str(getattr(self.ctx, 'standard_library', '') or '').strip()
            if raw:
                p = Path(raw).expanduser()
                if p.is_dir():
                    return p.resolve()
        for lib in ((self._index or {}).get('libraries') or ()):
            if lib.get('kind') == 'local_3d' and lib.get('path'):
                p = Path(str(lib['path'])).expanduser()
                if p.is_dir():
                    return p.resolve()
        default_std = Path(r'D:\工程\滚筒工程\滚筒\标准件')
        if default_std.is_dir():
            return default_std.resolve()
        return None

    def _action_import_model(self) -> None:
        from tkinter import filedialog, messagebox

        src_file = filedialog.askopenfilename(
            parent=self.window,
            title='选择刚下载的 3D 标准件模型（将安全复制到本机标准件库）',
            filetypes=[
                ('3D 模型文件', '*.step *.stp *.sldprt *.sldasm *.igs *.iges *.x_t *.x_b'),
                ('STEP 模型', '*.step *.stp'),
                ('SolidWorks 模型', '*.sldprt *.sldasm'),
                ('所有文件', '*.*'),
            ],
        )
        if not src_file:
            return
        target_root = self._resolve_import_target_root()
        if target_root is None:
            chosen_dir = filedialog.askdirectory(
                parent=self.window,
                title='选择本机标准件库根目录（用于归档保存）',
            )
            if not chosen_dir:
                return
            target_root = Path(chosen_dir).expanduser().resolve()
            if self.ctx is not None:
                self.ctx.standard_library = str(target_root)
                if hasattr(self.ctx, 'save_preferences'):
                    self.ctx.save_preferences()
            elif str(target_root) not in self._extra_roots:
                self._extra_roots.append(str(target_root))

        try:
            self.import_downloaded_model(src_file, target_library_root=target_root)
        except Exception as exc:
            messagebox.showerror('导入入库失败', str(exc), parent=self.window)

    def import_downloaded_model(
        self,
        src_file: str | Path,
        *,
        target_library_root: str | Path | None = None,
        category: str | None = None,
        rename_stem: str | None = None,
    ) -> dict[str, Any]:
        """将外部下载的 3D 模型安全复制到本机标准件库，并立刻刷新索引使当前行转绿。"""
        backend = _load_backend()
        root_dir = Path(target_library_root).expanduser().resolve() if target_library_root else self._resolve_import_target_root()
        if root_dir is None:
            raise ValueError('未配置有效的本机标准件库根目录，请先在「本机库设置…」中指定。')

        item = self.selected_item
        cat = str(category or (item.get('category') if isinstance(item, dict) else '') or '外购标准件').strip()
        code = str(item.get('code') or '').strip() if isinstance(item, dict) else ''

        final_stem = rename_stem
        if final_stem is None and code:
            orig_stem = Path(src_file).stem
            try:
                norm_code = backend.normalize_model_code(code)
                norm_stem = backend.normalize_model_code(orig_stem)
            except Exception:
                norm_code = code.upper()
                norm_stem = orig_stem.upper()
            if norm_code and norm_code not in norm_stem:
                safe_code = ''.join(ch for ch in code if ch not in r'\/:*?"<>|').strip()
                if safe_code:
                    final_stem = f'{safe_code}-{orig_stem}' if orig_stem else safe_code

        res = backend.import_model_to_library(
            src_file,
            root_dir,
            category=cat,
            rename_stem=final_stem,
        )
        root_str = str(root_dir)
        if root_str not in self._extra_roots:
            self._extra_roots.append(root_str)
        self.refresh_index(
            select_code=code,
            toast=f"✓ 已入库：{res['filename']} → {res['category']}（索引已实时刷新）",
        )
        return res

    # ------------------------------------------------------------------
    # 本机库设置子弹窗
    # ------------------------------------------------------------------
    def open_library_settings_dialog(self) -> Any:
        from tkinter import filedialog
        from ui.apple_ui import present_modal_dialog

        tk = self.tk
        dlg = tk.Toplevel(self.window)
        dlg.title('本机标准件库设置')
        dlg.configure(bg=self._c('BG'))
        dlg.geometry('660x430')
        dlg.minsize(560, 360)
        dlg.columnconfigure(0, weight=1)
        dlg.rowconfigure(1, weight=1)

        head = tk.Frame(dlg, bg=self._c('BG'))
        head.grid(row=0, column=0, sticky='ew', padx=16, pady=(14, 8))
        tk.Label(
            head,
            text='本机 3D 标准件库路径管理',
            bg=self._c('BG'),
            fg=self._c('INK'),
            font=(self.family, 12, 'bold'),
        ).pack(anchor='w')
        tk.Label(
            head,
            text='已自动探测本机真实存在的标准件库；也可添加额外企业共享或本地标准件目录。',
            bg=self._c('BG'),
            fg=self._c('INK2'),
            font=(self.family, 8),
        ).pack(anchor='w', pady=(2, 0))

        card = self._glass_card(dlg, padx=14, pady=12, radius=13)
        card.grid(row=1, column=0, sticky='nsew', padx=16, pady=(0, 10))
        card.columnconfigure(0, weight=1)
        card.rowconfigure(2, weight=1)

        # 主库配置行（联动 ctx.standard_library）
        std_row = tk.Frame(card, bg=self._c('SURFACE'))
        std_row.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        std_row.columnconfigure(1, weight=1)
        tk.Label(
            std_row,
            text='默认归档主库：',
            bg=self._c('SURFACE'),
            fg=self._c('INK2'),
            font=(self.family, 9, 'bold'),
        ).grid(row=0, column=0, sticky='w', padx=(0, 6))
        std_var = tk.StringVar(
            value=str(getattr(self.ctx, 'standard_library', '') or self._resolve_import_target_root() or ''),
        )
        std_entry = self.ttk.Entry(std_row, textvariable=std_var, style=f'{self._style_prefix}.TEntry')
        std_entry.grid(row=0, column=1, sticky='ew', padx=(0, 6))

        def _pick_std_root() -> None:
            chosen = filedialog.askdirectory(parent=dlg, title='选择本厂标准件库主目录')
            if not chosen:
                return
            resolved = str(Path(chosen).expanduser().resolve())
            std_var.set(resolved)
            if self.ctx is not None:
                self.ctx.standard_library = resolved
                if hasattr(self.ctx, 'save_preferences'):
                    self.ctx.save_preferences()
            _refresh_lib_list()

        self._pill_btn(std_row, '更改…', _pick_std_root, variant='chip', padx=10, pady=3, size=8).grid(row=0, column=2)

        tk.Label(
            card,
            text='当前已接入库列表：',
            bg=self._c('SURFACE'),
            fg=self._c('INK2'),
            font=(self.family, 8, 'bold'),
        ).grid(row=1, column=0, sticky='w', pady=(0, 4))

        lb = tk.Listbox(
            card,
            bg=self._c('SURFACE2'),
            fg=self._c('INK'),
            selectbackground=self._c('ACCENT_SOFT'),
            selectforeground=self._c('INK'),
            relief='flat',
            highlightthickness=1,
            highlightbackground=self._c('LINE'),
            font=(self.family, 9),
        )
        lb.grid(row=2, column=0, sticky='nsew')

        def _refresh_lib_list() -> None:
            lb.delete(0, 'end')
            try:
                libs = _load_backend().discover_local_libraries(extra_roots=self._collect_extra_roots())
            except Exception:
                libs = list((self._index or {}).get('libraries') or ())
            if not libs:
                lb.insert('end', '（尚未检测到可用本机库，请点击下方「添加自定义目录…」）')
                return
            for lib in libs:
                kind_cn = {'local_3d': '现成3D', 'template': '参数模板', 'parametric_app': '离线程序'}.get(
                    str(lib.get('kind') or ''), str(lib.get('kind') or ''),
                )
                lb.insert('end', f"[{kind_cn}] {lib.get('label', '')}  —  {lib.get('path', '')}")

        def _add_extra_dir() -> None:
            chosen = filedialog.askdirectory(parent=dlg, title='添加自定义标准件目录')
            if not chosen:
                return
            resolved = str(Path(chosen).expanduser().resolve())
            if resolved not in self._extra_roots:
                self._extra_roots.append(resolved)
            _refresh_lib_list()

        def _apply_and_close() -> None:
            typed = std_var.get().strip()
            if typed and Path(typed).expanduser().is_dir():
                resolved = str(Path(typed).expanduser().resolve())
                if self.ctx is not None:
                    self.ctx.standard_library = resolved
                    if hasattr(self.ctx, 'save_preferences'):
                        self.ctx.save_preferences()
                elif resolved not in self._extra_roots:
                    self._extra_roots.append(resolved)
            dlg.destroy()
            self.refresh_index(toast='已应用本机库目录设置并刷新索引')

        bot = tk.Frame(dlg, bg=self._c('BG'))
        bot.grid(row=2, column=0, sticky='ew', padx=16, pady=(0, 14))
        self._pill_btn(bot, '+ 添加自定义目录…', _add_extra_dir, variant='accent', padx=12, pady=4, size=8).pack(side='left')
        self._pill_btn(bot, '保存并刷新索引', _apply_and_close, variant='primary', padx=14, pady=4, size=9).pack(side='right')
        self._pill_btn(bot, '关闭', dlg.destroy, variant='chip', padx=11, pady=4, size=8).pack(side='right', padx=(0, 8))

        _refresh_lib_list()
        present_modal_dialog(
            dlg,
            self.window,
            modal=False,
            theme_name='dark' if self._dark_mode else 'light',
            palette=self.tokens,
        )
        return dlg


def open_accessory_finder_dialog(
    parent: Any,
    *,
    ctx: Any = None,
    tokens: dict[str, str] | None = None,
    family: str = 'Microsoft YaHei UI',
    mono_family: str = 'Cascadia Mono',
    initial_dxf: str | Path | None = None,
    initial_query: str = '',
    initial_bom_rows: Sequence[dict[str, Any]] | None = None,
    modal: bool = False,
) -> AccessoryFinderDialog:
    """打开「选型配件与 3D 模型查找」独立窗口（支持传入 Tk 控件、工作台实例或子页面实例）。"""
    from ui.workbench_context import get_palette

    tk_parent = parent
    resolved_ctx = ctx
    resolved_tokens = tokens
    resolved_family = family
    resolved_mono = mono_family
    resolved_dxf = initial_dxf

    # 兼容直接从 Workbench 或 StyledPageBase 唤起
    if hasattr(parent, 'root') and hasattr(parent, 'ctx'):
        tk_parent = parent.root
        if resolved_ctx is None:
            resolved_ctx = parent.ctx
        if resolved_tokens is None:
            resolved_tokens = get_palette(getattr(parent, 'theme', 'light'))
        if family == 'Microsoft YaHei UI' and getattr(parent, 'family', None):
            resolved_family = parent.family
        if mono_family == 'Cascadia Mono' and getattr(parent, 'utility_family', None):
            resolved_mono = parent.utility_family
        if resolved_dxf is None and getattr(parent, 'active_page_key', '') == 'sheet':
            sheet_page = (getattr(parent, 'pages', None) or {}).get('sheet')
            if sheet_page is not None and hasattr(sheet_page, 'source_var'):
                src = str(sheet_page.source_var.get() or '').strip()
                if src and src.lower().endswith('.dxf') and Path(src).is_file():
                    resolved_dxf = src
    elif hasattr(parent, 'frame') and hasattr(parent, 'tokens'):
        tk_parent = parent.frame
        if resolved_ctx is None:
            resolved_ctx = getattr(parent, 'ctx', None)
        if resolved_tokens is None:
            resolved_tokens = dict(parent.tokens)
        if family == 'Microsoft YaHei UI' and getattr(parent, 'family', None):
            resolved_family = parent.family
        if mono_family == 'Cascadia Mono' and getattr(parent, 'mono_family', None):
            resolved_mono = parent.mono_family
        if resolved_dxf is None and hasattr(parent, 'source_var'):
            src = str(parent.source_var.get() or '').strip()
            if src and src.lower().endswith('.dxf') and Path(src).is_file():
                resolved_dxf = src

    if resolved_tokens is None:
        resolved_tokens = get_palette('light')

    return AccessoryFinderDialog(
        tk_parent,
        ctx=resolved_ctx,
        tokens=resolved_tokens,
        family=resolved_family,
        mono_family=resolved_mono,
        initial_dxf=resolved_dxf,
        initial_query=initial_query,
        initial_bom_rows=initial_bom_rows,
        modal=modal,
    )
