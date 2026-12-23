# -*- coding: utf-8 -*-
"""F1–F5 改型闭环桌面引导工作台：纯离线预检与差异核验，不启动 SolidWorks 或写入 CAD。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _read_json_file(path: str | Path) -> dict[str, Any]:
    target = Path(path).expanduser().resolve(strict=True)
    if not target.is_file():
        raise ValueError(f"请选择有效 JSON 文件：{path}")
    data = json.loads(target.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError(f"JSON 根节点必须是对象：{target.name}")
    return data


def save_json_report(data: dict[str, Any], destination: str | Path) -> Path:
    """原子新建导出 JSON 报告，拒绝覆盖已存在文件。"""
    target = Path(destination).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
    with target.open("x", encoding="utf-8") as stream:
        stream.write(payload + "\n")
    return target


def sample_ql5050px_widening_fixture() -> dict[str, Any]:
    """提供 QL-5050PX 改宽离线试算样板（仅作设计试算示例，非实机绑定）。"""
    ruleset = {
        "machine": "QL-5050PX",
        "variables": {
            "box_width": {"label": "箱宽", "unit": "mm"},
            "end_clearance": {"label": "端距", "unit": "mm", "default": 50.0},
            "roller_gap": {"label": "滚筒间隙", "unit": "mm", "default": 10.0},
            "conveyor_length": {"label": "输送段长", "unit": "mm", "default": 1100.0},
            "roller_pitch": {"label": "滚筒间距", "unit": "mm", "default": 100.0},
        },
        "rules": [
            {
                "id": "end_clearance",
                "name": "端距保持",
                "targets": ["guard_left"],
                "formula": "fixed",
                "value_mm": 50.0,
            },
            {
                "id": "beam_length",
                "name": "横梁长度",
                "targets": ["beam_left", "beam_right"],
                "formula": "linear",
                "expression": "box_width + 2 * end_clearance",
                "depends_on": ["box_width", "end_clearance"],
            },
            {
                "id": "roller_length",
                "name": "滚筒长度",
                "targets": ["roller_main"],
                "formula": "linear",
                "expression": "box_width - 2 * roller_gap",
                "depends_on": ["box_width", "roller_gap"],
            },
            {
                "id": "roller_count",
                "name": "滚筒数量",
                "targets": ["roller_main"],
                "formula": "count",
                "pitch_expression": "roller_pitch",
                "effective_length_expression": "conveyor_length - 2 * end_clearance",
                "constraint": {"min_pitch_mm": 60.0, "max_pitch_mm": 120.0},
            },
        ],
    }
    catalog = {
        "machine": {
            "id": "machine",
            "type": "assembly",
            "module": "machine",
            "component_kind": "editable",
            "children": [
                {"id": "beam_left", "ref": "beam_left"},
                {"id": "beam_right", "ref": "beam_right"},
                {"id": "roller_main", "ref": "roller_main"},
                {"id": "guard_left", "ref": "guard_left"},
                {"id": "motor_std", "ref": "motor_std"},
            ],
        },
        "beam_left": {"id": "beam_left", "type": "part", "module": "frame", "component_kind": "editable", "children": []},
        "beam_right": {"id": "beam_right", "type": "part", "module": "frame", "component_kind": "editable", "children": []},
        "roller_main": {"id": "roller_main", "type": "part", "module": "conveyor", "component_kind": "editable", "children": []},
        "guard_left": {"id": "guard_left", "type": "part", "module": "sealing", "component_kind": "editable", "children": []},
        "motor_std": {"id": "motor_std", "type": "part", "module": "left_drive", "component_kind": "purchased", "children": []},
    }
    return {
        "schema_version": 1,
        "sample_only": True,
        "note": "QL-5050PX 离线试算样板（非客户实机映射绑定）",
        "ruleset": ruleset,
        "catalog": catalog,
        "before_inputs": {"box_width": 500.0, "conveyor_length": 1100.0, "roller_pitch": 100.0},
        "after_inputs": {"box_width": 600.0, "conveyor_length": 1100.0, "roller_pitch": 100.0},
    }


def run_rules_and_impact(
    ruleset: dict[str, Any],
    catalog: dict[str, Any],
    before_inputs: dict[str, Any],
    after_inputs: dict[str, Any],
    *,
    rule_meta: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行 F4 设计规则求解 + F1 改型影响分析并生成中文摘要。"""
    from design_rules import compare_resize, evaluate_rules, resolve_variables, validate_ruleset
    from impact_analysis import analyze_impact, format_impact_report

    validation = validate_ruleset(ruleset)
    if not validation["valid"]:
        raise ValueError("设计规则校验失败：" + "；".join(validation["errors"]))

    resolved_before = resolve_variables(ruleset, before_inputs)
    resolved_after = resolve_variables(ruleset, after_inputs)
    for tag, res in (("改前输入", resolved_before), ("改后输入", resolved_after)):
        if res["conflicts"]:
            raise ValueError(f"{tag}参数异常：" + "；".join(res["conflicts"]))
        if res["missing"]:
            raise ValueError(f"{tag}缺少必需变量：{res['missing']}")

    resize = compare_resize(ruleset, before_inputs, after_inputs)
    evaluation = evaluate_rules(ruleset, resolved_after["resolved"])
    meta = rule_meta if rule_meta is not None else [
        {
            "id": rule["id"],
            "name": rule.get("name", rule["id"]),
            "targets": list(rule.get("targets", [])),
            "change_type": "count" if rule.get("formula") == "count" else "dimension",
            "depends_on": list(rule.get("depends_on", [])),
        }
        for rule in ruleset.get("rules", ())
    ]
    impact = analyze_impact(catalog, meta, resize["changes"])

    header_lines = [f"规则求值状态：{evaluation['status']} | 改型对比：{resize['status']}"]
    if evaluation.get("conflicts"):
        header_lines.append("⚠ 规则冲突：")
        for c in evaluation["conflicts"]:
            header_lines.append(f"  • {c.get('name', c.get('rule_id'))}: {c.get('conflict_reason', '冲突')}")
    report_text = "\n".join(header_lines) + "\n\n" + format_impact_report(impact)

    return {
        "schema_version": 1,
        "kind": "resize_rules_and_impact",
        "resize": resize,
        "evaluation": evaluation,
        "impact": impact,
        "report_text": report_text,
        "cad_executed": False,
        "production_approved": False,
    }


