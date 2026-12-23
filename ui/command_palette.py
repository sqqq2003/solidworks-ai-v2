# -*- coding: utf-8 -*-
"""Ctrl+K 全局工程工具命令面板（零顶层 tkinter 导入，数据源直连 `ui.tool_plugin_registry`）。"""

from __future__ import annotations

from typing import Any

from ui.tool_plugin_registry import invoke_tool_plugin, list_tool_plugins


def get_command_palette_entries() -> tuple[dict[str, str], ...]:
    """实时返回全部内置与自定义注册插件的命令面板条目。"""
    return tuple(spec.to_palette_dict() for spec in list_tool_plugins())


COMMAND_PALETTE_ENTRIES: tuple[dict[str, str], ...] = get_command_palette_entries()


def filter_command_entries(
    query: str = '',
    entries: tuple[dict[str, str], ...] | list[dict[str, str]] | None = None,
) -> list[dict[str, str]]:
    """按空格分词模糊匹配工程工具插件命令，并按相关度排序返回。"""
    pool = list(entries if entries is not None else get_command_palette_entries())
    raw = str(query or '').strip().casefold()
    if not raw:
        return [dict(e) for e in pool]

    tokens = [tok for tok in raw.split() if tok]
    scored: list[tuple[int, int, dict[str, str]]] = []
    for idx, item in enumerate(pool):
        title_low = item['title'].casefold()
        cat_low = item['category'].casefold()
        kw_low = item['keywords'].casefold()
        hay = f'{title_low} {cat_low} {kw_low} {item["id"]}'
        if not all(tok in hay for tok in tokens):
            continue
        score = 0
        if title_low.startswith(tokens[0]):
            score += 40
        for tok in tokens:
            if tok in title_low:
                score += 20
            if tok in kw_low:
                score += 10
            if tok in cat_low:
                score += 5
        scored.append((score, -idx, dict(item)))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return [row[2] for row in scored]


def execute_palette_command(workbench: Any, command_id: str) -> Any:
    """根据 command_id 通过统一插件注册表切换目标页并触发工程插件。"""
    return invoke_tool_plugin(workbench, command_id)


