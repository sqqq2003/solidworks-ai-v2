"""一键全部导出前的确认窗。点「开始导出」才返回参数。"""

from __future__ import annotations

import tkinter as tk
import math
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Callable, Sequence

# 清单里最多一次显示多少行；再多就只给全选/全不选（真有一张图几十件也够用）。
MAX_LISTED_PARTS = 400


@dataclass(frozen=True)
class ExportAllOptions:
    output_dir: Path
    thickness_mm: float
    radius_mm: float
    angle_degrees: float
    # 勾选要导出的零件编号（SheetPartJob.label）。空元组表示一件都不导。
    selected_labels: tuple[str, ...] = ()
    # 未显示的件不能自动授权导出；保留字段兼容既有调用者。
    select_hidden: bool = False
    sheet_delivery: bool = False


@dataclass(frozen=True)
class PartRow:
    """确认窗清单里的一行。"""

    label: str
    size_text: str
    thickness_text: str
    bend_count: int
    quantity: int
    default_checked: bool = True
    thickness_mm: float | None = None
    needs_line_review: bool = False


def list_part_rows(
    jobs: Sequence[object],
    *,
    default_thickness: float | None = None,
) -> list[PartRow]:
    """把识别出的件转成清单行。job 需要有 label / bend_indices / quantity / thickness_mm。

    尺寸没法从 job 直接拿（只有轮廓编号），这里留空由调用方补；调用方传进来
    的 job 若带 ``size_hint`` 就用它。
    """

    rows: list[PartRow] = []
    for job in jobs:
        label = str(getattr(job, "label", "") or "")
        bend_count = len(getattr(job, "bend_indices", ()) or ())
        quantity = int(getattr(job, "quantity", 1) or 1)
        thickness = getattr(job, "thickness_mm", None)
        source = str(getattr(job, "thickness_source", "") or "")
        if thickness is None:
            text = f"{default_thickness:g} mm（默认）" if default_thickness else "未识别"
        else:
            text = f"{float(thickness):g} mm（{source or '图纸标注'}）"
        needs_line_review = bool(getattr(job, "line_role_pending", ()))
        size_hint = str(getattr(job, "size_hint", "") or "")
        if needs_line_review and "待核对" not in size_hint:
            size_hint = f"{size_hint} · 待核对" if size_hint else "待核对"
        rows.append(
            PartRow(
                label=label,
                size_text=size_hint,
                thickness_text=text.strip(),
                bend_count=bend_count,
                quantity=quantity,
                default_checked=not needs_line_review,
                thickness_mm=thickness,
                needs_line_review=needs_line_review,
            )
        )
    return rows


def _parse_positive(value: str, label: str, *, upper: float | None = None) -> float:
    try:
        number = float(value.strip())
    except ValueError as error:
        raise ValueError(f"{label}必须填写为数值。") from error
    if not math.isfinite(number) or number <= 0:
        raise ValueError(f"{label}必须大于 0。")
    if upper is not None and number >= upper:
        raise ValueError(f"{label}必须小于 {upper:g}。")
    return number