def run_feature_plan_and_verify(
    mod_request: dict[str, Any] | None,
    before_snapshot: dict[str, Any] | None,
    after_snapshot: dict[str, Any] | None,
    *,
    expectations: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行 F2 特征修改离线规划与特征级核验。"""
    from feature_modify import plan_feature_modifications
    from feature_verify import format_verification_report, verify_part_features

    if mod_request is None and not (before_snapshot is not None and after_snapshot is not None):
        raise ValueError("请至少提供“特征修改请求 JSON”，或同时提供“改前/改后特征快照 JSON”")

    plan = None
    verification = None
    sections: list[str] = []

    if mod_request is not None:
        plan = plan_feature_modifications(mod_request, before_snapshot)
        lines = [
            "═" * 52,
            f"  特征修改规划摘要 — {plan['part_id']} ({plan['configuration']})",
            "═" * 52,
            f"规划状态：{plan['status']} | 计划修改项：{len(plan['ordered_modifications'])}",
        ]
        for mod in plan["ordered_modifications"]:
            lines.append(
                f"  • [优先级{mod['execution_priority']}] {mod['feature']}.{mod['parameter']} -> {mod['target_value']} {mod['unit']}"
            )
        for item in plan["pending_confirmation"]:
            lines.append(f"  待确认：{item.get('reason')}")
        for c in plan["conflicts"]:
            lines.append(f"  冲突：{c.get('reason')}")
        for err in plan["errors"]:
            lines.append(f"  错误：{err}")
        lines.append(f"投产批准：{plan['production_approved']}")
        sections.append("\n".join(lines))

    if before_snapshot is not None and after_snapshot is not None:
        verification = verify_part_features(before_snapshot, after_snapshot, expectations=expectations)
        sections.append(format_verification_report(verification))

    return {
        "schema_version": 1,
        "kind": "feature_plan_and_verify",
        "plan": plan,
        "verification": verification,
        "report_text": "\n\n".join(sections),
        "cad_executed": False,
        "production_approved": False,
    }


def run_mate_diagnosis_and_proposals(
    assembly_state: dict[str, Any],
    *,
    replaced_components: list[str] | None = None,
    replaced_entities_map: dict[Any, Any] | None = None,
) -> dict[str, Any]:
    """执行 F3 装配配合诊断与无歧义修复候选分析。"""
    from mate_repair import diagnose_assembly_mates, format_mate_diagnosis_report, propose_mate_repairs

    diagnosis = diagnose_assembly_mates(assembly_state, replaced_components=replaced_components)
    proposals = propose_mate_repairs(assembly_state, diagnosis, replaced_entities_map=replaced_entities_map)
    report_text = format_mate_diagnosis_report(diagnosis, proposals)
    return {
        "schema_version": 1,
        "kind": "mate_diagnosis_and_proposals",
        "diagnosis": diagnosis,
        "proposals": proposals,
        "report_text": report_text,
        "cad_executed": False,
        "production_approved": False,
    }


def run_drawing_bom_sync(payload: dict[str, Any]) -> dict[str, Any]:
    """执行 F5 图纸/BOM 与模型同步检查。"""
    from drawing_bom_sync import format_sync_report, full_sync_check

    if not isinstance(payload, dict):
        raise ValueError("同步检查输入必须是 JSON 对象")
    sync = full_sync_check(
        payload.get("model_parts", []),
        payload.get("drawing_parts", []),
        payload.get("bom_entries", []),
        payload.get("assembly_parts", []),
        payload.get("available_drawings", []),
    )
    return {
        "schema_version": 1,
        "kind": "drawing_bom_sync_report",
        "sync": sync,
        "report_text": format_sync_report(sync),
        "cad_executed": False,
        "production_approved": False,
    }


def build_resize_workbench_panel(parent, *, host_window=None, journal=None) -> dict[str, Any]:
    """构建可嵌入主页面或独立弹窗的 F1–F5 改型闭环核验面板（只读离线分析）。"""
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    dlg_parent = host_window or parent
    body = ttk.Frame(parent, padding=14)
    body.pack(fill="both", expand=True)
    body.columnconfigure(0, weight=1)
    body.rowconfigure(1, weight=1)

    ttk.Label(
        body,
        text="按 规则影响 → 特征核验 → 配合诊断 → 图纸/BOM同步 顺序离线预检；不会启动 SolidWorks 或修改原件。",
    ).grid(row=0, column=0, sticky="w", pady=(0, 8))

    notebook = ttk.Notebook(body)
    notebook.grid(row=1, column=0, sticky="nsew")

    status_var = tk.StringVar(value="离线预检（未启动 SolidWorks，待工程人工确认）")
    ttk.Label(body, textvariable=status_var).grid(row=2, column=0, sticky="w", pady=(8, 0))

    tab_results: dict[str, dict[str, Any] | None] = {
        "rules": None,
        "features": None,
        "mates": None,
        "sync": None,
    }

    def _pick_file(var: tk.StringVar, title: str):
        path = filedialog.askopenfilename(parent=dlg_parent, title=title, filetypes=[("JSON 文件", "*.json"), ("All", "*.*")])
        if path:
            var.set(path)

    def _export_tab(key: str, default_name: str):
        data = tab_results.get(key)
        if not data:
            messagebox.showinfo("提示", "请先运行本页签分析后再导出 JSON。", parent=dlg_parent)
            return
        dest = filedialog.asksaveasfilename(
            parent=dlg_parent,
            defaultextension=".json",
            initialfile=default_name,
            filetypes=[("JSON 报告", "*.json")],
        )
        if not dest:
            return
        try:
            saved = save_json_report(data, dest)
            status_var.set(f"已导出：{saved.name} · 离线预检（未启动 SolidWorks，待工程人工确认）")
        except Exception as exc:
            messagebox.showerror("导出失败", str(exc), parent=dlg_parent)

    def _set_text(widget: tk.Text, content: str):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("end", content)
        widget.configure(state="disabled")

    def _record_journal(event: str, **payload):
        if journal is not None and hasattr(journal, "record"):
            try:
                journal.record(event, **payload)
            except Exception:
                pass

    # ---------------- ① 规则与影响 (F4+F1) ----------------
    t1 = ttk.Frame(notebook, padding=10)
    t1.columnconfigure(1, weight=1)
    t1.rowconfigure(3, weight=1)
    notebook.add(t1, text="① 规则与影响 (F4+F1)")

    rules_path_var = tk.StringVar()
    catalog_path_var = tk.StringVar()
    before_w_var = tk.StringVar(value="500")
    after_w_var = tk.StringVar(value="600")
    sample_state: dict[str, Any] = {"fixture": None}

    ttk.Label(t1, text="设计规则 JSON").grid(row=0, column=0, sticky="w", pady=3)
    ttk.Entry(t1, textvariable=rules_path_var).grid(row=0, column=1, sticky="ew", padx=6)
    ttk.Button(t1, text="选择", command=lambda: _pick_file(rules_path_var, "选择设计规则 JSON")).grid(row=0, column=2)

    ttk.Label(t1, text="装配目录 JSON").grid(row=1, column=0, sticky="w", pady=3)
    ttk.Entry(t1, textvariable=catalog_path_var).grid(row=1, column=1, sticky="ew", padx=6)
    ttk.Button(t1, text="选择", command=lambda: _pick_file(catalog_path_var, "选择装配目录 JSON")).grid(row=1, column=2)

    param_bar = ttk.Frame(t1)
    param_bar.grid(row=2, column=0, columnspan=3, sticky="ew", pady=6)
    ttk.Label(param_bar, text="改前箱宽 (mm)").pack(side="left")
    ttk.Entry(param_bar, textvariable=before_w_var, width=10).pack(side="left", padx=(4, 12))
    ttk.Label(param_bar, text="改后箱宽 (mm)").pack(side="left")
    ttk.Entry(param_bar, textvariable=after_w_var, width=10).pack(side="left", padx=(4, 12))

    t1_text = tk.Text(t1, wrap="word", state="disabled")
    t1_text.grid(row=3, column=0, columnspan=3, sticky="nsew", pady=(4, 0))

    def _load_sample_t1():
        fx = sample_ql5050px_widening_fixture()
        sample_state["fixture"] = fx
        rules_path_var.set("【已加载 QL-5050PX 试算样板（非实机绑定）】")
        catalog_path_var.set("【已加载 QL-5050PX 装配目录样板】")
        before_w_var.set(str(fx["before_inputs"]["box_width"]))
        after_w_var.set(str(fx["after_inputs"]["box_width"]))
        status_var.set("已加载离线试算样板 · 离线预检（未启动 SolidWorks，待工程人工确认）")

    def _run_t1():
        try:
            b_val = float(before_w_var.get().strip())
            a_val = float(after_w_var.get().strip())
            r_raw = rules_path_var.get().strip()
            c_raw = catalog_path_var.get().strip()
            if sample_state["fixture"] is not None and r_raw.startswith("【") and c_raw.startswith("【"):
                fx = sample_state["fixture"]
                ruleset = fx["ruleset"]
                catalog = fx["catalog"]
                before_inputs = {**fx["before_inputs"], "box_width": b_val}
                after_inputs = {**fx["after_inputs"], "box_width": a_val}
            else:
                if not r_raw or not c_raw:
                    raise ValueError("请选择设计规则 JSON 与装配目录 JSON，或点击“加载试算样板”")
                ruleset = _read_json_file(r_raw)
                catalog = _read_json_file(c_raw)
                before_inputs = {"box_width": b_val}
                after_inputs = {"box_width": a_val}
            res = run_rules_and_impact(ruleset, catalog, before_inputs, after_inputs)
            tab_results["rules"] = res
            _set_text(t1_text, res["report_text"])
            status_var.set(f"规则与影响分析完成：{res['impact']['summary']['affected']} 件受影响 · 离线预检（待人工确认）")
            _record_journal("resize_workbench_rules_impact", affected=res["impact"]["summary"]["affected"])
            return res
        except Exception as exc:
            messagebox.showerror("规则与影响分析失败", str(exc), parent=dlg_parent)
            return None

    ttk.Button(param_bar, text="加载试算样板", command=_load_sample_t1).pack(side="left", padx=4)
    ttk.Button(param_bar, text="计算改型影响", command=_run_t1).pack(side="left", padx=4)
    ttk.Button(param_bar, text="导出 JSON", command=lambda: _export_tab("rules", "改型规则与影响报告.json")).pack(side="right")

    # ---------------- ② 特征规划与核验 (F2) ----------------
    t2 = ttk.Frame(notebook, padding=10)
    t2.columnconfigure(1, weight=1)
    t2.rowconfigure(5, weight=1)
    notebook.add(t2, text="② 特征规划与核验 (F2)")

    mod_req_var = tk.StringVar()
    feat_before_var = tk.StringVar()
    feat_after_var = tk.StringVar()
    feat_exp_var = tk.StringVar()

    for r_idx, (lbl, var) in enumerate(
        (
            ("修改请求 JSON（可选）", mod_req_var),
            ("改前特征快照 JSON", feat_before_var),
            ("改后特征快照 JSON", feat_after_var),
            ("预期约束 JSON（可选）", feat_exp_var),
        )
    ):
        ttk.Label(t2, text=lbl).grid(row=r_idx, column=0, sticky="w", pady=3)
        ttk.Entry(t2, textvariable=var).grid(row=r_idx, column=1, sticky="ew", padx=6)
        ttk.Button(t2, text="选择", command=lambda v=var, t=lbl: _pick_file(v, f"选择{t}")).grid(row=r_idx, column=2)

    t2_bar = ttk.Frame(t2)
    t2_bar.grid(row=4, column=0, columnspan=3, sticky="ew", pady=6)
    t2_text = tk.Text(t2, wrap="word", state="disabled")
    t2_text.grid(row=5, column=0, columnspan=3, sticky="nsew")

    def _run_t2():
        try:
            req = _read_json_file(mod_req_var.get()) if mod_req_var.get().strip() else None
            b_snap = _read_json_file(feat_before_var.get()) if feat_before_var.get().strip() else None
            a_snap = _read_json_file(feat_after_var.get()) if feat_after_var.get().strip() else None
            exp = _read_json_file(feat_exp_var.get()) if feat_exp_var.get().strip() else None
            res = run_feature_plan_and_verify(req, b_snap, a_snap, expectations=exp)
            tab_results["features"] = res
            _set_text(t2_text, res["report_text"])
            status_var.set("特征规划与核验完成 · 离线预检（待人工确认）")
            _record_journal("resize_workbench_features_verified")
            return res
        except Exception as exc:
            messagebox.showerror("特征规划与核验失败", str(exc), parent=dlg_parent)
            return None

    ttk.Button(t2_bar, text="执行规划与特征核验", command=_run_t2).pack(side="left")
    ttk.Button(t2_bar, text="导出 JSON", command=lambda: _export_tab("features", "特征规划与核验报告.json")).pack(side="right")

    # ---------------- ③ 装配配合诊断 (F3) ----------------
    t3 = ttk.Frame(notebook, padding=10)
    t3.columnconfigure(1, weight=1)
    t3.rowconfigure(4, weight=1)
    notebook.add(t3, text="③ 装配配合诊断 (F3)")

    asm_state_var = tk.StringVar()
    replaced_var = tk.StringVar()
    ent_map_var = tk.StringVar()

    ttk.Label(t3, text="装配状态 JSON").grid(row=0, column=0, sticky="w", pady=3)
    ttk.Entry(t3, textvariable=asm_state_var).grid(row=0, column=1, sticky="ew", padx=6)
    ttk.Button(t3, text="选择", command=lambda: _pick_file(asm_state_var, "选择装配状态 JSON")).grid(row=0, column=2)

    ttk.Label(t3, text="已替换组件（逗号分隔）").grid(row=1, column=0, sticky="w", pady=3)
    ttk.Entry(t3, textvariable=replaced_var).grid(row=1, column=1, columnspan=2, sticky="ew", padx=6)

    ttk.Label(t3, text="实体映射 JSON（可选）").grid(row=2, column=0, sticky="w", pady=3)
    ttk.Entry(t3, textvariable=ent_map_var).grid(row=2, column=1, sticky="ew", padx=6)
    ttk.Button(t3, text="选择", command=lambda: _pick_file(ent_map_var, "选择实体映射 JSON")).grid(row=2, column=2)

    t3_bar = ttk.Frame(t3)
    t3_bar.grid(row=3, column=0, columnspan=3, sticky="ew", pady=6)
    t3_text = tk.Text(t3, wrap="word", state="disabled")
    t3_text.grid(row=4, column=0, columnspan=3, sticky="nsew")

    def _run_t3():
        try:
            if not asm_state_var.get().strip():
                raise ValueError("请选择装配状态 JSON")
            asm_state = _read_json_file(asm_state_var.get())
            replaced = [s.strip() for s in replaced_var.get().replace("，", ",").split(",") if s.strip()]
            ent_map = _read_json_file(ent_map_var.get()) if ent_map_var.get().strip() else None
            res = run_mate_diagnosis_and_proposals(
                asm_state,
                replaced_components=replaced or None,
                replaced_entities_map=ent_map,
            )
            tab_results["mates"] = res
            _set_text(t3_text, res["report_text"])
            status_var.set(
                f"配合诊断完成：异常 {len(res['diagnosis']['broken_mates'])} 条，歧义 {res['proposals']['ambiguous_count']} 条 · 离线预检（待人工确认）"
            )
            _record_journal("resize_workbench_mates_diagnosed", broken=len(res["diagnosis"]["broken_mates"]))
            return res
        except Exception as exc:
            messagebox.showerror("装配配合诊断失败", str(exc), parent=dlg_parent)
            return None

    ttk.Button(t3_bar, text="诊断配合与生成修复方案", command=_run_t3).pack(side="left")
    ttk.Button(t3_bar, text="导出 JSON", command=lambda: _export_tab("mates", "装配配合诊断报告.json")).pack(side="right")

    # ---------------- ④ 图纸与 BOM 同步 (F5) ----------------
    t4 = ttk.Frame(notebook, padding=10)
    t4.columnconfigure(1, weight=1)
    t4.rowconfigure(2, weight=1)
    notebook.add(t4, text="④ 图纸与 BOM 同步 (F5)")

    sync_path_var = tk.StringVar()
    ttk.Label(t4, text="同步清单 JSON").grid(row=0, column=0, sticky="w", pady=3)
    ttk.Entry(t4, textvariable=sync_path_var).grid(row=0, column=1, sticky="ew", padx=6)
    ttk.Button(t4, text="选择", command=lambda: _pick_file(sync_path_var, "选择图纸与 BOM 同步清单 JSON")).grid(row=0, column=2)

    t4_bar = ttk.Frame(t4)
    t4_bar.grid(row=1, column=0, columnspan=3, sticky="ew", pady=6)
    t4_text = tk.Text(t4, wrap="word", state="disabled")
    t4_text.grid(row=2, column=0, columnspan=3, sticky="nsew")

    def _run_t4():
        try:
            if not sync_path_var.get().strip():
                raise ValueError("请选择同步清单 JSON")
            payload = _read_json_file(sync_path_var.get())
            res = run_drawing_bom_sync(payload)
            tab_results["sync"] = res
            _set_text(t4_text, res["report_text"])
            status_var.set(f"图纸与 BOM 同步检查完成：{res['sync']['status']} · 离线预检（待人工确认）")
            _record_journal("resize_workbench_sync_checked", status=res["sync"]["status"])
            return res
        except Exception as exc:
            messagebox.showerror("图纸与 BOM 同步检查失败", str(exc), parent=dlg_parent)
            return None

    ttk.Button(t4_bar, text="执行图纸与 BOM 同步检查", command=_run_t4).pack(side="left")
    ttk.Button(t4_bar, text="导出 JSON", command=lambda: _export_tab("sync", "图纸与BOM同步报告.json")).pack(side="right")

    return {
        "body": body,
        "notebook": notebook,
        "load_sample": _load_sample_t1,
        "run_rules": _run_t1,
        "t1_text": t1_text,
        "results": tab_results,
        "status_var": status_var,
    }


def open_resize_workbench(parent, journal=None):
    """打开 F1–F5 改型闭环核验引导窗口（只读离线分析）。"""
    import tkinter as tk

    window = tk.Toplevel(parent)
    window.title("改型闭环核验")
    window.geometry("1040x720")
    window.minsize(920, 620)
    controls = build_resize_workbench_panel(window, host_window=window, journal=journal)
    window._workbench_controls = controls
    return window
