# -*- coding: utf-8 -*-
"""Batch 2, Batch 3, and UX improvement contract tests (offline deterministic verification)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class SquareTubeParametricAndCounterexampleTests(unittest.TestCase):
    """T-PRT-04.B1 / T-PRT-05.B2 / T-PRT-05.B3 / T-VAR-05.B1."""

    def test_equation_targets_reject_driven_unknown_and_missing_dimensions(self):
        from types import SimpleNamespace
        from square_tube_parametric import _require_driving_dimension
        _require_driving_dimension(SimpleNamespace(DrivenState=2, FullName="D1@section"))
        for state in (0, 1):
            with self.subTest(state=state), self.assertRaisesRegex(ValueError, "驱动尺寸"):
                _require_driving_dimension(SimpleNamespace(DrivenState=state, FullName="D2@section"))
        with self.assertRaisesRegex(ValueError, "不存在"):
            _require_driving_dimension(None)

    def test_native_save_rejects_truthy_failure_tuple_and_missing_error_receipt(self):
        from square_tube_parametric import _verify_save_result
        self.assertEqual(_verify_save_result((True, 0, 0)), 0)
        self.assertEqual(_verify_save_result((True, 0, 4)), 4)
        for receipt in ((False, 1, 0), (True, 2, 0), True, (True, 0), (True, False, 0)):
            with self.subTest(receipt=receipt), self.assertRaises(RuntimeError):
                _verify_save_result(receipt)

    def test_parametric_resize_preserves_end_margins_or_fixed_pitch_and_guards_bounds(self):
        from square_tube_parametric import (
            ParametricSquareTubeSpec,
            SquareTubeHolePatternSpec,
            compute_resized_parametric_tube_spec,
            expand_parametric_tube_spec,
        )

        base = ParametricSquareTubeSpec(
            outer_width_mm=50.0,
            outer_height_mm=50.0,
            wall_thickness_mm=3.0,
            length_mm=600.0,
            miter_start_deg=45.0,
            miter_end_deg=45.0,
            hole_pattern=SquareTubeHolePatternSpec(
                seed_x_mm=100.0,
                diameter_mm=12.0,
                count=3,
                pitch_mm=200.0,
                offset_mm=0.0,
                face="top",
                through_both_walls=True,
                policy="preserve_end_margins",
            ),
        )
        expanded = expand_parametric_tube_spec(base)
        self.assertEqual([h.x_mm for h in expanded.holes], [100.0, 300.0, 500.0])

        resized = compute_resized_parametric_tube_spec(
            base,
            outer_width_mm=60.0,
            outer_height_mm=50.0,
            wall_thickness_mm=4.0,
            length_mm=780.0,
            hole_count=4,
            miter_start_deg=30.0,
            miter_end_deg=30.0,
        )
        resized_exp = expand_parametric_tube_spec(resized)
        # 原首尾端距各 100mm -> 新长 780mm 时首孔 100mm、末孔 680mm，4孔间距 = 580/3 = 193.333333mm
        self.assertAlmostEqual(resized_exp.holes[0].x_mm, 100.0, places=4)
        self.assertAlmostEqual(resized_exp.holes[-1].x_mm, 680.0, places=4)
        self.assertEqual(len(resized_exp.holes), 4)

        # 缩得过短导致孔侵入斜切区时明确拒绝
        with self.assertRaises(ValueError):
            compute_resized_parametric_tube_spec(base, length_mm=180.0)

    def test_feature_readback_catches_same_envelope_same_volume_counterexamples(self):
        from square_tube_part import SquareTubeHole, SquareTubeSpec, expected_tube_volume_mm3
        from square_tube_parametric import compare_square_tube_readback

        planned = SquareTubeSpec(
            outer_width_mm=50.0,
            outer_height_mm=50.0,
            wall_thickness_mm=3.0,
            length_mm=600.0,
            miter_start_deg=45.0,
            miter_end_deg=45.0,
            holes=(
                SquareTubeHole(shape="circle", x_mm=200.0, offset_mm=0.0, diameter_mm=12.0, face="top", through_both_walls=True),
            ),
        )
        exact_vol = expected_tube_volume_mm3(planned)
        valid_obs = {
            "outer_width_mm": 50.0,
            "outer_height_mm": 50.0,
            "wall_thickness_mm": 3.0,
            "length_mm": 600.0,
            "volume_mm3": exact_vol,
            "miter_start_deg": 45.0,
            "miter_end_deg": 45.0,
            "holes": [
                {
                    "shape": "circle",
                    "face": "top",
                    "x_mm": 200.0,
                    "offset_mm": 0.0,
                    "diameter_mm": 12.0,
                    "pierced_walls": 2,
                    "wall_sides": ["-Y", "+Y"],
                    "through_both_walls": True,
                }
            ],
        }
        ok_res = compare_square_tube_readback(planned, valid_obs)
        self.assertTrue(ok_res["matched"])
        self.assertFalse(ok_res["production_approved"])

        # 反例1：同外包尺寸 50x50x600、同实体体积，但斜切方向相反 (-45° vs +45°)
        bad_miter = dict(valid_obs, miter_end_deg=-45.0)
        r1 = compare_square_tube_readback(planned, bad_miter)
        self.assertFalse(r1["matched"])
        self.assertTrue(any("miter_end_deg" in m for m in r1["mismatches"]))

        # 反例2：同外包尺寸、同体积（两个单壁 Ø12 孔 vs 一个双壁 Ø12 通孔）
        bad_single_wall = dict(
            valid_obs,
            holes=[
                {
                    "shape": "circle",
                    "face": "top",
                    "x_mm": 200.0,
                    "offset_mm": 0.0,
                    "diameter_mm": 12.0,
                    "pierced_walls": 1,
                    "wall_sides": ["+Y"],
                    "through_both_walls": False,
                },
                {
                    "shape": "circle",
                    "face": "top",
                    "x_mm": 400.0,
                    "offset_mm": 0.0,
                    "diameter_mm": 12.0,
                    "pierced_walls": 1,
                    "wall_sides": ["+Y"],
                    "through_both_walls": False,
                },
            ],
        )
        r2 = compare_square_tube_readback(planned, bad_single_wall)
        self.assertFalse(r2["matched"])

        # 反例3：同外包尺寸 50x50x600、同体积，孔打在侧面 side 而非顶面 top
        bad_face = dict(
            valid_obs,
            holes=[dict(valid_obs["holes"][0], face="side", wall_sides=["-X", "+X"])],
        )
        r3 = compare_square_tube_readback(planned, bad_face)
        self.assertFalse(r3["matched"])

        # 反例4：同外包尺寸、同体积，孔轴向中心偏移 30mm
        bad_pos = dict(
            valid_obs,
            holes=[dict(valid_obs["holes"][0], x_mm=230.0)],
        )
        r4 = compare_square_tube_readback(planned, bad_pos)
        self.assertFalse(r4["matched"])


class SheetMultiPartAndResizeDiffTests(unittest.TestCase):
    """T-CAD-05.B1 / T-SHT-01.B1 / T-SHT-02.B1 / T-SHT-04.B1 / T-SHT-05.B1 / T-VAR-01..03.B1."""

    def test_multi_part_dxf_isolates_thickness_excludes_text_frame_and_preserves_normal_bends(self):
        import ezdxf
        from sheet_batch_review import inspect_sheet_batch

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "multi_sheet.dxf"
            doc = ezdxf.new()
            doc.units = 4
            doc.layers.add("BEND", color=1)
            doc.layers.add("CENTER", color=4)
            msp = doc.modelspace()

            # 分区1：T=2mm 折弯件（含普通折弯线 + 中心线）
            msp.add_text("δ=2.0mm", dxfattribs={"height": 12}).set_placement((20, 140))
            msp.add_text("数量: 3件", dxfattribs={"height": 6}).set_placement((20, -18))
            msp.add_lwpolyline([(0, 0), (160, 0), (160, 100), (0, 100)], close=True)
            msp.add_line((40, 0), (40, 100), dxfattribs={"layer": "BEND", "color": 1})
            msp.add_line((-10, 50), (170, 50), dxfattribs={"layer": "CENTER", "linetype": "CENTER"})

            # 邻近说明框（内部写有打码焊接文字，不能成为实体件，也不能把左侧件普通折弯改成打码线）
            msp.add_lwpolyline([(200, 10), (320, 10), (320, 80), (200, 80)], close=True)
            msp.add_text("技术说明：打码线不折弯，焊接处满焊", dxfattribs={"height": 5}).set_placement((210, 40))

            # 分区2（下方远端）：T=4mm 平板件 + 块内件号文字
            blk = doc.blocks.new(name="PART_TAG_BLK")
            blk.add_text("数量2件", dxfattribs={"height": 5}).set_placement((0, 0))
            msp.add_text("δ=4.0mm", dxfattribs={"height": 12}).set_placement((20, -140))
            msp.add_lwpolyline([(0, -280), (180, -280), (180, -170), (0, -170)], close=True)
            msp.add_blockref("PART_TAG_BLK", (20, -298))

            doc.saveas(p)
            rep = inspect_sheet_batch(p)
            cands = rep["candidates"]
            real_parts = [c for c in cands if not c["text_frame"]]
            frames = [c for c in cands if c["text_frame"]]

            self.assertEqual(len(real_parts), 2)
            self.assertEqual(len(frames), 1)
            by_thk = {c["thickness_mm"]: c for c in real_parts}
            self.assertIn(2.0, by_thk)
            self.assertIn(4.0, by_thk)
            # 普通折弯未被邻近说明框抹掉
            self.assertEqual(by_thk[2.0]["candidate_bend_count"], 1)
            self.assertEqual(by_thk[2.0]["quantity"], 3)
            self.assertTrue(by_thk[2.0]["contour_points"])

    def test_resize_preview_diff_covers_1x_proportional_preserve_and_unsupported_rect_hole(self):
        import ezdxf
        from sheet_resize_preview import preview_sheet_resize

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "plate_holes.dxf"
            doc = ezdxf.new()
            doc.units = 4
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
            msp.add_circle((40, 50), 6.0)   # Ø12
            msp.add_circle((160, 50), 6.0)  # Ø12, pitch=120, edge_margin=34
            doc.saveas(p)

            # 1. 原尺寸不变 (uniform_scale='')
            same = preview_sheet_resize({"source": str(p), "profile": "1", "thickness": "3", "uniform_scale": ""}, False)
            self.assertEqual(same["target_size_mm"], [200.0, 100.0])
            self.assertEqual(same["thickness_mm"], 3.0)
            self.assertEqual(same["hole_stats_after"]["min_pitch_mm"], 120.0)
            self.assertEqual(same["hole_stats_after"]["min_edge_margin_mm"], 34.0)

            # 2. 同比例 1.5x（不勾保持孔径 -> 孔径变 Ø18，孔距变 180，板厚仍为 3mm）
            prop = preview_sheet_resize({"source": str(p), "profile": "1", "thickness": "3", "uniform_scale": "1.5"}, False)
            self.assertEqual(prop["target_size_mm"], [300.0, 150.0])
            self.assertEqual(prop["thickness_mm"], 3.0)
            self.assertEqual(prop["hole_stats_after"]["circles"], {18.0: 2})
            self.assertEqual(prop["hole_stats_after"]["min_pitch_mm"], 180.0)

            # 3. 1.5x 保持孔径（孔径保持 Ø12，孔距变 180，端距 = 60 - 6 = 54mm，板厚仍为 3mm）
            kept = preview_sheet_resize({"source": str(p), "profile": "1", "thickness": "3", "uniform_scale": "1.5"}, True)
            self.assertEqual(kept["target_size_mm"], [300.0, 150.0])
            self.assertEqual(kept["thickness_mm"], 3.0)
            self.assertEqual(kept["hole_stats_after"]["circles"], {12.0: 2})
            self.assertEqual(kept["hole_stats_after"]["min_pitch_mm"], 180.0)
            self.assertEqual(kept["hole_stats_after"]["min_edge_margin_mm"], 54.0)
            self.assertEqual(len(kept["diff_rows"]), 6)

            # 4. 含不支持保持规格的矩形方孔时明确拒绝
            p_rect = Path(tmp) / "plate_rect_hole.dxf"
            doc2 = ezdxf.new()
            doc2.units = 4
            m2 = doc2.modelspace()
            m2.add_lwpolyline([(0, 0), (200, 0), (200, 100), (0, 100)], close=True)
            m2.add_lwpolyline([(40, 30), (80, 30), (80, 70), (40, 70)], close=True)
            doc2.saveas(p_rect)
            with self.assertRaises(ValueError):
                preview_sheet_resize({"source": str(p_rect), "profile": "1", "thickness": "3", "uniform_scale": "1.2"}, True)


class BatchMixedAccountingSessionAndLogsTests(unittest.TestCase):
    """T-SHT-03.B1 / T-SES-04.B1 / T-SES-02.B1 / T-SES-03.B1 / T-DRW-07.B1 / T-LOG-04.B1 / T-LOG-05.B1."""

    def test_mixed_batch_accounting_conservation_disconnect_halt_and_selective_retry(self):
        from batch_export import (
            SheetPartJob,
            SheetPartResult,
            select_retryable_sheet_labels,
            summarize_sheet_batch_accounting,
        )
        from sw_session import SessionOwnershipError

        jobs = [
            SheetPartJob(profile_index=0, bend_indices=(), area_mm2=1000, label="件01_#1", thickness_mm=2.0),
            SheetPartJob(profile_index=1, bend_indices=(0,), area_mm2=1000, label="件02_#2", line_role_pending=("ambiguous_note",)),
            SheetPartJob(profile_index=2, bend_indices=(), area_mm2=1000, label="件03_#3", thickness_mm=2.0),
            SheetPartJob(profile_index=3, bend_indices=(), area_mm2=1000, label="件04_#4", thickness_mm=2.0),
            SheetPartJob(profile_index=4, bend_indices=(), area_mm2=1000, label="件05_#5", thickness_mm=2.0),
        ]
        results = [
            SheetPartResult(job=jobs[0], ok=True, outcome_category="ok"),
            SheetPartResult(job=jobs[1], ok=False, error="特殊线段待确认", outcome_category="pending_confirmation", retryable=False),
            SheetPartResult(job=jobs[2], ok=False, error="单件建模失败", outcome_category="failed", retryable=True),
            SheetPartResult(
                job=jobs[3],
                ok=False,
                error="RPC_S_SERVER_UNAVAILABLE",
                outcome_category="failed",
                session_disconnected=True,
                retryable=False,
            ),
            # jobs[4] 因 jobs[3] COM 断连未运行 -> not_run
        ]
        acc = summarize_sheet_batch_accounting(jobs, results)
        self.assertEqual(acc["planned_count"], 5)
        self.assertEqual(acc["ok_count"], 1)
        self.assertEqual(acc["pending_confirmation_count"], 1)
        self.assertEqual(acc["failed_count"], 2)
        self.assertEqual(acc["not_run_count"], 1)
        self.assertTrue(acc["invariant_verified"])
        self.assertTrue(acc["session_disconnected"])

        # 断连后禁止在原故障会话重试
        with self.assertRaises(SessionOwnershipError):
            select_retryable_sheet_labels(acc, fresh_session_confirmed=False)

        # 重建全新受控会话后，只允许重试单件失败项、断连中断项与未运行项（已完成项与待确认项绝不混入）
        retry_labels = select_retryable_sheet_labels(acc, fresh_session_confirmed=True)
        self.assertEqual(retry_labels, ["件03_#3", "件04_#4", "件05_#5"])

    def test_pending_worker_marker_blocks_concurrent_launch_and_recovers_only_after_exit(self):
        import sys as _sys
        from project_workbench import (
            bounded_run,
            inspect_native_pending_marker,
            resolve_native_pending_marker,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker_dir = root / "runtime" / "project-workers"
            marker_dir.mkdir(parents=True)
            marker = marker_dir / "native.pending.json"
            marker.write_text(json.dumps({"pid": 999999, "command": ["python", "--sw-exe", "SLDWORKS.exe"]}), encoding="utf-8")

            # 存在遗留标记时，新的原生任务拒绝重发
            with self.assertRaisesRegex(RuntimeError, "unresolved native worker"):
                bounded_run([_sys.executable, "-c", "print(1)", "--sw-exe", "SLDWORKS.exe"], cwd=root, timeout=5)

            # 旧进程仍存活时，拒绝清除标记
            with self.assertRaisesRegex(RuntimeError, "仍在运行"):
                resolve_native_pending_marker("尝试恢复", root=root, process_alive_fn=lambda _pid: True)
            self.assertTrue(marker.exists())

            # 旧进程退出后，填写人工复核记录可恢复，且 auto_executed 为 False
            res = resolve_native_pending_marker("已确认后台进程退出", root=root, process_alive_fn=lambda _pid: False)
            self.assertEqual(res["status"], "recovered")
            self.assertFalse(res["auto_executed"])
            self.assertFalse(inspect_native_pending_marker(root)["present"])

    def test_batch_drawing_retry_requires_user_confirmation_and_rejects_missing_reference(self):
        from batch_drawing_export import (
            build_retry_items_for_oversized,
            classify_batch_drawing_failure,
        )

        fit_meta = classify_batch_drawing_failure(RuntimeError("layout_does_not_fit: front+right exceed A3"), sheet="A3", denominator=2)
        self.assertEqual(fit_meta["failure_category"], "layout_does_not_fit")
        self.assertTrue(fit_meta["retryable_with_user_confirmation"])
        self.assertTrue(fit_meta["fit_alternatives"])

        ref_meta = classify_batch_drawing_failure(FileNotFoundError("missing_reference: child.SLDPRT"), sheet="A3", denominator=2)
        self.assertEqual(ref_meta["failure_category"], "missing_reference")
        self.assertFalse(ref_meta["retryable_with_user_confirmation"])

        manifest = {
            "items": [
                {"id": "01_ok", "model_path": "C:/models/a.SLDPRT", "sheet": "A2", "scale": [1, 5], "status": "passed"},
                {
                    "id": "02_oversize",
                    "model_path": "C:/models/big.SLDPRT",
                    "sheet": "A3",
                    "scale": [1, 2],
                    "status": "failed",
                    "failure_category": "layout_does_not_fit",
                    "fit_alternatives": fit_meta["fit_alternatives"],
                },
                {
                    "id": "03_missing_ref",
                    "model_path": "C:/models/asm.SLDASM",
                    "sheet": "A2",
                    "scale": [1, 5],
                    "status": "failed",
                    "failure_category": "missing_reference",
                },
            ]
        }
        # 未经用户确认拒绝重试
        with self.assertRaisesRegex(ValueError, "未经用户确认"):
            build_retry_items_for_oversized(manifest, {"02_oversize": {"sheet": "A2", "denominator": 5, "user_confirmed": False}})
        # 缺引用条目禁止按改比例方式重试
        with self.assertRaisesRegex(ValueError, "非图幅放不下"):
            build_retry_items_for_oversized(manifest, {"03_missing_ref": {"sheet": "A2", "denominator": 10, "user_confirmed": True}})
        # 用户确认后仅生成超幅条目的新配置
        retry_list = build_retry_items_for_oversized(manifest, {"02_oversize": {"sheet": "A2", "denominator": 5, "user_confirmed": True}})
        self.assertEqual(len(retry_list), 1)
        self.assertEqual(retry_list[0]["id"], "02_oversize")
        self.assertEqual(retry_list[0]["sheet"], "A2")
        self.assertEqual(retry_list[0]["denominator"], 5)

    def test_fault_bundle_redacts_secrets_excludes_cad_and_cleanup_verifies_archive(self):
        from app_logging import (
            WorkJournal,
            archive_and_clean_self_generated_samples,
        )

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            log_dir = base / "logs"
            journal = WorkJournal(log_dir, component="test-workbench")
            try:
                # 放入伪造客户图纸文件到日志目录，验证导出包默认排除 CAD
                (log_dir / "customer_secret.dxf").write_text("0\nSECTION\n", encoding="utf-8")
                journal.record(
                    "job_failed",
                    level="ERROR",
                    job_id="job-abc-123",
                    stage="dwg_sheet_scale",
                    api_key="sk-secretkey1234567890abcdef",
                    error="Authorization: Bearer super_secret_token_987654 failed at dwg_sheet_scale",
                )
                bundle_zip = base / "fault-bundle.zip"
                journal.export(bundle_zip, root=ROOT)
            finally:
                journal.close()

            with zipfile.ZipFile(bundle_zip, "r") as zf:
                names = zf.namelist()
                self.assertIn("fault-summary.json", names)
                self.assertFalse(any(n.endswith(".dxf") for n in names))
                summary = json.loads(zf.read("fault-summary.json").decode("utf-8"))
                self.assertIn("job-abc-123", summary["task_ids"])
                self.assertTrue(summary["cad_files_excluded"])
                self.assertTrue(summary["secrets_redacted"])
                self.assertGreaterEqual(summary["failure_stage_count"], 1)
                for name in names:
                    raw_text = zf.read(name).decode("utf-8", errors="replace")
                    self.assertNotIn("sk-secretkey1234567890abcdef", raw_text)
                    self.assertNotIn("super_secret_token_987654", raw_text)

            # T-LOG-05.B1：自产过期样件先归档校验 SHA256 再删除，且拒绝受控目录外文件
            allowed = base / "self_generated"
            allowed.mkdir()
            s1 = allowed / "expired_sample_1.txt"
            s1.write_text("self-generated test output 1", encoding="utf-8")
            s1_sha = hashlib.sha256(s1.read_bytes()).hexdigest()
            outside = base / "customer_original.dxf"
            outside.write_text("DO NOT TOUCH", encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "受控目录之外"):
                archive_and_clean_self_generated_samples([outside], base / "bad.zip", allowed_root=allowed)
            self.assertTrue(outside.is_file())

            clean_receipt = archive_and_clean_self_generated_samples([s1], base / "archived_samples.zip", allowed_root=allowed)
            self.assertEqual(clean_receipt["status"], "archived_and_cleaned")
            self.assertEqual(clean_receipt["verified_count"], 1)
            self.assertFalse(s1.exists())
            self.assertTrue(outside.is_file())
            with zipfile.ZipFile(base / "archived_samples.zip", "r") as azf:
                manifest = json.loads(azf.read("archive-manifest.json").decode("utf-8"))
                self.assertEqual(manifest["files"][0]["sha256"], s1_sha)


@unittest.skipUnless(os.name == "nt" or os.environ.get("DISPLAY"), "desktop display unavailable")
class DesktopUXEnhancementTests(unittest.TestCase):
    """UX 1 / UX 3：逐件预检清单联动与统一结果入口启禁用验证。"""

    def test_unified_result_entry_buttons_enable_existing_and_disable_ungenerated(self):
        import tkinter as tk
        from desktop_ui import Workbench, discover_result_entries

        root = tk.Tk()
        view = Workbench(root)
        self.addCleanup(view.close)

        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp)
            model = out_dir / "part.SLDPRT"
            model.write_bytes(b"solid-bytes")
            dxf = out_dir / "part-下料展开.dxf"
            dxf.write_text("0\nEOF\n", encoding="utf-8")

            entries = discover_result_entries(
                {
                    "status": "reopen_sheet_parameters_verified",
                    "artifact": {"path": str(model)},
                    "output_dir": str(out_dir),
                }
            )
            self.assertEqual(entries["model"], str(model.resolve()))
            self.assertEqual(entries["flat_dxf"], str(dxf.resolve()))
            self.assertIsNone(entries["pdf_or_bom"])

            card = view.add_message("执行结果 · 已完成", "测试结果", result_entries=entries)
            root.update()
            entry_bar = next(w for w in card.winfo_children() if isinstance(w, tk.Frame))
            btn_states = {b.cget("text"): str(b.cget("state")) for b in entry_bar.winfo_children() if isinstance(b, tk.Button)}
            self.assertEqual(btn_states["打开模型"], "normal")
            self.assertEqual(btn_states["下料 DXF"], "normal")
            self.assertEqual(btn_states["尺寸说明"], "disabled")
            self.assertEqual(btn_states["PDF / BOM"], "disabled")
            self.assertEqual(btn_states["检查记录"], "disabled")


if __name__ == "__main__":
    unittest.main()