def ask_export_all_options(
    parent: tk.Misc,
    *,
    part_count: int,
    bent_count: int,
    labeled_count: int,
    initial_dir: str,
    thickness: str,
    radius: str,
    angle: str,
    parts: Sequence[PartRow] = (),
    quick: bool = False,
    on_review: Callable[[tk.Misc], bool] | None = None,
) -> ExportAllOptions | None:
    """弹出导出确认窗。取消或关闭窗口时返回 None。

    ``parts`` 给出时，窗口里会列出逐件清单，可以勾掉不要的件。
    """

    dialog = tk.Toplevel(parent)
    dialog.title("生成 SolidWorks 钣金" if quick else "一键全部导出")
    dialog.transient(parent)
    dialog.resizable(True, True)
    dialog.grab_set()

    result: dict[str, ExportAllOptions | None] = {"value": None}

    body = ttk.Frame(dialog, padding=(18, 16, 18, 8))
    body.grid(row=0, column=0, sticky="nsew")
    dialog.columnconfigure(0, weight=1)
    dialog.rowconfigure(0, weight=1)
    body.columnconfigure(1, weight=1)

    summary_label = ttk.Label(body, justify=tk.LEFT, wraplength=440)
    summary_label.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 12))

    # ---- 零件清单 -------------------------------------------------------
    checked: dict[str, tk.BooleanVar] = {}
    listed = list(parts)[:MAX_LISTED_PARTS]
    hidden = list(parts)[MAX_LISTED_PARTS:]
    review_count = sum(row.needs_line_review for row in listed)
    fallback_widgets: tuple[tk.Widget, ...] = ()

    def refresh_summary() -> None:
        selected = [row for row in listed if checked[row.label].get()]
        picked = len(selected)
        total = part_count
        extra = ""
        if hidden:
            extra = f"（另有 {len(hidden)} 件未显示，本次不导出，请分批核对）"
        if quick:
            missing = sum(row.thickness_mm is None for row in selected)
            note = f"图顶分区大字等图纸标注已识别 {labeled_count} 件的板厚。"
            if missing:
                note += f"已选件中有 {missing} 件需要补填板厚。"
            if review_count:
                note += f"\n另有 {review_count} 件要先核对焊接、打码或反刀等线条。"
            for widget in fallback_widgets:
                if missing:
                    widget.grid()
                else:
                    widget.grid_remove()
            summary_label.configure(text=f"找到 {total} 件，已选 {picked} 件。{extra}\n{note}")
            return
        summary_label.configure(
            text=(
                f"识别到 {total} 块钣金件，其中 {bent_count} 块带折弯线{extra}。\n"
                f"厚度按图顶分区大字分列换算（已对上 {labeled_count} 块）；"
                f"没有大字的件用下面的默认板厚。\n"
                f"已勾选 {picked} 件，"
                f"没勾的不会导出。"
            )
        )

    list_frame: ttk.Frame | None = None
    if listed:
        tools = ttk.Frame(body)
        tools.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(0, 4))
        if on_review and review_count:
            def review_lines() -> None:
                if on_review(dialog):
                    close_with(None)

            ttk.Button(tools, text="核对待确认线条…", command=review_lines).pack(side=tk.LEFT)
        else:
            ttk.Label(tools, text="勾选要生成的零件").pack(side=tk.LEFT)

        list_frame = ttk.Frame(body)
        list_frame.grid(row=2, column=0, columnspan=3, sticky="nsew")
        body.rowconfigure(2, weight=1)

        canvas = tk.Canvas(list_frame, highlightthickness=0)
        scrollbar = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=canvas.yview)
        inner = ttk.Frame(canvas)
        inner.bind(
            "<Configure>",
            lambda _event: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        window_id = canvas.create_window((0, 0), window=inner, anchor="nw")
        canvas.bind(
            "<Configure>",
            lambda event: canvas.itemconfigure(window_id, width=event.width),
        )
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        list_frame.columnconfigure(0, weight=1)

        header = ttk.Frame(inner)
        header.grid(row=0, column=0, sticky="ew")
        for text, width in (
            ("导出", 6),
            ("编号", 16),
            ("尺寸 mm", 22),
            ("板厚及原注记", 25),
            ("折弯", 6),
            ("件数", 6),
        ):
            ttk.Label(header, text=text, width=width).pack(side=tk.LEFT, padx=(0, 4))

        eligible = {row.label for row in listed if not (on_review and row.needs_line_review)}
        for position, row in enumerate(listed, start=1):
            variable = tk.BooleanVar(value=row.default_checked)
            checked[row.label] = variable
            line = ttk.Frame(inner)
            line.grid(row=position, column=0, sticky="ew")
            check = ttk.Checkbutton(
                line, variable=variable, command=refresh_summary, width=4
            )
            check.pack(side=tk.LEFT)
            if row.label not in eligible:
                check.state(["disabled"])
            for text, width in (
                (row.label, 16),
                (row.size_text + (" · 待核对" if row.needs_line_review and "待核对" not in row.size_text else ""), 22),
                (row.thickness_text, 25),
                (str(row.bend_count), 6),
                (str(max(row.quantity, 1)), 6),
            ):
                ttk.Label(line, text=text, width=width).pack(side=tk.LEFT, padx=(0, 4))

        inner.update_idletasks()
        canvas.configure(height=min(320, inner.winfo_reqheight()))

        def set_all(value: bool) -> None:
            for label, variable in checked.items():
                variable.set(value and label in eligible)
            refresh_summary()

        def keep_bent_only() -> None:
            bent = {row.label for row in listed if row.bend_count}
            for label, variable in checked.items():
                variable.set(label in bent and label in eligible)
            refresh_summary()

        ttk.Button(tools, text="全选", command=lambda: set_all(True)).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(tools, text="全不选", command=lambda: set_all(False)).pack(
            side=tk.RIGHT, padx=(6, 0)
        )
        ttk.Button(tools, text="只留带折弯的", command=keep_bent_only).pack(
            side=tk.RIGHT, padx=(6, 0)
        )

    next_row = 3 if listed else 1

    ttk.Label(body, text="输出目录").grid(row=next_row, column=0, sticky="w", pady=4)
    directory = tk.StringVar(value=initial_dir)
    directory_entry = ttk.Entry(body, textvariable=directory, width=42)
    directory_entry.grid(row=next_row, column=1, sticky="ew", padx=(8, 8), pady=4)

    def browse() -> None:
        chosen = filedialog.askdirectory(
            parent=dialog,
            title="选择导出目录",
            initialdir=directory.get().strip() or None,
        )
        if chosen:
            directory.set(chosen)

    ttk.Button(body, text="浏览…", command=browse).grid(row=next_row, column=2, pady=4)

    def add_number(row: int, caption: str, variable: tk.StringVar, unit: str) -> tuple[tk.Widget, ...]:
        label = ttk.Label(body, text=caption)
        entry = ttk.Entry(body, textvariable=variable, width=12)
        unit_label = ttk.Label(body, text=unit)
        label.grid(row=row, column=0, sticky="w", pady=4)
        entry.grid(row=row, column=1, sticky="w", padx=(8, 8), pady=4)
        unit_label.grid(row=row, column=2, sticky="w", pady=4)
        return label, entry, unit_label

    thickness_var = tk.StringVar(value=thickness)
    radius_var = tk.StringVar(value=radius)
    angle_var = tk.StringVar(value=angle)
    if not quick or any(row.thickness_mm is None for row in listed):
        fallback_widgets = add_number(next_row + 1, "未识别件板厚", thickness_var, "mm")
    if not quick or bent_count:
        add_number(next_row + 2, "折弯半径", radius_var, "mm")
        add_number(next_row + 3, "折弯角度", angle_var, "°")
    delivery_var=tk.BooleanVar(value=False)
    ttk.Checkbutton(body,text='逐件导出展开下料DXF、折弯参考和尺寸/工艺说明',variable=delivery_var).grid(
        row=next_row+4,column=0,columnspan=3,sticky='w',pady=(8,0))

    hint = ttk.Label(
        body,
        text="文件名保留原清单顺序，例如 01×2 2mm.SLDPRT；取消勾选不会让其余件重新编号。",
        foreground="#555555",
        wraplength=440,
    )
    hint.grid(row=next_row + 5, column=0, columnspan=3, sticky="w", pady=(10, 0))
    refresh_summary()

    buttons = ttk.Frame(dialog, padding=(18, 8, 18, 16))
    buttons.grid(row=1, column=0, sticky="e")

    def close_with(value: ExportAllOptions | None) -> None:
        result["value"] = value
        dialog.grab_release()
        dialog.destroy()

    def confirm() -> None:
        folder = directory.get().strip()
        if not folder:
            messagebox.showwarning("缺少目录", "请填写输出目录。", parent=dialog)
            return
        selected = [row for row in listed if checked[row.label].get()]
        fallback = thickness_var.get()
        if quick and selected and all(row.thickness_mm is not None for row in selected):
            # The backend requires a fallback value, even when every piece has its own thickness.
            fallback = str(selected[0].thickness_mm)
        if quick and not selected:
            messagebox.showwarning("没有选择零件", "请至少选择一个要生成的零件。", parent=dialog)
            return
        try:
            options = ExportAllOptions(
                sheet_delivery=delivery_var.get(),
                output_dir=Path(folder),
                thickness_mm=_parse_positive(fallback, "未识别件板厚"),
                radius_mm=_parse_positive(radius_var.get(), "折弯半径"),
                angle_degrees=_parse_positive(angle_var.get(), "折弯角度", upper=180),
                selected_labels=tuple(
                    label for label, variable in checked.items() if variable.get()
                ),
                select_hidden=False,
            )
        except ValueError as error:
            messagebox.showwarning("参数无效", str(error), parent=dialog)
            return
        if listed and not options.selected_labels:
            answer = messagebox.askyesno(
                "一件都没勾",
                "所有零件都被取消了，确定不导出任何件？",
                parent=dialog,
            )
            if not answer:
                return
        close_with(options)

    ttk.Button(buttons, text="取消", command=lambda: close_with(None)).pack(
        side=tk.RIGHT, padx=(8, 0)
    )
    start = ttk.Button(buttons, text="生成模型" if quick else "开始导出", command=confirm)
    start.pack(side=tk.RIGHT)

    dialog.protocol("WM_DELETE_WINDOW", lambda: close_with(None))
    dialog.bind("<Escape>", lambda _event: close_with(None))
    directory_entry.focus_set()
    directory_entry.selection_range(0, tk.END)
    dialog.update_idletasks()
    if quick:
        width, height = dialog.winfo_reqwidth(), dialog.winfo_reqheight()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
        dialog.wm_geometry(f"+{x}+{y}")
    dialog.wait_window()
    return result["value"]
