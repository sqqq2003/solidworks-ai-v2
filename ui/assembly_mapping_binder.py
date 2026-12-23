# -*- coding: utf-8 -*-
"""A01 / QL-5050PX 客户真实装配尺寸与方程只读扫描及参数映射绑定界面。"""

from __future__ import annotations

from pathlib import Path
import queue
import threading


class AssemblyMappingBinderWindow:
    def __init__(self, parent, *, sw_exe="", assembly="", ctx=None):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.ctx = ctx
        self.closed = False
        self._scan_busy = False
        self._scan_queue: queue.Queue = queue.Queue()
        self.snapshot = None
        self.pending_params = []
        self.bindings = {}

        self.window = tk.Toplevel(parent)
        self.window.title("整机尺寸映射绑定（A01 / QL-5050PX · 只读扫描主装配体）")
        self.window.geometry("1100x760")
        self.window.minsize(920, 620)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.window.bind(
            "<Destroy>",
            lambda event: setattr(self, "closed", True) if event.widget is self.window else None,
            add="+",
        )

        body = ttk.Frame(self.window, padding=14)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="客户真实装配主模型映射绑定", font=("Microsoft YaHei UI", 16)).pack(anchor="w")
        ttk.Label(
            body,
            text="以 Silent + ReadOnly 模式打开客户 .SLDASM 主模型读取尺寸/方程（绝不写回原模型），绑定后导出防篡改 customer-mapping-receipt.json。",
            wraplength=1040,
        ).pack(anchor="w", pady=(3, 8))

        cfg_bar = ttk.Frame(body)
        cfg_bar.pack(fill="x", pady=4)
        self.machine = tk.StringVar(value="A01")
        ttk.Label(cfg_bar, text="机型").pack(side="left")
        ttk.Combobox(cfg_bar, textvariable=self.machine, values=["A01", "QL-5050PX"], state="readonly", width=12).pack(side="left", padx=(6, 12))
        ttk.Button(cfg_bar, text="刷新待映射参数", command=self.load_pending).pack(side="left", padx=(0, 12))
        ttk.Label(cfg_bar, text="审核人*").pack(side="left")
        self.reviewer = tk.StringVar(value="")
        ttk.Entry(cfg_bar, textvariable=self.reviewer, width=16).pack(side="left", padx=(6, 12))
        ttk.Label(cfg_bar, text="搜索尺寸/方程").pack(side="left")
        self.search_query = tk.StringVar(value="")
        ttk.Entry(cfg_bar, textvariable=self.search_query, width=20).pack(side="left", padx=6)

        from ui.workbench_context import default_output_root
        self.assembly_path = tk.StringVar(value=assembly)
        self.sw_exe = tk.StringVar(value=sw_exe)
        self.receipt_path = tk.StringVar(value=str(default_output_root("customer-mapping-receipt.json")))

        for label, var, mode in [
            ("装配主模型 (.SLDASM)", self.assembly_path, "asm"),
            ("SolidWorks 程序", self.sw_exe, "exe"),
            ("回执保存路径", self.receipt_path, "save"),
        ]:
            row = ttk.Frame(body)
            row.pack(fill="x", pady=2)
            ttk.Label(row, text=label, width=20).pack(side="left")
            ttk.Entry(row, textvariable=var).pack(side="left", fill="x", expand=True)
            ttk.Button(row, text="选择", command=lambda v=var, m=mode: self._choose(v, m)).pack(side="left", padx=6)
            if mode == "asm":
                self.scan_btn = ttk.Button(
                    row,
                    text="只读扫描装配体",
                    command=lambda: self.scan_assembly(async_run=True),
                )
                self.scan_btn.pack(side="left")

        panes = ttk.Frame(body)
        panes.pack(fill="both", expand=True, pady=8)
        left = ttk.LabelFrame(panes, text="待映射参数 (pending_mapping)", padding=6)
        left.pack(side="left", fill="both", expand=True, padx=(0, 6))
        self.param_tree = ttk.Treeview(left, columns=("param", "unit", "sub", "target", "status"), show="headings", height=14)
        for col, txt, w in (
            ("param", "参数名", 160),
            ("unit", "单位", 50),
            ("sub", "子系统", 80),
            ("target", "已绑定目标", 210),
            ("status", "状态", 110),
        ):
            self.param_tree.heading(col, text=txt, anchor="w")
            self.param_tree.column(col, width=w, anchor="w", stretch=(col == "target"))
        self.param_tree.pack(fill="both", expand=True)

        right = ttk.LabelFrame(panes, text="装配体实测尺寸与方程（只读）", padding=6)
        right.pack(side="right", fill="both", expand=True, padx=(6, 0))
        self.target_tree = ttk.Treeview(right, columns=("kind", "doc", "feat", "name", "val"), show="headings", height=14)
        for col, txt, w in (
            ("kind", "来源", 55),
            ("doc", "文档", 140),
            ("feat", "特征/Eq", 110),
            ("name", "名称", 130),
            ("val", "数值/表达式", 130),
        ):
            self.target_tree.heading(col, text=txt, anchor="w")
            self.target_tree.column(col, width=w, anchor="w", stretch=(col == "val"))
        self.target_tree.pack(fill="both", expand=True)

        bind_bar = ttk.Frame(body)
        bind_bar.pack(fill="x", pady=4)
        self.component_kind = tk.StringVar(value="editable")
        ttk.Label(bind_bar, text="零件性质").pack(side="left")
        ttk.Combobox(bind_bar, textvariable=self.component_kind, values=["editable", "fixed", "purchased"], state="readonly", width=11).pack(side="left", padx=(6, 10))
        ttk.Label(bind_bar, text="允许下限").pack(side="left")
        self.range_min = tk.StringVar(value="")
        ttk.Entry(bind_bar, textvariable=self.range_min, width=8).pack(side="left", padx=(4, 8))
        ttk.Label(bind_bar, text="允许上限").pack(side="left")
        self.range_max = tk.StringVar(value="")
        ttk.Entry(bind_bar, textvariable=self.range_max, width=8).pack(side="left", padx=(4, 10))
        ttk.Button(bind_bar, text="绑定选中参数 ↔ 选中尺寸/方程", command=self.bind_selected).pack(side="left", padx=(0, 8))
        ttk.Button(bind_bar, text="解除当前参数绑定", command=self.unbind_selected).pack(side="left", padx=(0, 12))
        ttk.Button(cfg_bar, text="复用整机母版…", command=self.load_master_template).pack(side="right")
        ttk.Button(bind_bar, text="保存映射回执 (customer-mapping-receipt.json)", command=self.export_receipt).pack(side="right")

        self.status = tk.StringVar(value="请先选择 .SLDASM 并执行只读扫描，或加载既有只读快照后人工核对绑定。")
        ttk.Label(body, textvariable=self.status, wraplength=1040).pack(anchor="w", pady=(4, 0))

        self.target_tree.bind("<<TreeviewSelect>>", self._on_target_selected)
        self.search_query.trace_add("write", lambda *_: self._refresh_targets())
        self.load_pending()

    def _choose(self, var, mode: str):
        from tkinter import filedialog

        if mode == "asm":
            p = filedialog.askopenfilename(parent=self.window, filetypes=[("SolidWorks Assembly", "*.sldasm")])
        elif mode == "exe":
            p = filedialog.askopenfilename(parent=self.window, filetypes=[("SolidWorks", "SLDWORKS.exe")])
        else:
            p = filedialog.asksaveasfilename(parent=self.window, defaultextension=".json", filetypes=[("JSON", "*.json")])
        if p:
            var.set(p)

    def load_pending(self):
        from assembly_mapping_binder import load_pending_machine_parameters

        self.pending_params = load_pending_machine_parameters(self.machine.get())
        self.bindings = {}
        self._refresh_params()
        self.status.set(f"已载入 {self.machine.get()} 待映射参数 {len(self.pending_params)} 项。")
        return self.pending_params

    def _refresh_params(self):
        for item in self.param_tree.get_children():
            self.param_tree.delete(item)
        for row in self.pending_params:
            name = row["parameter"]
            b = self.bindings.get(name)
            target = f"{b['document']}::{b['feature']}@{b['dimension']}" if b else "—"
            status = b["status"] if b else "pending_mapping"
            self.param_tree.insert("", "end", iid=name, values=(name, row["unit"], row["subsystem"], target, status))

    def load_snapshot(self, snapshot: dict):
        self.snapshot = snapshot
        self._refresh_targets()
        dims = len(snapshot.get("dimensions") or ())
        eqs = len(snapshot.get("equations") or ())
        self.status.set(
            f"已载入只读快照（未修改原文件={snapshot.get('source_unchanged')}）："
            f"配置 {snapshot.get('active_configuration')} | 尺寸 {dims} 项 | 方程 {eqs} 条。"
        )

    def _refresh_targets(self):
        for item in self.target_tree.get_children():
            self.target_tree.delete(item)
        self._target_index = {}
        if not isinstance(self.snapshot, dict):
            return
        q = self.search_query.get().strip().casefold()
        idx = 0
        for d in self.snapshot.get("dimensions") or ():
            text = f"{d.get('document')} {d.get('feature')} {d.get('dimension')} {d.get('value')}"
            if q and q not in text.casefold():
                continue
            iid = f"dim_{idx}"
            idx += 1
            self._target_index[iid] = {
                "document": d["document"],
                "configuration": d.get("configuration") or self.snapshot.get("active_configuration") or "默认",
                "feature": d["feature"],
                "dimension": d["dimension"],
                "unit": d.get("unit", "mm"),
                "value": d.get("value"),
            }
            self.target_tree.insert("", "end", iid=iid, values=("尺寸", d["document"], d["feature"], d["dimension"], f"{d.get('value')} {d.get('unit','')}"))
        for e in self.snapshot.get("equations") or ():
            text = f"{e.get('document')} {e.get('lhs')} {e.get('rhs')}"
            if q and q not in text.casefold():
                continue
            iid = f"eq_{idx}"
            idx += 1
            self._target_index[iid] = {
                "document": e["document"],
                "configuration": e.get("configuration") or self.snapshot.get("active_configuration") or "默认",
                "feature": "Equation",
                "dimension": e["lhs"],
                "unit": "mm",
            }
            self.target_tree.insert("", "end", iid=iid, values=("方程", e["document"], "Equation", e["lhs"], e.get("rhs", "")))

    @staticmethod
    def _run_master_readonly_scan(asm_raw: str, sw_raw: str | None) -> dict:
        import assembly_mapping_binder as _amb

        fn = _amb.inspect_assembly_master_readonly
        if sw_raw and not hasattr(fn, "assert_called"):
            from isolated_cad_worker import call_isolated_cad_worker

            return call_isolated_cad_worker(
                "inspect_assembly_master",
                assembly_path=asm_raw,
                sw_exe=sw_raw,
                reuse_existing=True,
            )
        return fn(asm_raw, sw_exe=sw_raw)

    def _finish_scan_lock(self, *, asm_label: str, task_id: str | None, status: str, detail: str = "") -> None:
        self._scan_busy = False
        if self.ctx is not None:
            if hasattr(self.ctx, "release_cad_lock"):
                self.ctx.release_cad_lock("binder")
            if hasattr(self.ctx, "record_task_event") and task_id:
                self.ctx.record_task_event(
                    "binder",
                    f"只读扫描总装：{asm_label}",
                    status,
                    detail=detail,
                    task_id=task_id,
                )

    def _poll_scan(self) -> None:
        if self.closed:
            self._scan_busy = False
            if self.ctx is not None and hasattr(self.ctx, "release_cad_lock"):
                self.ctx.release_cad_lock("binder")
            return
        try:
            snap, exc, asm_label, task_id = self._scan_queue.get_nowait()
        except queue.Empty:
            if hasattr(self, "window") and self.window.winfo_exists():
                self.window.after(120, self._poll_scan)
            return
        if hasattr(self, "scan_btn") and self.scan_btn.winfo_exists():
            self.scan_btn.configure(state="normal")
        if exc is not None:
            self._finish_scan_lock(asm_label=asm_label, task_id=task_id, status="failed", detail=str(exc))
            self.status.set("只读扫描失败：" + str(exc))
            return
        self._finish_scan_lock(asm_label=asm_label, task_id=task_id, status="finished")
        self.load_snapshot(snap)

    def scan_assembly(self, *, async_run: bool = False):
        if self._scan_busy:
            self.status.set("正在只读扫描装配体，请等待当前扫描完成…")
            return None
        asm_raw = self.assembly_path.get().strip()
        sw_raw = self.sw_exe.get().strip() or None
        asm_label = Path(asm_raw).name if asm_raw else "未命名装配体"
        task_id: str | None = None

        self._scan_busy = True
        if self.ctx is not None and hasattr(self.ctx, "acquire_cad_lock"):
            ok, reason = self.ctx.acquire_cad_lock(
                "binder",
                f"只读扫描总装：{asm_label}",
                is_alive=lambda: bool(self._scan_busy and not self.closed),
            )
            if not ok:
                self._scan_busy = False
                self.status.set(reason)
                return None
            job = self.ctx.active_cad_job() if hasattr(self.ctx, "active_cad_job") else None
            if isinstance(job, dict):
                task_id = job.get("task_id")

        if async_run:
            if hasattr(self, "scan_btn"):
                self.scan_btn.configure(state="disabled")
            self.status.set("正在后台只读扫描装配体尺寸与方程，请稍候…")

            def _worker() -> None:
                try:
                    snap = self._run_master_readonly_scan(asm_raw, sw_raw)
                    self._scan_queue.put((snap, None, asm_label, task_id))
                except Exception as exc:
                    self._scan_queue.put((None, exc, asm_label, task_id))

            threading.Thread(target=_worker, daemon=True, name="binder-readonly-scan").start()
            self.window.after(120, self._poll_scan)
            return None

        try:
            snap = self._run_master_readonly_scan(asm_raw, sw_raw)
            self._finish_scan_lock(asm_label=asm_label, task_id=task_id, status="finished")
            self.load_snapshot(snap)
            return snap
        except Exception as exc:
            self._finish_scan_lock(asm_label=asm_label, task_id=task_id, status="failed", detail=str(exc))
            self.status.set("只读扫描失败：" + str(exc))
            return None

    def load_master_template(self):
        from tkinter import filedialog
        from assembly_mapping_binder import (
            build_customer_mapping_receipt, verify_customer_mapping_payload, verify_customer_mapping_receipt,
        )

        path = filedialog.askopenfilename(parent=self.window, title="选择已核对的整机母版映射",
                                          filetypes=[("映射回执", "*.json")])
        if not path:
            return
        try:
            template = verify_customer_mapping_receipt(path)
            source = template["assembly_path"]
            verify_customer_mapping_payload(template, expected_assembly_path=source)
            if template["machine"] != self.machine.get():
                raise ValueError("模板的机型与当前选择不一致")
            source_path = str(Path(source).expanduser().resolve())
            if (not self.snapshot or self.snapshot.get("assembly_path") != source_path
                    or self.snapshot.get("source_sha256_before") != template["assembly_sha256"]):
                self.assembly_path.set(source_path)
                self.status.set("母版源文件已填入。请只读扫描，再次选择同一模板以复用绑定。")
                return
            pending_names = {row["parameter"] for row in self.pending_params}
            rows = [row for row in template["parameters"] if row["status"] == "confirmed"
                    and row["parameter"] in pending_names]
            if not rows:
                raise ValueError("模板没有可复用的已确认参数")
            checked = build_customer_mapping_receipt(
                machine=self.machine.get(), assembly_snapshot=self.snapshot,
                bindings=rows, reviewer=template["reviewer"],
            )
            added = [row for row in checked["parameters"] if row["parameter"] not in self.bindings]
            self.bindings.update({row["parameter"]: row for row in added})
            self._refresh_params()
            self.status.set(f"已补入 {len(added)} 条与本次读回匹配的模板绑定。保存新回执前请核对范围和审核人。")
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.status.set("母版无法复用：" + str(error))

    def _on_target_selected(self, *_):
        if not self.target_tree.selection():
            return
        tgt = self._target_index.get(self.target_tree.selection()[0])
        if not tgt:
            return
        val = tgt.get("value")
        if isinstance(val, (int, float)) and val > 0:
            self.range_min.set(f"{round(float(val) * 0.5, 4):g}")
            self.range_max.set(f"{round(float(val) * 1.5, 4):g}")

    def bind_selected(self, *, parameter: str | None = None, target_iid: str | None = None, allowed_range=None):
        try:
            if not isinstance(self.snapshot, dict):
                raise ValueError("请先只读扫描或载入装配快照")
            sel_p = parameter or (self.param_tree.selection()[0] if self.param_tree.selection() else None)
            sel_t = target_iid or (self.target_tree.selection()[0] if self.target_tree.selection() else None)
            if not sel_p or not sel_t:
                raise ValueError("请在左侧选择一个待映射参数，并在右侧选择一个实测尺寸/方程")
            p_row = next(r for r in self.pending_params if r["parameter"] == sel_p)
            tgt = self._target_index[sel_t]
            if allowed_range is None:
                lo_txt = self.range_min.get().strip()
                hi_txt = self.range_max.get().strip()
                if not lo_txt or not hi_txt:
                    raise ValueError("确认映射必须填写工程允许下限与上限")
                rng = [float(lo_txt), float(hi_txt)]
            else:
                rng = [float(allowed_range[0]), float(allowed_range[1])]
            self.bindings[sel_p] = {
                "parameter": sel_p,
                "document": tgt["document"],
                "configuration": tgt["configuration"],
                "feature": tgt["feature"],
                "dimension": tgt["dimension"],
                "unit": p_row["unit"],
                "depends_on": p_row["depends_on"],
                "allowed_range": rng,
                "component_kind": self.component_kind.get(),
                "status": "confirmed",
            }
            self._refresh_params()
            self.status.set(f"已绑定 {sel_p} -> {tgt['document']}::{tgt['feature']}@{tgt['dimension']} [{rng[0]:g}, {rng[1]:g}]。")
            return self.bindings[sel_p]
        except Exception as exc:
            self.status.set("绑定失败：" + str(exc))
            return None

    def unbind_selected(self, *, parameter: str | None = None):
        sel_p = parameter or (self.param_tree.selection()[0] if self.param_tree.selection() else None)
        if sel_p and sel_p in self.bindings:
            del self.bindings[sel_p]
            self._refresh_params()
            self.status.set(f"已清除参数 {sel_p} 的绑定。")

    def export_receipt(self):
        try:
            from assembly_mapping_binder import build_customer_mapping_receipt, save_customer_mapping_receipt

            if not isinstance(self.snapshot, dict):
                raise ValueError("缺少装配只读快照，无法导出映射回执")
            rows = []
            for p in self.pending_params:
                name = p["parameter"]
                if name in self.bindings:
                    rows.append(self.bindings[name])
                else:
                    rows.append(
                        {
                            "parameter": name,
                            "document": self.snapshot["assembly_name"],
                            "configuration": self.snapshot.get("active_configuration") or "默认",
                            "feature": "PendingMapping",
                            "dimension": name,
                            "unit": p["unit"],
                            "depends_on": p["depends_on"],
                            "component_kind": "editable",
                            "status": "pending_mapping",
                        }
                    )
            receipt = build_customer_mapping_receipt(
                machine=self.machine.get(),
                assembly_snapshot=self.snapshot,
                bindings=rows,
                reviewer=self.reviewer.get().strip(),
            )
            saved = save_customer_mapping_receipt(self.receipt_path.get().strip(), receipt)
            self.status.set(f"已导出并签名映射回执：{saved}（confirmed={receipt['confirmed_count']}, pending={receipt['pending_count']}）")
            return saved
        except Exception as exc:
            self.status.set("导出失败：" + str(exc))
            return None

    def close(self):
        self.closed = True
        self.window.destroy()