def open_command_palette_dialog(workbench: Any, *, initial_query: str = '') -> Any:
    """打开 Ctrl+K 全局工程工具快搜面板，支持键盘上下选择与回车秒开。"""
    tk, ttk = workbench.tk, workbench.ttk
    old = getattr(workbench, '_command_palette_win', None)
    if old is not None:
        try:
            if old.winfo_exists():
                old.destroy()
        except Exception:
            pass

    dlg = tk.Toplevel(workbench.root)
    workbench._command_palette_win = dlg
    dlg.title('全局工程工具快搜 (Ctrl+K)')
    dlg.geometry('700x480')
    try:
        workbench.root.update_idletasks()
        rw = max(workbench.root.winfo_width(), 700)
        rh = max(workbench.root.winfo_height(), 480)
        cx = max(20, workbench.root.winfo_rootx() + (rw - 700) // 2)
        cy = max(20, workbench.root.winfo_rooty() + (rh - 480) // 2)
        dlg.geometry(f'700x480+{cx}+{cy}')
    except Exception:
        pass
    dlg.transient(workbench.root)

    from ui.workbench_context import get_palette
    from ui.apple_ui import apply_dwm_chrome, attach_glass_bg, is_dark_hex
    from ui.pill_button import PillButton

    theme_name = getattr(workbench, 'theme', 'light')
    t = get_palette(theme_name)
    dlg.configure(bg=t['BG'])
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)
    apply_dwm_chrome(dlg, theme_name, t)

    q_var = tk.StringVar(value=str(initial_query or ''))
    shown_entries: list[dict[str, str]] = []

    top = tk.Frame(dlg, bg=t['BG'], padx=14, pady=12)
    top.grid(row=0, column=0, sticky='ew', padx=14, pady=(12, 8))
    top.columnconfigure(1, weight=1)
    attach_glass_bg(
        top,
        radius=12,
        fill_getter=lambda: t['SURFACE'],
        border_getter=lambda: t['LINE'],
        parent_bg_getter=lambda: t['BG'],
        dark_getter=lambda: is_dark_hex(t['BG']),
        shadow=True,
        top_highlight=True,
        shadow_pad=3,
    )
    tk.Label(top, text='搜工具 / 工序：', bg=t['SURFACE'], fg=t['INK2'], font=(workbench.family, 9, 'bold')).grid(row=0, column=0, sticky='w')
    search_entry = ttk.Entry(top, textvariable=q_var)
    search_entry.grid(row=0, column=1, sticky='ew', padx=(6, 0))
    total_plugins = len(get_command_palette_entries())
    match_var = tk.StringVar(value=f'匹配 {total_plugins} / {total_plugins}')
    tk.Label(top, textvariable=match_var, bg=t['SURFACE'], fg=t['INK3'], font=(workbench.family, 8)).grid(row=0, column=2, sticky='e', padx=(8, 0))

    mid = tk.Frame(dlg, bg=t['BG'], padx=12, pady=10)
    mid.grid(row=1, column=0, sticky='nsew', padx=14)
    mid.columnconfigure(0, weight=1)
    mid.rowconfigure(0, weight=1)
    attach_glass_bg(
        mid,
        radius=12,
        fill_getter=lambda: t['SURFACE'],
        border_getter=lambda: t['LINE'],
        parent_bg_getter=lambda: t['BG'],
        dark_getter=lambda: is_dark_hex(t['BG']),
        shadow=True,
        top_highlight=True,
        shadow_pad=3,
    )
    listbox = tk.Listbox(
        mid,
        bg=t['SURFACE'],
        fg=t['INK'],
        selectbackground=t['ACCENT_SOFT'],
        selectforeground=t['INK'],
        activestyle='none',
        relief='flat',
        highlightthickness=0,
        font=(workbench.family, 10),
    )
    listbox.grid(row=0, column=0, sticky='nsew')
    sc = ttk.Scrollbar(mid, orient='vertical', command=listbox.yview)
    sc.grid(row=0, column=1, sticky='ns')
    listbox.configure(yscrollcommand=sc.set)

    page_cn = {'home': '工作台首页', 'order': '1 订单预检', 'sheet': '2 钣金流程', 'resize': '3 改型选型', 'delivery': '4 出图交付', 'craft': '5 工艺参数'}

    def _refresh_list(*_args: Any) -> None:
        nonlocal shown_entries
        shown_entries = filter_command_entries(q_var.get())
        listbox.delete(0, 'end')
        for e in shown_entries:
            listbox.insert('end', f"[{e['category']}]  {e['title']}   —   {page_cn.get(e['page'], e['page'])}")
        if shown_entries:
            listbox.selection_clear(0, 'end')
            listbox.selection_set(0)
            listbox.activate(0)
        match_var.set(f'匹配 {len(shown_entries)} / {total_plugins}')

    def _run_selected(_evt: Any = None) -> None:
        sel = listbox.curselection()
        if not sel and shown_entries:
            idx = 0
        elif sel:
            idx = int(sel[0])
        else:
            return
        if 0 <= idx < len(shown_entries):
            cmd_id = shown_entries[idx]['id']
            dlg.destroy()
            execute_palette_command(workbench, cmd_id)

    def _move_sel(delta: int) -> str:
        if not shown_entries:
            return 'break'
        sel = listbox.curselection()
        cur = int(sel[0]) if sel else 0
        nxt = max(0, min(len(shown_entries) - 1, cur + delta))
        listbox.selection_clear(0, 'end')
        listbox.selection_set(nxt)
        listbox.activate(nxt)
        listbox.see(nxt)
        return 'break'

    q_var.trace_add('write', _refresh_list)
    search_entry.bind('<Down>', lambda _e: _move_sel(1))
    search_entry.bind('<Up>', lambda _e: _move_sel(-1))
    search_entry.bind('<Return>', _run_selected)
    listbox.bind('<Return>', _run_selected)
    listbox.bind('<Double-Button-1>', _run_selected)
    dlg.bind('<Escape>', lambda _e: dlg.destroy())

    total_plugins = len(get_command_palette_entries())
    bot = tk.Frame(dlg, bg=t['BG'], padx=14, pady=10)
    bot.grid(row=2, column=0, sticky='ew')
    tk.Label(bot, text=f'↑↓ 切换 · 回车直接打开 · Esc 关闭（共 {total_plugins} 项工程插件工具一键直达）', bg=t['BG'], fg=t['INK3'], font=(workbench.family, 8)).pack(side='left')
    run_btn = PillButton(
        bot,
        text='执行选中工具',
        command=_run_selected,
        bg=t['BTN_BG'],
        fg=t['BTN_INK'],
        activebackground=t['BTN_HOVER'],
        activeforeground=t['BTN_INK'],
        relief='flat',
        bd=0,
        highlightthickness=0,
        padx=16,
        pady=6,
        cursor='hand2',
        font=(workbench.family, 9, 'bold'),
        theme_getter=lambda k, _t=t: _t[k],
    )
    run_btn._sw_glass_style = 'primary'
    run_btn.pack(side='right')

    _refresh_list()
    dlg._shown_entries = shown_entries
    try:
        search_entry.focus_set()
    except Exception:
        pass
    return dlg
