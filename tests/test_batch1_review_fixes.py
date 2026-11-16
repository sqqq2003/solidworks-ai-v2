# -*- coding: utf-8 -*-
"""Batch 1 targeted regression tests (2026-11-17):
- T-PRT-06.B1 / T-PRT-06.B2 (REVIEW-01)
- T-CAD-02.B1 / T-CAD-02.B2 (REVIEW-03)
- T-PRT-05.B1 / T-PRT-06.B3 (REVIEW-02)
- T-AI-05.B1 / T-UI-03.B1 (recognition-fault-probe)
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ezdxf
from ai_assistant.tools import call_readonly_tool
import dwg_converter
from desktop_jobs import build_desktop_job
from desktop_ui import explain_task_result
from dxf_overview import format_overview, inspect_dxf
from part_verification import verify_saved_part
from project_workbench import confirm_job, execute_job
from square_tube_part import (
    export_part_delivery_bundle,
    part_delivery_directory,
    verify_part_delivery_bundle,
)
import sw_session
from sw_owned_launch import bind_spawned
import sw_tool_cli


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class BundleBindingAndBoundaryTests(unittest.TestCase):
    """T-PRT-06.B1 & T-PRT-06.B2."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.dxf = self.root / "source.dxf"
        self.dxf.write_bytes(b"source dxf v1")
        self.exe = self.root / "SLDWORKS.exe"
        self.exe.write_bytes(b"fake sw")

    def _make_valid_bundle(self, model_path: Path, bundle_dir: Path, *, cfg: str = "默认", kind: str = "tube") -> dict:
        return export_part_delivery_bundle(
            model_path,
            bundle_dir,
            part_kind=kind,
            source_path=self.dxf,
            expected_source_sha256=_sha256(self.dxf),
            expected_model_sha256=_sha256(model_path),
            configuration=cfg,
            verified_configuration=cfg,
            quantity=1,
            dimensions_summary_mm=[50.0, 50.0, 600.0],
            companion_files={"source_dxf_copy": self.dxf},
            material_value="Q235",
            material_confirmed=False,
        )

    def test_t_prt_06_b1_rejects_stale_model_from_same_source_in_workbench(self):
        current_model = self.root / "current_A.SLDPRT"
        stale_model = self.root / "old_B.SLDPRT"
        stale_model.write_bytes(b"OLD MODEL BYTES FROM PREVIOUS RUN")

        job = confirm_job(
            {
                "kind": "tube",
                "action": "generate",
                "source": str(self.dxf),
                "output": str(current_model),
                "sw_exe": str(self.exe),
                "variant": 0,
                "part_delivery": True,
            }
        )

        def stale_bundle_runner(*args, **kwargs):
            current_model.write_bytes(b"NEW MODEL A BYTES")
            # 攻击/故障场景：资料包里放的是同一张源图生成的旧模型 B
            bundle = self._make_valid_bundle(stale_model, part_delivery_directory(current_model))
            done = {
                "event": "done",
                "kind": "tube",
                "path": str(current_model),
                "configuration": "默认",
                "part_delivery": bundle,
                "reopen": {
                    "status": "reopen_dimensions_verified",
                    "active_configuration": "默认",
                    "dimensions_mm": [50.0, 50.0, 600.0],
                },
                "status": "reopen_dimensions_verified",
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(done, ensure_ascii=False), stderr="")

        res = execute_job(job, runner=stale_bundle_runner)
        self.assertEqual(res["status"], "failed")
        self.assertFalse(res.get("part_delivery_verified", False))
        self.assertIn("不一致", res.get("error", ""))

    def test_t_prt_06_b2_rejects_traversal_links_empty_illegal_role_kind_and_quantity(self):
        outside_secret = self.root / "outside_target.SLDPRT"
        outside_bytes = b"DO NOT MODIFY OUTSIDE FILE"
        outside_secret.write_bytes(outside_bytes)

        good_model = self.root / "good.SLDPRT"
        good_model.write_bytes(b"GOOD MODEL V1")
        good_bundle = self.root / "good_bundle"
        self._make_valid_bundle(good_model, good_bundle)

        # 合法包正常通过
        verified = verify_part_delivery_bundle(
            good_bundle,
            expected_source_sha256=_sha256(self.dxf),
            expected_model_sha256=_sha256(good_model),
            expected_part_kind="tube",
            expected_configuration="默认",
            expected_quantity=1,
            expected_dimensions_mm=[50.0, 50.0, 600.0],
        )
        self.assertEqual(verified["status"], "verified")

        manifest_file = good_bundle / "manifest.json"
        original_manifest = json.loads(manifest_file.read_text(encoding="utf-8"))

        def assert_tampered_rejected(mutator):
            tampered = json.loads(json.dumps(original_manifest))
            mutator(tampered)
            manifest_file.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
            try:
                with self.assertRaises(ValueError):
                    verify_part_delivery_bundle(
                        good_bundle,
                        expected_source_sha256=_sha256(self.dxf),
                        expected_model_sha256=_sha256(good_model),
                        expected_part_kind="tube",
                        expected_configuration="默认",
                        expected_quantity=1,
                        expected_dimensions_mm=[50.0, 50.0, 600.0],
                    )
            finally:
                manifest_file.write_text(json.dumps(original_manifest, ensure_ascii=False), encoding="utf-8")

        # 1) ../ 路径越界
        assert_tampered_rejected(
            lambda m: m["model"].update(filename="../outside_target.SLDPRT", sha256=_sha256(outside_secret))
        )
        # 2) 绝对路径
        assert_tampered_rejected(
            lambda m: m["model"].update(filename=str(outside_secret), sha256=_sha256(outside_secret))
        )
        # 3) 错误类别（任务为 tube，清单篡改为 sheet）
        assert_tampered_rejected(lambda m: m.update(part_kind="sheet"))
        # 4) 非法角色
        assert_tampered_rejected(
            lambda m: m["companion_files"].update(
                executable_payload=m["companion_files"]["source_dxf_copy"]
            )
        )
        # 5) 零、负数、浮点数、布尔值数量
        for bad_qty in (0, -2, 1.5, True, "1"):
            with self.assertRaises(ValueError):
                export_part_delivery_bundle(
                    good_model,
                    self.root / f"bad_qty_{type(bad_qty).__name__}_{bad_qty}",
                    part_kind="tube",
                    source_path=self.dxf,
                    configuration="默认",
                    verified_configuration="默认",
                    quantity=bad_qty,  # type: ignore[arg-type]
                    dimensions_summary_mm=[50.0, 50.0, 600.0],
                    companion_files={"source_dxf_copy": self.dxf},
                )
            assert_tampered_rejected(lambda m, q=bad_qty: m.update(quantity=q))

        # 6) 硬链接别名（NTFS os.link）拒绝且不修改外部原件
        hl_bundle = self.root / "hardlink_bundle"
        self._make_valid_bundle(good_model, hl_bundle)
        bundled_model = hl_bundle / "good.SLDPRT"
        bundled_model.unlink()
        os.link(outside_secret, bundled_model)
        m_hl = json.loads((hl_bundle / "manifest.json").read_text(encoding="utf-8"))
        m_hl["model"]["sha256"] = _sha256(outside_secret)
        (hl_bundle / "manifest.json").write_text(json.dumps(m_hl, ensure_ascii=False), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "硬链接"):
            verify_part_delivery_bundle(hl_bundle)

        # 7) 空文件拒绝
        empty_file = hl_bundle / "零件资料说明.txt"
        empty_file.write_bytes(b"")
        with self.assertRaises(ValueError):
            verify_part_delivery_bundle(hl_bundle)

        # 外部文件字节完全未改动，且合法包依然通过
        self.assertEqual(outside_secret.read_bytes(), outside_bytes)
        self.assertEqual(
            verify_part_delivery_bundle(
                good_bundle,
                expected_model_sha256=_sha256(good_model),
                expected_part_kind="tube",
            )["status"],
            "verified",
        )


