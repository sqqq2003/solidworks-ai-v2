# -*- coding: utf-8 -*-
"""SolidWorks 会话就绪助手弹窗（Apple Liquid Glass 模态引导）。

设计约束：
- 顶层禁止导入 tkinter / PIL / win32com / pythoncom。
- 若当前无打开文档或未启动 SolidWorks，直接返回 True，不弹任何窗口。
- 存在已打开文档时，绝不静默强关未保存文档；仅在全部已保存干净时允许一键 CloseDoc。
"""

from __future__ import annotations

from typing import Any, Callable


def ensure_sw_ready_for_exclusive_job(
    parent: Any,
    *,
    tokens: dict[str, str],
    family: str,
    task_label: str = '生成 3D 模型',
    probe_fn: Callable[[], dict[str, Any]] | None = None,
    close_fn: Callable[[], dict[str, Any]] | None = None,
    focus_fn: Callable[[], bool] | None = None,
    initial_state: dict[str, Any] | None = None,
) -> bool:
    """Ensure SolidWorks is ready for an exclusive modeling job; returns True when ready."""
    from sw_live_probe import (
        close_clean_solidworks_documents,
        focus_solidworks_window,
        inspect_live_solidworks_session,
    )

    do_probe = probe_fn or inspect_live_solidworks_session
    do_close = close_fn or close_clean_solidworks_documents
    do_focus = focus_fn or focus_solidworks_window

    state = dict(initial_state) if initial_state is not None else do_probe()
    if state.get('ready_for_exclusive'):
        return True

    import tkinter as tk
    from ui.apple_ui import attach_glass_bg, is_dark_hex, run_modal_wait
    from ui.pill_button import PillButton

    dark_mode = is_dark_hex(tokens['BG'])
    dlg = tk.Toplevel(parent)
    dlg.title('SolidWorks 会话就绪助手')
    dlg.configure(bg=tokens['BG'])
    dlg.resizable(False, False)

    wrap = tk.Frame(dlg, bg=tokens['BG'], padx=18, pady=14)
    wrap.pack(fill='both', expand=True)

    card = tk.Frame(wrap, bg=tokens['BG'], padx=16, pady=14, highlightthickness=0, bd=0)
    card.pack(fill='both', expand=True)
    attach_glass_bg(
        card,
        radius=12,
        fill_getter=lambda: tokens['SURFACE'],
        border_getter=lambda: tokens['LINE'],
        parent_bg_getter=lambda: tokens['BG'],
        dark_getter=lambda: dark_mode,
        shadow=True,
        top_highlight=True,
        shadow_pad=3,
    )

    tk.Label(
        card,
        text='准备 SolidWorks 会话',
        bg=tokens['SURFACE'],
        fg=tokens['INK'],
        font=(family, 13, 'bold'),
        anchor='w',
    ).pack(anchor='w')

    msg_var = tk.StringVar(value='')
    tk.Label(
        card,
        textvariable=msg_var,
        bg=tokens['SURFACE'],
        fg=tokens['INK2'],
        font=(family, 9),
        justify='left',
        wraplength=460,
        anchor='w',
    ).pack(anchor='w', pady=(4, 10))

    docs_box = tk.Frame(card, bg=tokens['SURFACE'])
    docs_box.pack(fill='x', pady=(0, 10))

    feedback_var = tk.StringVar(value='')
    feedback_lbl = tk.Label(
        card,
        textvariable=feedback_var,
        bg=tokens['SURFACE'],
        fg=tokens['WARN'],
        font=(family, 8, 'bold'),
        justify='left',
        wraplength=460,
        anchor='w',
    )
    feedback_lbl.pack(anchor='w', pady=(0, 8))

    result = {'ready': False}

    def _pill(host: Any, text: str, cmd: Callable[[], Any], *, style: str = 'clear', fg_key: str = 'INK', bg_key: str = 'SURFACE2') -> Any:
        bg = tokens['BTN_BG'] if style == 'primary' else tokens[bg_key]
        fg = tokens['BTN_INK'] if style == 'primary' else tokens[fg_key]
        btn = PillButton(
            host,
            text=text,
            command=cmd,
            bg=bg,
            fg=fg,
            activebackground=tokens['BTN_HOVER'] if style == 'primary' else tokens['SURFACE3'],
            activeforeground=fg,
            disabledforeground=tokens['INK3'],
            relief='flat',
            bd=0,
            highlightthickness=0,
            highlightbackground=tokens['BTN_BG'] if style == 'primary' else tokens['LINE_STRONG'],
            padx=12,
            pady=5,
            cursor='hand2',
            font=(family, 9, 'bold' if style == 'primary' else 'normal'),
            theme_getter=lambda k, _t=tokens: _t[k],
        )
        btn._sw_glass_style = style
        return btn

    btn_row = tk.Frame(card, bg=tokens['SURFACE'])
    btn_row.pack(fill='x', pady=(4, 0))

    def _on_auto_close() -> None:
        res = do_close()
        if res.get('ok'):
            new_state = do_probe()
            if new_state.get('ready_for_exclusive'):
                result['ready'] = True
                dlg.destroy()
                return
            _render_state(new_state)
            feedback_var.set('文档已尝试关闭，但会话仍未就绪，请检查 SolidWorks 窗口。')
            return
        feedback_var.set(str(res.get('reason') or '无法自动关闭文档'))
        feedback_lbl.configure(fg=tokens['DANGER'])

    def _on_focus() -> None:
        ok = do_focus()
        if ok:
            feedback_var.set('已切换到 SolidWorks 窗口；保存并关闭文档后，点击「我已关闭，重新检测」。')
            feedback_lbl.configure(fg=tokens['ACCENT'])
        else:
            feedback_var.set('未找到可前置的 SolidWorks 主窗口，请手动从任务栏切换。')
            feedback_lbl.configure(fg=tokens['WARN'])

    def _on_recheck() -> None:
        new_state = do_probe()
        if new_state.get('ready_for_exclusive'):
            result['ready'] = True
            dlg.destroy()
            return
        _render_state(new_state)
        feedback_var.set('检测到会话仍被占用，请先关闭全部打开的文档或多余窗口。')
        feedback_lbl.configure(fg=tokens['WARN'])

    def _on_cancel() -> None:
        result['ready'] = False
        dlg.destroy()

    auto_close_btn = _pill(btn_row, '自动关闭已保存文档并继续', _on_auto_close, style='primary')
    auto_close_btn.pack(side='top', fill='x', pady=(0, 6))

    sub_btns = tk.Frame(btn_row, bg=tokens['SURFACE'])
    sub_btns.pack(fill='x')
    focus_btn = _pill(sub_btns, '切换到 SolidWorks 窗口', _on_focus, style='clear')
    focus_btn.pack(side='left', padx=(0, 6))
    recheck_btn = _pill(sub_btns, '我已关闭，重新检测', _on_recheck, style='clear', fg_key='ACCENT', bg_key='ACCENT_SOFT')
    recheck_btn.pack(side='left', padx=(0, 6))
    cancel_btn = _pill(sub_btns, '取消', _on_cancel, style='clear', fg_key='INK2')
    cancel_btn.pack(side='right')

    def _render_state(cur: dict[str, Any]) -> None:
        for ch in docs_box.winfo_children():
            ch.destroy()
        st = str(cur.get('state') or '')
        docs = list(cur.get('open_docs') or ())
        has_dirty = bool(cur.get('has_dirty_docs'))
        if st == 'multiple_instances':
            msg_var.set(f"即将执行「{task_label}」，但检测到多个 SolidWorks 进程。请只保留一个空窗口后再继续。")
            auto_close_btn.configure(state='disabled')
            pids = cur.get('pids') or ()
            tk.Label(
                docs_box,
                text='运行中进程 PID：' + ', '.join(str(p) for p in pids),
                bg=tokens['WARN_SOFT'],
                fg=tokens['WARN'],
                font=(family, 9),
                padx=10,
                pady=6,
                anchor='w',
            ).pack(fill='x')
            return
        if docs:
            msg_var.set(
                f"即将执行「{task_label}」，为保护你当前打开的图纸，需要先清空 SolidWorks 窗口。\n"
                + ('检测到未保存修改，请先手动切换去保存并关闭。' if has_dirty else '以下文档均已保存，可一键安全关闭后立即继续。')
            )
            for doc in docs[:8]:
                dirty = bool(doc.get('is_dirty'))
                row = tk.Frame(
                    docs_box,
                    bg=tokens['SURFACE2'],
                    highlightbackground=tokens['WARN_BORDER'] if dirty else tokens['LINE'],
                    highlightthickness=1,
                    padx=10,
                    pady=5,
                )
                row.pack(fill='x', pady=(0, 4))
                tk.Label(
                    row,
                    text=str(doc.get('title') or '未命名文档'),
                    bg=tokens['SURFACE2'],
                    fg=tokens['INK'],
                    font=(family, 9, 'bold'),
                    anchor='w',
                ).pack(side='left', fill='x', expand=True)
                tk.Label(
                    row,
                    text='⚠ 未保存修改' if dirty else '● 已保存',
                    bg=tokens['WARN_SOFT'] if dirty else tokens['OK_SOFT'],
                    fg=tokens['WARN'] if dirty else tokens['OK'],
                    font=(family, 8, 'bold'),
                    padx=7,
                    pady=1,
                ).pack(side='right')
            auto_close_btn.configure(state='disabled' if has_dirty else 'normal')
        else:
            msg_var.set(
                f"即将执行「{task_label}」，但 SolidWorks 当前暂时不可读或正忙：{cur.get('reason') or '请检查是否有弹窗未关闭'}。"
            )
            auto_close_btn.configure(state='disabled')

    _render_state(state)
    dlg.protocol('WM_DELETE_WINDOW', _on_cancel)
    dlg.bind('<Escape>', lambda _e: _on_cancel())

    dlg.update_idletasks()
    w = max(500, min(620, int(dlg.winfo_reqwidth()) + 20))
    h = max(250, min(520, int(dlg.winfo_reqheight()) + 16))
    dlg.geometry(f'{w}x{h}')

    run_modal_wait(
        dlg,
        parent,
        focus_widget=auto_close_btn if str(auto_close_btn.cget('state')) == 'normal' else recheck_btn,
        theme_name='dark' if dark_mode else 'light',
        palette=tokens,
    )
    return bool(result['ready'])
