# -*- coding: utf-8 -*-
"""滚筒/车件定长参数改型表单：只读提取锁死接口、先预览对比，确认后加入串行队列。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import uuid


class RollerTurnedVariantWindow:
    def __init__(self, parent, on_queue, *, sw_exe=""):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.on_queue = on_queue
        self.request = None
        self.closed = False
        self.baseline = None

        self.window = tk.Toplevel(parent)
        self.window.title("滚筒/车件定长改型")
        self.window.geometry("900x760")
        self.window.minsize(780, 660)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind(
            "<Destroy>",
            lambda event: setattr(self, "closed", True) if event.widget is self.window else None,
            add="+",
        )

        body = ttk.Frame(self.window, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="滚筒 / 车件定长参数改型", font=("Microsoft YaHei UI", 17)).pack(anchor="w")
        ttk.Label(
            body,
            text="只改变总长（滚筒缩放筒身长 / 车件拉伸最稳等径段）；轴径、轴端伸出、轴肩及链轮参数严格锁死并生成新副本。",
            wraplength=850,
        ).pack(anchor="w", pady=(4, 10))

        top = ttk.Frame(body)
        top.pack(fill="x", pady=4)
        self.kind_label = tk.StringVar(value="滚筒 (roller)")
        ttk.Label(top, text="零件类型").pack(side="left")
        ttk.Combobox(
            top,
            textvariable=self.kind_label,
            values=["滚筒 (roller)", "车件 (turned)"],
            state="readonly",
            width=18,
        ).pack(side="left", padx=(6, 12))
        ttk.Label(top, text="变体序号").pack(side="left")
        self.variant_index = tk.StringVar(value="0")
        ttk.Entry(top, textvariable=self.variant_index, width=6).pack(side="left", padx=(6, 12))
        ttk.Label(top, text="目标总长 mm").pack(side="left")
        self.target_length_mm = tk.StringVar(value="")
        ttk.Entry(top, textvariable=self.target_length_mm, width=12).pack(side="left", padx=(6, 12))
        ttk.Label(top, text="配置名称(可选)").pack(side="left")
        self.configuration_name = tk.StringVar(value="")
        ttk.Entry(top, textvariable=self.configuration_name, width=14).pack(side="left", padx=(6, 12))
        ttk.Label(top, text="数量").pack(side="left")
        self.quantity = tk.StringVar(value="1")
        ttk.Entry(top, textvariable=self.quantity, width=6).pack(side="left", padx=6)

        from ui.workbench_context import default_output_root
        self.source = tk.StringVar(value="")
        self.sw_exe = tk.StringVar(value=sw_exe)
        self.parent_path = tk.StringVar(value=str(default_output_root()))

        for label, var, mode in [
            ("来源 DXF 图纸", self.source, "dxf"),
            ("SolidWorks 程序", self.sw_exe, "exe"),
            ("结果父目录", self.parent_path, "dir"),
        ]:
            row = ttk.Frame(body)
            row.pack(fill="x", pady=3)
            ttk.Label(row, text=label, width=18).pack(side="left")
            ttk.Entry(row, textvariable=var).pack(side="left", fill="x", expand=True)
            ttk.Button(row, text="选择", command=lambda v=var, m=mode: self._choose(v, m)).pack(side="left", padx=6)
            if mode == "dxf":
                ttk.Button(row, text="识别基线(只读)", command=self.inspect_baseline).pack(side="left")

        btn_row = ttk.Frame(body)
        btn_row.pack(fill="x", pady=6)
        ttk.Button(btn_row, text="预览改型与锁死接口（不启动 CAD）", command=self.preview).pack(side="left")

        self.tree = ttk.Treeview(body, columns=("item", "baseline", "target"), show="headings", height=9)
        for col, title, w in (
            ("item", "核对项", 210),
            ("baseline", "原图基线 / 锁定值", 290),
            ("target", "目标值 / 约束说明", 330),
        ):
            self.tree.heading(col, text=title, anchor="w")
            self.tree.column(col, width=w, anchor="w", stretch=(col == "target"))
        self.tree.pack(fill="both", expand=True, pady=6)

        self.summary = tk.StringVar(value="请选择 DXF 图纸并填写目标总长，先预览后再勾选确认。")
        ttk.Label(body, textvariable=self.summary, wraplength=850, justify="left").pack(fill="x", pady=4)
        self.confirmed = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            body,
            text="已核对原长、目标总长及锁死配合接口，仅生成新的副本（绝不改动原图）",
            variable=self.confirmed,
            command=self.buttons,
        ).pack(anchor="w")
        self.queue_button = ttk.Button(body, text="加入任务队列", command=self.enqueue, state="disabled")
        self.queue_button.pack(anchor="w", pady=6)
        self.status = tk.StringVar(value="仅作工程核验前建模，不自动批准生产；材料与公差仍需人工签认。")
        ttk.Label(body, textvariable=self.status, wraplength=850).pack(anchor="w")

        for var in (
            self.kind_label,
            self.source,
            self.variant_index,
            self.target_length_mm,
            self.configuration_name,
            self.quantity,
            self.sw_exe,
            self.parent_path,
        ):
            var.trace_add("write", self.invalidate)

    def _part_kind(self) -> str:
        return "roller" if "roller" in self.kind_label.get() else "turned"

    def _choose(self, var, mode: str):
        from tkinter import filedialog

        if mode == "dir":
            path = filedialog.askdirectory(parent=self.window)
        elif mode == "exe":
            path = filedialog.askopenfilename(parent=self.window, filetypes=[("SolidWorks", "SLDWORKS.exe")])
        else:
            path = filedialog.askopenfilename(parent=self.window, filetypes=[("DXF 图纸", "*.dxf")])
        if path:
            var.set(path)
            if mode == "dxf":
                self.inspect_baseline()

    def load_cad_source(self, source_path, *, part_kind="roller", variant_index=0):
        self.kind_label.set("滚筒 (roller)" if part_kind == "roller" else "车件 (turned)")
        self.variant_index.set(str(int(variant_index or 0)))
        self.source.set(str(source_path))
        return self.inspect_baseline()

    def _clear_tree(self):
        for item in self.tree.get_children():
            self.tree.delete(item)

    def _populate_tree(self, info_or_req: dict, is_preview: bool):
        self._clear_tree()
        if not is_preview:
            self.tree.insert(
                "",
                "end",
                values=("基线总长", f"{info_or_req['baseline_length_mm']:g} mm", f"最小允许总长 >= {info_or_req['min_length_mm']:g} mm"),
            )
            for k, v in (info_or_req.get("locked_interfaces") or {}).items():
                self.tree.insert("", "end", values=(f"锁定 · {k}", str(v), "保持原图值不变"))
            if info_or_req.get("stretch_segment"):
                ss = info_or_req["stretch_segment"]
                self.tree.insert(
                    "",
                    "end",
                    values=(
                        "轴向拉伸段",
                        f"[{ss['segment_start_mm']:g}, {ss['segment_end_mm']:g}] (长 {ss['span_mm']:g} mm)",
                        f"左肩保留 {ss['left_locked_mm']:g} mm / 右肩保留 {ss['right_locked_mm']:g} mm",
                    ),
                )
        else:
            req = info_or_req
            self.tree.insert(
                "",
                "end",
                values=("总长改动", f"{req['baseline_length_mm']:g} mm", f"{req['target_length_mm']:g} mm（增量 {req['delta_mm']:+g} mm）"),
            )
            if req.get("barrel_layout"):
                bl = req["barrel_layout"]
                self.tree.insert(
                    "",
                    "end",
                    values=(
                        "滚筒筒身联动",
                        f"{bl['barrel_length_before_mm']:g} mm",
                        f"{bl['barrel_length_after_mm']:g} mm（两端伸出固定各 {bl['shaft_stickout_each_end_mm']:g} mm）",
                    ),
                )
            if req.get("stretch_segment"):
                ss = req["stretch_segment"]
                self.tree.insert(
                    "",
                    "end",
                    values=(
                        "车件轴肩锁死策略",
                        f"左端 {ss['left_locked_mm']:g} mm + 右端 {ss['right_locked_mm']:g} mm",
                        f"等径中段拉伸后整长 {ss['resized_length_mm']:g} mm",
                    ),
                )
            for k, v in (req.get("locked_interfaces") or {}).items():
                self.tree.insert("", "end", values=(f"锁定接口 · {k}", str(v), "严禁修改"))

    def inspect_baseline(self):
        self.invalidate()
        try:
            from roller_turned_workflow import load_roller_from_dxf, load_turned_from_dxf

            kind = self._part_kind()
            idx = int((self.variant_index.get() or "0").strip())
            info = (
                load_roller_from_dxf(self.source.get().strip(), idx)
                if kind == "roller"
                else load_turned_from_dxf(self.source.get().strip(), idx)
            )
            self.baseline = info
            if not self.target_length_mm.get().strip():
                self.target_length_mm.set(f"{info['baseline_length_mm']:g}")
            self._populate_tree(info, is_preview=False)
            self.summary.set(
                f"已识别 {info['label']}（变体 {idx + 1}/{info['variant_count']}），请填写目标总长后点击预览。"
            )
            self.status.set("已只读读取原图接口约束；修改总长并预览后才可入队。")
            return info
        except Exception as exc:
            self.error(exc)
            return None

    def invalidate(self, *_):
        self.request = None
        self.confirmed.set(False)
        self.buttons()
        self.summary.set("输入已变化，请重新预览。")
        self.status.set("旧预览已清除，请先预览核对后再加入任务队列。")

    def buttons(self):
        state = "normal" if self.request is not None and self.confirmed.get() else "disabled"
        self.queue_button.configure(state=state)

    def preview(self):
        self.invalidate()
        try:
            from roller_turned_workflow import prepare_roller_turned_request

            kind = self._part_kind()
            idx = int((self.variant_index.get() or "0").strip())
            target_len = float(self.target_length_mm.get().strip())
            qty = int((self.quantity.get() or "1").strip())
            cfg = self.configuration_name.get().strip() or None
            req = prepare_roller_turned_request(
                part_kind=kind,
                source_path=self.source.get().strip(),
                target_length_mm=target_len,
                variant_index=idx,
                configuration_name=cfg,
                quantity=qty,
            )
            self._populate_tree(req, is_preview=True)
            self.request = req
            self.summary.set(
                f"{req['label']} | 总长 {req['baseline_length_mm']:g} → {req['target_length_mm']:g} mm ({req['delta_mm']:+g} mm) | 数量 {req['quantity']}"
            )
            self.status.set("预览完成，请核对上方锁定接口与目标总长后勾选确认。")
            self.buttons()
            return req
        except Exception as exc:
            self.error(exc)
            return None

    def enqueue(self):
        if self.request is None or not self.confirmed.get():
            return False
        try:
            from project_workbench import build_command, confirm_job

            parent = Path(self.parent_path.get()).expanduser().resolve(strict=True)
            if not parent.is_dir():
                raise ValueError("结果父目录必须是已有文件夹")
            kind_cn = "滚筒改型" if self.request["part_kind"] == "roller" else "车件改型"
            output = parent / f"{kind_cn}-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
            job = confirm_job(
                {
                    "kind": "roller_turned_parametric",
                    "action": "generate",
                    "name": kind_cn,
                    "source": self.request["source"],
                    "rt_request": self.request,
                    "sw_exe": self.sw_exe.get(),
                    "output": str(output),
                }
            )
            build_command(job)
            if self.on_queue(job):
                self.confirmed.set(False)
                self.buttons()
                self.status.set("已加入任务队列；返回主窗口点击开始运行。")
                return True
        except Exception as exc:
            self.invalidate()
            self.error(exc)
        return False

    def error(self, exc):
        from app_logging import get_journal

        get_journal().exception("roller_turned_form_failed", exc)
        self.status.set("未通过：" + str(exc))

    def close(self):
        self.closed = True
        self.window.destroy()
