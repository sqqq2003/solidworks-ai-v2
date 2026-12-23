"""Offline desktop selection of a rodless cylinder for a package pusher."""
import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from design_platform import rodless_pusher as model


JSON_FILES = [("JSON 文件", "*.json")]


def _show_text(widget, text):
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("1.0", text)
    widget.configure(state="disabled")


class PusherWindow(tk.Toplevel):
    def __init__(self, parent, *, brief="", assembly_path="", on_saved=None):
        super().__init__(parent)
        self.title("推包机构 · 无杆气缸选型")
        self.geometry(f"{min(1000, self.winfo_screenwidth() - 40)}x{min(740, self.winfo_screenheight() - 95)}")
        self.brief = str(brief or "")
        self.assembly_path = str(assembly_path or "")
        self.on_saved = on_saved
        self.last_saved = None
        self.catalogue = None
        self.result = None
        self.rows = {}
        self.fields = {}
        self.catalogue_name = tk.StringVar(self)
        self.status = tk.StringVar(self)

        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        if self.brief or self.assembly_path:
            context = ttk.Frame(body)
            context.pack(fill="x", pady=(0, 5))
            for label, value in (("需求", self.brief), ("关联装配", self.assembly_path)):
                if value:
                    row = ttk.Frame(context)
                    row.pack(fill="x")
                    ttk.Label(row, text=label, width=10).pack(side="left")
                    var = tk.StringVar(self, value=value.replace("\n", " "))
                    entry = ttk.Entry(row, textvariable=var, state="readonly")
                    entry.context_var = var
                    entry.pack(side="left", fill="x", expand=True)

        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Label(bar, text="型号目录", width=10).pack(side="left")
        ttk.Entry(bar, textvariable=self.catalogue_name, state="readonly").pack(side="left", fill="x", expand=True)
        ttk.Button(bar, text="选择目录 JSON…", command=self.choose_catalogue).pack(side="left", padx=4)
        ttk.Button(bar, text="使用内置目录", command=self.load_catalogue).pack(side="left")

        footer = ttk.Frame(body)
        footer.pack(side="bottom", fill="x", pady=(8, 0))
        ttk.Button(footer, text="查看已存记录…", command=self.open_report).pack(side="left")
        self.confirm_button = ttk.Button(footer, text="确认采购 BOM…", command=lambda: self.save(True))
        self.confirm_button.pack(side="right")
        ttk.Button(footer, text="保存草稿…", command=self.save).pack(side="right", padx=6)

        form = ttk.LabelFrame(body, text="推包工况（未知项可留空）", padding=8)
        form.pack(fill="x")
        initial = model.parse_brief(self.brief)
        for i, (key, (label, unit)) in enumerate(model.FIELD_DEFS.items()):
            row, group = divmod(i, 3)
            col = group * 2
            ttk.Label(form, text=f"{label} ({unit})" if unit else label).grid(
                row=row, column=col, sticky="e", padx=(6, 3), pady=2)
            var = tk.StringVar(self, value=initial.get(key, ""))
            self.fields[key] = var
            ttk.Entry(form, width=9, textvariable=var).grid(row=row, column=col + 1, sticky="ew", padx=(0, 5))
            form.columnconfigure(col + 1, weight=1)
        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=6)
        ttk.Button(actions, text="筛选型号", command=self.screen).pack(side="left", padx=(0, 8))
        ttk.Label(actions, textvariable=self.status, wraplength=705).pack(side="left", fill="x", expand=True)
        results = ttk.Panedwindow(body, orient="vertical")
        results.pack(fill="both", expand=True)
        table = ttk.Frame(results)
        self.tree = ttk.Treeview(table, show="headings", columns=("part", "status", "reason"), height=5,
                                 selectmode="browse")
        for key, title, width in (("part", "订货号", 190), ("status", "初筛", 85), ("reason", "筛选依据", 410)):
            self.tree.heading(key, text=title, anchor="w")
            self.tree.column(key, width=width, minwidth=60, stretch=key == "reason", anchor="w")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        results.add(table, weight=1)
        self.detail = ScrolledText(results, wrap="word", width=50, height=5, font="TkDefaultFont", padx=6, pady=4)
        results.add(self.detail.frame, weight=1)
        self.tree.bind("<<TreeviewSelect>>", self.show_selection)
        for var in self.fields.values():
            var.trace_add("write", self.invalidate)
        self.load_catalogue()

    def invalidate(self, *_):
        self.result = None
        self.rows.clear()
        self.tree.delete(*self.tree.get_children())
        self.confirm_button.state(["disabled"])
        self.status.set("请按当前工况筛选型号。")
        _show_text(self.detail, "")

    def choose_catalogue(self):
        path = filedialog.askopenfilename(parent=self, title="选择本地型号目录", filetypes=JSON_FILES)
        if path:
            self.load_catalogue(path)

    def load_catalogue(self, path=None):
        self.invalidate()
        self.catalogue = None
        self.catalogue_name.set(str(path) if path else "内置型号目录")
        try:
            self.catalogue = model.load_catalogue(path)
        except (OSError, ValueError, KeyError, TypeError) as err:
            self.status.set(f"目录读取失败，请重新选择。{err}")

    def values(self):
        return {key: var.get().strip() for key, var in self.fields.items() if var.get().strip()}

    def screen(self):
        self.invalidate()
        if self.catalogue is None:
            self.status.set("请先选择可读取的型号目录。")
            return
        try:
            self.result = model.evaluate(self.catalogue, self.values())
        except (ValueError, TypeError) as err:
            self.status.set(f"请核对工况。{err}")
            return
        self.rows = {row["id"]: row for row in self.result["candidates"]}
        missing = [model.FIELD_DEFS[key][0] for key in self.result["missing"]]
        if missing:
            self.status.set("待补工况 · " + "、".join(missing))
        else:
            eligible = sum(row["status"] == "needs_review" for row in self.rows.values())
            self.status.set(f"{len(self.rows)} 个型号，{eligible} 个待工程校核。")
        for key, row in self.rows.items():
            summary = next(iter(row["reasons"] or row["checks"]), "")
            state = "待校核" if row["status"] == "needs_review" else "已淘汰"
            self.tree.insert("", "end", iid=key, values=(row["part_number"], state, summary))
        self.show_selection()

    def selected(self):
        selection = self.tree.selection()
        return self.rows.get(selection[0]) if selection else None

    def show_selection(self, _event=None):
        if self.result is None:
            return
        row = self.selected()
        lines = list(self.result["warnings"])
        if row:
            lines += [f"订货号　{row['part_number']}", f"目录来源　{row['source']}"]
            lines += [f"• {reason}" for reason in row["reasons"]]
            lines += [f"• {check}" for check in row["checks"]]
        elif self.rows:
            lines.append("选择型号查看目录来源及各项校核。")
        _show_text(self.detail, "\n".join(lines))
        eligible = row and row["status"] == "needs_review" and not self.result["missing"]
        self.confirm_button.state(["!disabled" if eligible else "disabled"])

    def save(self, confirmed=False):
        if self.catalogue is None:
            self.status.set("请先选择可读取的型号目录。")
            return
        row = self.selected() if confirmed else None
        result = self.result
        review = None
        if confirmed:
            if not row or not result or result["missing"] or row["status"] != "needs_review":
                self.status.set("请补齐工况、筛选并选中待校核型号。")
                return
            review = filedialog.askopenfilename(parent=self, title="选择此型号在当前工况下已确认的校核单",
                                                filetypes=[("厂家或工程校核单", "*.pdf")])
            if not review:
                return
            accepted = messagebox.askyesno(
                "确认采购 BOM", f"订货号　{row['part_number']}\n校核单　{review}\n\n"
                "确认该校核单适用于本次工况及此订货号，并将该型号写入采购 BOM？", parent=self, default="no")
            if not accepted:
                return
        title = "保存含已确认采购 BOM 的选型记录" if confirmed else "保存选型草稿"
        path = filedialog.asksaveasfilename(parent=self, title=title, defaultextension=".json", filetypes=JSON_FILES,
                                            initialfile="推包选型-BOM.json" if confirmed else "推包选型-草稿.json")
        if not path:
            return
        if confirmed and (self.result is not result or self.selected() is not row):
            self.status.set("工况、目录或选中型号已变化，请重新核对。")
            return
        try:
            model.export_report(path, self.catalogue, self.values(), brief=self.brief, assembly_path=self.assembly_path,
                                candidate_id=row["id"] if row else None, review_file=review)
        except (OSError, ValueError, TypeError) as err:
            messagebox.showerror("保存失败", str(err), parent=self)
            return
        self.last_saved = Path(path)
        self.status.set(f"已保存{ '采购 BOM 记录' if confirmed else '草稿' } · {self.last_saved.name}")
        if self.on_saved:
            self.on_saved(str(self.last_saved))

    def open_report(self):
        options = {}
        if self.last_saved:
            options = dict(initialdir=str(self.last_saved.parent), initialfile=self.last_saved.name)
        path = filedialog.askopenfilename(parent=self, title="查看本地选型记录", filetypes=JSON_FILES, **options)
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as err:
            messagebox.showerror("记录读取失败", str(err), parent=self)
            return
        viewer = tk.Toplevel(self)
        viewer.title(f"选型记录 · {Path(path).name}")
        view = ScrolledText(viewer, wrap="word", width=90, height=32)
        view.pack(fill="both", expand=True)
        _show_text(view, json.dumps(data, ensure_ascii=False, indent=2))


def open_pusher_window(parent, *, brief="", assembly_path="", on_saved=None):
    return PusherWindow(parent, brief=brief, assembly_path=assembly_path, on_saved=on_saved)