class DwgFailClosedAndSheetPreservationTests(unittest.TestCase):
    """T-CAD-02.B1 & T-CAD-02.B2."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "fixture_multi.dwg"
        self.source_bytes = b"ORIGINAL DWG BYTES DO NOT TOUCH"
        self.source.write_bytes(self.source_bytes)
        self.target = self.root / "out.dxf"
        sw_session.reset_for_tests()
        self.addCleanup(sw_session.reset_for_tests)

    def _run_with_mock_sw(self, app, *, sheet_name: str | None = None):
        class FakeLife:
            pid = 99991
            executable = "SLDWORKS.exe"

            def probe(self, pid):
                return sw_session.ProcessProbeInfo(pid, True, self.executable)

        def job():
            bind_spawned(
                FakeLife(),
                lambda pid: app,
                lambda a: 99991,
                lambda a: [d.title for d in a.documents],
                timeout=1,
            )
            return dwg_converter.convert_dwg_with_solidworks(
                self.source,
                self.target,
                sheet_name=sheet_name,
            )

        return sw_session.run_on_task_sta(job, timeout=5, task_name="dwg-batch1-test")

    def _build_sheet_capable_app(
        self,
        *,
        sheets=("图纸1", "Model"),
        entity_counts=None,
        scale_behavior="ok",
        activate_behavior="ok",
        setup_behavior="ok",
        return_stale_doc=False,
    ):
        target = self.target

        class FakeSheet:
            def __init__(self, doc, name):
                self.doc = doc
                self.name = name
                self.props = [12, 0, 2.0, 1.0, 1, 0.42, 0.297]

            def GetName(self):
                return self.name

            def GetProperties2(self):
                return list(self.props)

        class FakeDrawing:
            GetType = 3

            def __init__(self, title="Imported.dwg"):
                self.title = title
                self._sheets = {s: FakeSheet(self, s) for s in sheets}
                self._order = list(sheets)
                self._active = self._order[0]
                self.sheet_entity_counts = entity_counts
                self.deleted_selections = []
                self.Extension = SimpleNamespace(
                    SelectByID2=MagicMock(side_effect=AssertionError("禁止按页名选中删除任何图纸页")),
                    DeleteSelection2=MagicMock(side_effect=AssertionError("禁止删除任何原始图纸页")),
                )

            def GetTitle(self):
                return self.title

            def GetSheetNames(self):
                return tuple(self._order)

            def ActivateSheet(self, name):
                if activate_behavior == "raise":
                    raise RuntimeError("ActivateSheet COM fault")
                if activate_behavior == "false":
                    return False
                self._active = name
                return True

            def GetCurrentSheet(self):
                return self._sheets[self._active]

            def SetupSheet5(self, name, paper, template_in, sc1, sc2, first_angle, tpl, w, h, view, rm):
                if setup_behavior == "raise":
                    raise RuntimeError("SetupSheet5 COM fault")
                if setup_behavior == "false":
                    return False
                sh = self._sheets[name]
                if setup_behavior == "bad_readback":
                    sh.props = [paper, template_in, 1.0, 5.0, int(first_angle), w, h]
                else:
                    sh.props = [paper, template_in, sc1, sc2, int(first_angle), w, h]
                return True

            def SaveAs3(self, path, version, options):
                self.title = Path(path).name
                Path(path).write_bytes(b"0\nSECTION\n2\nENTITIES\n0\nENDSEC\n0\nEOF\n")
                return 0

        class FakeImportData:
            def SetSheetScale(self, sheet, n, d):
                if scale_behavior == "raise":
                    raise RuntimeError("SetSheetScale COM fault")
                if scale_behavior == "false":
                    return False
                return True

        class FakeSwApp:
            UserControl = False

            def __init__(self):
                self.documents = []
                self.closed = []
                self.prefs = {253: 1}
                self.stale = FakeDrawing("OldActiveDrawing.SLDDRW")

            @property
            def GetDocumentCount(self):
                return len(self.documents)

            def GetFirstDocument(self):
                return self.documents[0] if self.documents else None

            @property
            def ActiveDoc(self):
                if return_stale_doc:
                    return self.stale
                return self.documents[-1] if self.documents else None

            def GetImportFileData(self, path):
                return FakeImportData()

            def LoadFile3(self, path, opt, data):
                if return_stale_doc:
                    return self.stale
                doc = FakeDrawing("ImportedDwg.SLDDRW")
                self.documents.append(doc)
                return doc

            def GetUserPreferenceIntegerValue(self, idx):
                return self.prefs.get(idx, 0)

            def SetUserPreferenceIntegerValue(self, idx, val):
                self.prefs[idx] = val
                return True

            def CloseDoc(self, title):
                self.closed.append(title)
                self.documents[:] = [d for d in self.documents if d.title != title]

        return FakeSwApp()

    def test_t_cad_02_b1_each_stage_failure_stops_conversion_and_reports_stage(self):
        cases = [
            ({"scale_behavior": "raise"}, "SetSheetScale"),
            ({"scale_behavior": "false"}, "SetSheetScale"),
            ({"activate_behavior": "raise"}, "ActivateSheet"),
            ({"activate_behavior": "false"}, "ActivateSheet"),
            ({"setup_behavior": "raise"}, "SetupSheet5"),
            ({"setup_behavior": "false"}, "SetupSheet5"),
            ({"setup_behavior": "bad_readback"}, "读回核验"),
        ]
        for kwargs, expected_stage in cases:
            with self.subTest(kwargs=kwargs):
                sw_session.reset_for_tests()
                app = self._build_sheet_capable_app(**kwargs)
                with self.assertRaises(dwg_converter.DwgConversionError) as ctx:
                    self._run_with_mock_sw(app)
                self.assertIn(expected_stage, str(ctx.exception))
                self.assertFalse(self.target.exists())
                self.assertEqual(app.prefs[253], 1)  # 偏好已恢复

        # 旧活动图纸未新增文档时绝不能误判为本次转换成功
        sw_session.reset_for_tests()
        stale_app = self._build_sheet_capable_app(return_stale_doc=True)
        stale_app.documents.append(stale_app.stale)
        # 预置旧文档为已拥有以便进入转换内部核对新旧活动文档区分
        def run_stale():
            class FakeLife:
                pid = 99992
                executable = "SLDWORKS.exe"
                def probe(self, pid):
                    return sw_session.ProcessProbeInfo(pid, True, self.executable)
            bind_spawned(FakeLife(), lambda pid: stale_app, lambda a: 99992, lambda a: [], timeout=1)
            with patch.object(dwg_converter, "_open_document_titles", return_value={"OldActiveDrawing.SLDDRW"}):
                dwg_converter.convert_dwg_with_solidworks(self.source, self.target)

        with self.assertRaisesRegex(dwg_converter.DwgConversionError, "旧活动图纸"):
            sw_session.run_on_task_sta(run_stale, timeout=5, task_name="dwg-stale-test")
        self.assertFalse(self.target.exists())

    def test_t_cad_02_b2_preserves_nonempty_sheet1_and_verifies_readback_and_hash(self):
        # 场景 A：Sheet1 含真实内容（25 图元），Layout2 为空白，无 Model 页 -> 选中 Sheet1 且不删除任何页
        app_a = self._build_sheet_capable_app(
            sheets=("Sheet1", "Layout2"),
            entity_counts={"Sheet1": 25, "Layout2": 0},
        )
        receipt_a = self._run_with_mock_sw(app_a)
        self.assertEqual(receipt_a["selected_sheet"], "Sheet1")
        self.assertEqual(receipt_a["readback_sheet"], "Sheet1")
        self.assertEqual(receipt_a["readback_scale"], [1.0, 1.0])
        self.assertEqual(receipt_a["deleted_sheets"], [])
        self.assertTrue(receipt_a["source_sha256_unchanged"])
        self.assertEqual(self.source.read_bytes(), self.source_bytes)
        self.target.unlink()

        # 场景 B：图纸1 与 Layout2 均有真实内容且无 Model 页 -> 拒绝盲目择一或删除，要求显式指定
        sw_session.reset_for_tests()
        app_b = self._build_sheet_capable_app(
            sheets=("图纸1", "Layout2"),
            entity_counts={"图纸1": 18, "Layout2": 32},
        )
        with self.assertRaisesRegex(dwg_converter.DwgConversionError, "多个非空图纸页"):
            self._run_with_mock_sw(app_b)
        self.assertFalse(self.target.exists())

        # 显式指定 图纸1 后成功导出，且不删除 Layout2
        sw_session.reset_for_tests()
        app_c = self._build_sheet_capable_app(
            sheets=("图纸1", "Layout2"),
            entity_counts={"图纸1": 18, "Layout2": 32},
        )
        receipt_c = self._run_with_mock_sw(app_c, sheet_name="图纸1")
        self.assertEqual(receipt_c["selected_sheet"], "图纸1")
        self.assertEqual(receipt_c["readback_sheet"], "图纸1")
        self.assertEqual(receipt_c["deleted_sheets"], [])
        self.assertEqual(self.source.read_bytes(), self.source_bytes)


class ConfigurationPropagationTests(unittest.TestCase):
    """T-PRT-05.B1 & T-PRT-06.B3."""

    def test_verify_saved_part_and_cli_propagate_chinese_english_custom_and_reject_wrong_config(self):
        for actual_cfg in ("默认", "Default", "Custom_Heavy_Wall"):
            with tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                part = root / "part.SLDPRT"
                part.write_bytes(b"mock native part bytes")
                dxf = root / "in.dxf"
                dxf.write_bytes(b"mock dxf bytes")

                lease = MagicMock()
                lease.owned_docs = {}
                lease.note_owned_document.side_effect = lambda title, **kw: lease.owned_docs.update({title: object()})
                cfg_obj = SimpleNamespace(Name=actual_cfg)
                cfg_mgr = SimpleNamespace(ActiveConfiguration=cfg_obj)
                model = SimpleNamespace(
                    GetTitle=lambda: part.name,
                    GetPathName=lambda: str(part),
                    GetConfigurationNames=lambda: (actual_cfg,),
                    ConfigurationManager=cfg_mgr,
                    EditRebuild3=True,
                )
                app = SimpleNamespace(OpenDoc6=lambda *a: model, GetProcessID=lambda: 1)
                com = SimpleNamespace(CoInitialize=lambda: None, CoUninitialize=lambda: None)
                win = SimpleNamespace(client=SimpleNamespace())

                with (
                    patch.dict(sys.modules, {"pythoncom": com, "win32com": win, "win32com.client": win.client}),
                    patch("sw_session.require_model_write", return_value=lease),
                    patch("sw_session.close_owned_document", side_effect=lambda l, a, t: l.owned_docs.pop(t, None)),
                    patch("solidworks_generator._connect_task_solidworks", return_value=(app, False)),
                    patch("solidworks_generator.ensure_solidworks_typelib"),
                    patch("solidworks_generator._as_interface", side_effect=lambda m, obj, t: obj),
                    patch("part_verification.solid_inventory", return_value=([0, 0, 0, 50, 50, 400], [[0, 0, 0, 50, 50, 400]])),
                    patch("solidworks_generator._features", return_value=[]),
                ):
                    reopen = verify_saved_part(
                        part,
                        expected_dims_mm=(50, 50, 400),
                        expected_configuration=actual_cfg,
                    )
                    self.assertEqual(reopen["active_configuration"], actual_cfg)

                    # 请求错误配置必须拒绝
                    with self.assertRaisesRegex(RuntimeError, "missing requested configuration|differs"):
                        verify_saved_part(
                            part,
                            expected_dims_mm=(50, 50, 400),
                            expected_configuration="Wrong_Config_Name",
                        )

                # 验证 _resolve_verified_part_config 与资料包三者一致
                args = SimpleNamespace(configuration=None, expected_configuration=None)
                m_cfg, r_cfg = sw_tool_cli._resolve_verified_part_config(actual_cfg, reopen, args)
                self.assertEqual(m_cfg, actual_cfg)
                self.assertEqual(r_cfg, actual_cfg)

                bundle = export_part_delivery_bundle(
                    part,
                    part_delivery_directory(part),
                    part_kind="roller",
                    source_path=dxf,
                    expected_source_sha256=_sha256(dxf),
                    expected_model_sha256=_sha256(part),
                    configuration=m_cfg,
                    verified_configuration=r_cfg,
                    quantity=1,
                    dimensions_summary_mm=reopen["dimensions_mm"],
                    companion_files={"source_dxf_copy": dxf},
                )
                self.assertEqual(bundle["configuration"], actual_cfg)
                self.assertEqual(bundle["verified_configuration"], actual_cfg)

                # 模型配置与重开配置不一致时必须拒绝
                with self.assertRaises(ValueError):
                    sw_tool_cli._resolve_verified_part_config("OtherCfg", reopen, args)


class DetectorThreeStateFaultInjectionTests(unittest.TestCase):
    """T-AI-05.B1 & T-UI-03.B1."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_fault_injection_reports_error_without_masking_as_zero_and_keeps_other_detectors(self):
        plate_dxf = self.root / "plate.dxf"
        doc = ezdxf.new()
        doc.units = 4
        doc.modelspace().add_lwpolyline([(0, 0), (120, 0), (120, 60), (0, 60)], close=True)
        doc.saveas(plate_dxf)

        # 1) 注入方管识别异常（复现并修复 recognition-fault-probe.json）
        with patch("square_tube_part.discover_square_tubes", side_effect=ValueError("injected square tube fault")):
            ai_res = call_readonly_tool("analyze_selected_dxf", {}, selected_drawing=str(plate_dxf))
            overview_res = inspect_dxf(plate_dxf)

        self.assertTrue(ai_res["failure_reported"])
        self.assertIsNone(ai_res["square_tube_candidate_count"])  # 绝不能返回 0
        self.assertEqual(ai_res["detectors"]["tube"]["status"], "error")
        self.assertIn("injected square tube fault", ai_res["detectors"]["tube"]["reason"])
        # 其他识别器正常继续
        self.assertEqual(ai_res["detectors"]["sheet"]["status"], "found")
        self.assertEqual(ai_res["detectors"]["roller"]["status"], "none")
        self.assertEqual(ai_res["detectors"]["turned"]["status"], "found")

        overview_txt = format_overview(overview_res)
        self.assertIn("方管：识别异常（error", overview_txt)
        self.assertIn("未判定为无此零件", overview_txt)

        # 2) 注入车件识别异常
        with patch("turned_part.discover_turned_parts", side_effect=RuntimeError("injected turned fault")):
            ai_res2 = call_readonly_tool("analyze_selected_dxf", {}, selected_drawing=str(plate_dxf))

        self.assertTrue(ai_res2["failure_reported"])
        self.assertIsNone(ai_res2["turned_candidate_count"])
        self.assertEqual(ai_res2["detectors"]["turned"]["status"], "error")
        self.assertEqual(ai_res2["detectors"]["tube"]["status"], "none")
        self.assertEqual(ai_res2["square_tube_candidate_count"], 0)

        # UI explain_task_result 同样展示 error 而不是静默当成 0
        ui_msg = explain_task_result(
            {
                "status": "analyzed",
                "name": "plate.dxf",
                "events": [
                    {
                        "event": "analysis",
                        "profile_count": 1,
                        "bend_line_count": 0,
                        "detectors": ai_res2["detectors"],
                        "warnings": ["turned 识别异常：RuntimeError: injected turned fault"],
                    }
                ],
            }
        )
        self.assertIn("车削件：识别异常（error", ui_msg)
        self.assertIn("未判定为无此零件", ui_msg)

    def test_true_zero_candidates_return_none_without_error_flag(self):
        ref_dxf = self.root / "open_reference_only.dxf"
        doc = ezdxf.new()
        doc.units = 4
        doc.modelspace().add_line((0, 0), (80, 0))
        doc.modelspace().add_text("参考中心线说明", dxfattribs={"height": 4.0}).set_placement((0, 10))
        doc.saveas(ref_dxf)

        ai_res = call_readonly_tool("analyze_selected_dxf", {}, selected_drawing=str(ref_dxf))
        self.assertFalse(ai_res["failure_reported"])
        self.assertEqual(ai_res["recognition_errors"], {})
        for fam in ("sheet", "roller", "turned", "tube"):
            self.assertEqual(ai_res["detectors"][fam]["status"], "none", fam)
            self.assertEqual(ai_res["detectors"][fam]["count"], 0, fam)
        self.assertEqual(ai_res["turned_candidate_count"], 0)
        self.assertEqual(ai_res["square_tube_candidate_count"], 0)


if __name__ == "__main__":
    unittest.main()
