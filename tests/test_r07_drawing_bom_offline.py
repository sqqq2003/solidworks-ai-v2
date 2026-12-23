# -*- coding: utf-8 -*-
"""阶段 1 R07 离线与合成专项测试：尺寸标注、球标、标题栏、BOM 说明、CSV 标签及 ActiveDoc 防护。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from batch_drawing_export import (
    parse_bom_quantities,
    sanitize_bom_cell_text,
    validate_batch_drawing_items,
    write_bom_csv,
)
from drawing_review import DrawingEvidence, inspect_drawing
from ql5050px.drawing_details import (
    EXTENDED_TITLE_BLOCK_FIELDS,
    fill_title_block,
    title_block_verified,
    validate_title_block_fields,
)
from src.ql5050px.drawing_trial import trial_task
from ql5050px.drawing_verification import verify_annotation_evidence
from ql5050px.native_drawings import (
    _read_table_cells,
    collect_component_descriptions,
    evaluate_bom_balloon_sync,
    insert_auto_bom_balloons,
    insert_overall_envelope_dimensions,
    populate_bom_table_descriptions,
)
from ql5050px.native_machine import NativeMachineDriver
from sw_compat.com_access import observe_member_errors


class _FakeCurve:
    def __init__(self, is_line: bool = True):
        self._is_line = is_line

    def IsLine(self):
        return self._is_line


class _FakeEdge:
    def __init__(self, p0, p1, is_line: bool = True):
        self._params = [*p0, *p1, 0.0, 1.0]
        self._curve = _FakeCurve(is_line)

    def GetCurve(self):
        return self._curve

    def GetCurveParams2(self):
        return list(self._params)


class _FakeAnnotation:
    def __init__(self, name: str, ann_type: int, pos_m, specific):
        self._name = name
        self._type = ann_type
        self._pos = [float(pos_m[0]), float(pos_m[1]), float(pos_m[2])]
        self.Visible = 1
        self._specific = specific

    def GetName(self):
        return self._name

    def GetType(self):
        return self._type

    def GetPosition(self):
        return list(self._pos)

    def SetPosition2(self, x, y, z):
        self._pos = [float(x), float(y), float(z)]
        return True

    def GetSpecificAnnotation(self):
        return self._specific


class _FakeNote:
    def __init__(self, name: str, text: str, pos_m=(0.0, 0.0, 0.0), *, allow_set_text: bool = True):
        self._text = text
        self._allow_set_text = allow_set_text
        self._ann = _FakeAnnotation(name, 6, pos_m, self)

    def GetAnnotation(self):
        return self._ann

    def GetText(self):
        return self._text

    def SetText(self, val):
        if not self._allow_set_text:
            return False
        self._text = str(val)
        return True


class _FakeDimension:
    def __init__(self, full_name: str, value_si: float, kind: int = 0, overridden: bool = False, doc_units: bool = True):
        self.FullName = full_name
        self.SystemValue = float(value_si)
        self._kind = kind
        self._overridden = overridden
        self._doc_units = doc_units

    def GetType(self):
        return self._kind


class _FakeDisplayDimension:
    def __init__(self, name: str, dim: _FakeDimension, pos_m):
        self._dim = dim
        self._ann = _FakeAnnotation(name, 4, pos_m, self)

    def GetAnnotation(self):
        return self._ann

    def GetDimension2(self, _idx):
        return self._dim

    def GetOverride(self):
        return self._dim._overridden

    def GetUseDocUnits(self):
        return self._dim._doc_units


class _FakeView:
    def __init__(self, name: str, outline_m, edges=(), components=(), model_to_view=None, on_autoballoon=None):
        self._name = name
        self._outline = list(outline_m)
        self._edges = list(edges)
        self._comps = list(components)
        self._xform = model_to_view
        self._selected = []
        self._annotations = []
        self._on_autoballoon = on_autoballoon

    def GetName2(self):
        return self._name

    def GetOutline(self):
        return list(self._outline)

    def ModelToViewTransform(self):
        return self._xform

    def GetVisibleComponents(self):
        return list(self._comps)

    def GetVisibleEntities2(self, comp, entity_type):
        if entity_type == 1:
            if comp is None:
                return list(self._edges)
            return list(getattr(comp, "_edges", ()))
        return []

    def SelectEntity(self, ent, append):
        if not append:
            self._selected = [ent]
        else:
            self._selected.append(ent)
        return True

    def GetAnnotations(self):
        return list(self._annotations)

    def AutoBalloon5(self, _opts):
        if self._on_autoballoon is None:
            return ()
        created = self._on_autoballoon(self)
        return tuple(created)


class _FakeDrawing:
    def __init__(self, sheet_view, views_dict, width_m=0.594, height_m=0.420):
        self._sheet_view = sheet_view
        self._views = views_dict
        self._width_m = width_m
        self._height_m = height_m
        self._next_id = 1
        self._in_template = False

    def GetFirstView(self):
        return self._sheet_view

    def GetCurrentSheet(self):
        w, h = self._width_m, self._height_m
        return SimpleNamespace(GetProperties2=lambda: [0, 0, 1, 10, 1, w, h])

    def ClearSelection2(self, _all):
        for v in self._views.values():
            v._selected.clear()

    def EditRebuild3(self):
        return True

    def EditTemplate(self):
        self._in_template = True

    def EditSheet(self):
        self._in_template = False

    def InsertNote(self, text):
        idx = self._next_id
        self._next_id += 1
        note = _FakeNote(f"细节项目{idx}", str(text), (0.0, 0.0, 0.0))
        self._sheet_view._annotations.append(note.GetAnnotation())
        return note

    def _next_dim(self, axis_prefix: str, target_view: _FakeView, x: float, y: float):
        sel = target_view._selected
        if len(sel) != 2:
            return None
        idx = self._next_id
        self._next_id += 1
        p0a = sel[0]._params[:3]
        p0b = sel[1]._params[:3]
        val_m = abs(p0b[0] - p0a[0]) if axis_prefix == "H" else abs(p0b[1] - p0a[1])
        if val_m <= 0:
            val_m = abs(p0b[2] - p0a[2])
        disp = _FakeDisplayDimension(
            f"RD{idx}@图纸视图",
            _FakeDimension(f"RD{idx}@{target_view.GetName2()}", val_m, kind=0),
            (x, y, 0.0),
        )
        target_view._annotations.append(disp.GetAnnotation())
        return disp

    def AddHorizontalDimension2(self, x, y, _z):
        for v in self._views.values():
            if len(v._selected) == 2:
                return self._next_dim("H", v, x, y)
        return None

    def AddVerticalDimension2(self, x, y, _z):
        for v in self._views.values():
            if len(v._selected) == 2:
                return self._next_dim("V", v, x, y)
        return None

    @property
    def Extension(self):
        parent = self

        class _Ext:
            def SelectByID2(self, *_args):
                return True

            def CreateAutoBalloonOptions(self):
                return SimpleNamespace()

            def CreateBalloonOptions(self):
                return SimpleNamespace(Style=0, UpperTextContent=0)

            def InsertBOMBalloon2(self, _opts):
                for v in parent._views.values():
                    if v._selected:
                        idx = parent._next_id
                        parent._next_id += 1
                        item_no = str(getattr(v._selected[0], "_item_no", idx))
                        note = _FakeNote(f"Balloon{idx}", item_no, (0.2, 0.2, 0.0))
                        v._annotations.append(note.GetAnnotation())
                        return note
                return None

        return _Ext()


class R07DrawingAndBomOfflineTests(unittest.TestCase):
    def test_1_csv_rich_text_tag_sanitization_and_missing_description_audit(self):
        raw_cells = [
            ["<FONT size=3.5>项目号", "<FONT size=3.5>零件号", "<FONT size=3.5>说明", "<FONT size=3.5>数量"],
            ["1", "机架纵梁_方管50x50x3", "", "2"],
            ["2", "<FONT size=3.5>动力滚筒_L800</FONT>", "Φ50×L800不锈钢动力滚筒", "3"],
            ["3", "=SUM(1,2)", "<未指定>", "1"],
        ]
        self.assertEqual(sanitize_bom_cell_text("<FONT size=3.5>项目号"), "项目号")
        self.assertEqual(sanitize_bom_cell_text("<未指定>"), "<未指定>")

        parsed = parse_bom_quantities(raw_cells)
        self.assertGreaterEqual(parsed["sanitized_tag_count"], 5)
        self.assertEqual(parsed["headers"], ["项目号", "零件号", "说明", "数量"])
        self.assertEqual(parsed["by_part"]["动力滚筒_L800"], 3)
        self.assertEqual(parsed["descriptions_by_part"], {"动力滚筒_L800": "Φ50×L800不锈钢动力滚筒"})
        self.assertEqual(
            parsed["missing_descriptions"],
            [{"item_no": "1", "part_key": "机架纵梁_方管50x50x3"}, {"item_no": "3", "part_key": "=SUM(1,2)"}],
        )

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = write_bom_csv(raw_cells, Path(tmp) / "ASM_W800-BOM.csv")
            csv_text = csv_path.read_text(encoding="utf-8-sig")
            self.assertNotIn("<FONT", csv_text.upper())
            self.assertNotIn("</FONT", csv_text.upper())
            self.assertIn("'=SUM(1,2)", csv_text)
            self.assertIn("项目号,零件号,说明,数量", csv_text)

    def test_2_bom_description_collection_skip_suppressed_and_populate_table(self):
        def _mk_comp(stem: str, props: dict[str, str], *, suppressed: bool = False):
            ext = SimpleNamespace(
                CustomPropertyManager=lambda _cfg="": SimpleNamespace(
                    Get5=lambda name, _use: (True, props.get(name, ""), props.get(name, ""), False)
                )
            )
            doc = SimpleNamespace(Extension=ext)
            return SimpleNamespace(
                IsSuppressed=lambda: suppressed,
                GetModelDoc2=lambda: doc,
                GetPathName=lambda: f"C:\\isolated\\{stem}.SLDPRT",
                Name2=f"{stem}-1",
                ReferencedConfiguration="默认",
            )

        asm = SimpleNamespace(
            GetType=lambda: 2,
            GetComponents=lambda _top: [
                _mk_comp("机架纵梁_方管50x50x3", {"说明": "Q235B 50x50x3 L=1100"}),
                _mk_comp("动力滚筒_L800", {"PartCategory": "滚筒", "Material": "<未指定>"}),
                _mk_comp("备用滚筒_抑制", {"说明": "不应被抑制件污染"}, suppressed=True),
                _mk_comp("标准角码", {}),
            ],
        )
        model_descs = collect_component_descriptions(asm)
        self.assertEqual(model_descs["机架纵梁_方管50x50x3"], "Q235B 50x50x3 L=1100")
        self.assertEqual(model_descs["动力滚筒_L800"], "滚筒")
        self.assertNotIn("备用滚筒_抑制", model_descs)
        self.assertNotIn("标准角码", model_descs)

        backing = [
            ["<FONT size=3.5>项目号", "<FONT size=3.5>零件号", "<FONT size=3.5>说明", "<FONT size=3.5>数量"],
            ["1", "机架纵梁_方管50x50x3", "", "2"],
            ["2", "动力滚筒_L800", "", "3"],
            ["3", "标准角码", "", "2"],
        ]

        class _FakeTable:
            def DisplayedText(self, r, c):
                return None

            def Text(self, r, c):
                return backing[r][c]

            def SetText(self, r, c, val):
                backing[r][c] = str(val)

        tbl = _FakeTable()
        raw_read = _read_table_cells(tbl, 4, 4)
        self.assertEqual(raw_read[0], ["项目号", "零件号", "说明", "数量"])
        updated, report = populate_bom_table_descriptions(
            tbl,
            raw_read,
            explicit_descriptions={"动力滚筒_L800": "201不锈钢 Φ50×L800 显式指定"},
            model_descriptions=model_descs,
        )
        self.assertEqual(updated[1][2], "Q235B 50x50x3 L=1100")
        self.assertEqual(updated[2][2], "201不锈钢 Φ50×L800 显式指定")
        self.assertEqual(updated[3][2], "")
        self.assertEqual(report["missing_descriptions"], [{"item_no": "3", "part_key": "标准角码"}])

    def test_3_extended_title_block_and_standalone_evidence_verification(self):
        valid_tb = {
            "name": {"value": "输送机机架总成 W800", "source": "工程图清单", "confirmed": True},
            "number": {"value": "QL-W800-001", "source": "编码规则", "confirmed": False},
            "material": {"value": "组合材质（见BOM）", "source": "BOM汇总", "confirmed": False},
            "stage": {"value": "S", "source": "试制阶段", "confirmed": False},
            "revision": {"value": "V1.0", "source": "版本记录", "confirmed": True},
        }
        self.assertTrue(set(valid_tb) <= EXTENDED_TITLE_BLOCK_FIELDS)
        validate_title_block_fields(valid_tb)
        with self.assertRaises(ValueError):
            validate_title_block_fields({"name": {"value": '$PRP:"bad"', "source": "x", "confirmed": True}})
        with self.assertRaises(ValueError):
            validate_title_block_fields({"unknown_col": {"value": "x", "source": "s", "confirmed": True}})

        # 测试 EditTemplate 回退：模板上的“图样代号”仅在 EditTemplate 下允许 SetText
        class _TemplateOnlyNote(_FakeNote):
            def __init__(self, name, text, pos_m, drawing_ref):
                super().__init__(name, text, pos_m, allow_set_text=True)
                self._drawing_ref = drawing_ref

            def SetText(self, val):
                if not self._drawing_ref._in_template:
                    return False
                self._text = str(val)
                return True

        sheet_view = _FakeView("图纸1", [0, 0, 0.594, 0.420])
        drawing = _FakeDrawing(sheet_view, {})
        n_name = _FakeNote("NoteName", "“图样名称”", (0.550, 0.036, 0.0))
        n_num1 = _TemplateOnlyNote("NoteNum1", "“图样代号”", (0.550, 0.022, 0.0), drawing)
        n_num2 = _TemplateOnlyNote("NoteNum2", "“图样代号”", (0.053, 0.405, 0.0), drawing)
        sheet_view._annotations.extend([n_name.GetAnnotation(), n_num1.GetAnnotation(), n_num2.GetAnnotation()])

        res = fill_title_block(drawing, valid_tb, place_unmatched_title_fields=True, sheet_width_mm=594.0)
        self.assertEqual(res["pending_template_fields"], [])
        self.assertEqual(n_name.GetText(), "输送机机架总成 W800")
        self.assertEqual(n_num1.GetText(), "QL-W800-001（待确认）")
        self.assertEqual(n_num2.GetText(), "QL-W800-001（待确认）")
        mat_row = next(a for a in res["annotations"] if a["requested"]["title_field"] == "material")
        self.assertEqual(mat_row["text"], "材质 组合材质（见BOM）（待确认）")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            model = root / "asm.SLDASM"
            slddrw = root / "out.SLDDRW"
            model.write_bytes(b"asm-bytes")
            slddrw.write_bytes(b"drw-bytes")
            task = trial_task({"sheet": "A2", "denominator": 10}, "gb_a2.drwdot", "默认", "bom.sldbomtbt", model_kind=2, review_banner="工程审图稿 - 待工程签认（未批准生产）")
            self.assertEqual(task["annotations"][0]["text"], "工程审图稿 - 待工程签认（未批准生产）")
            task["title_block"] = valid_tb
            ev = DrawingEvidence(root / "evidence.json", task, model_path=model)
            ev.data["views"] = [{"id": k} for k in ("front", "top", "right")]
            ev.data["layout_readback"] = {"ok": True}
            ev.data["title_block"] = {**res, "annotations": [{**a, "reopened": True} for a in res["annotations"]]}
            ev.data["annotations"] = [
                {"kind": "note", "reopened": True},
                {"kind": "bom", "reopened": True},
                *ev.data["title_block"]["annotations"],
            ]
            ev.data["requested"]["annotation_count"] = len(ev.data["annotations"])
            ev.data["annotation_reopen_verified"] = True
            ev.artifact("slddrw", slddrw)
            ev.finish()
            inspected = inspect_drawing(ev.path)
            self.assertTrue(title_block_verified(ev.data))
            self.assertEqual(inspected["issues"], [])

    def test_drawing_component_resolves_its_source_occurrence_transform(self):
        from ql5050px.native_drawings import _occurrence_transform
        from types import SimpleNamespace

        component = SimpleNamespace(Name2='Assembly-1/Frame-2/Tube-1', Transform2=None)
        transform = object()
        self.assertIs(_occurrence_transform(component, None, {'Frame-2/Tube-1': transform}), transform)
        with self.assertRaisesRegex(ValueError, 'source-configuration transform'):
            _occurrence_transform(component, None, {'Frame-1/Tube-1': transform})

    def test_4_overall_dimensions_insertion_and_bom_balloon_sync_offline(self):
        # 构造 front (0.86m x 0.12m) 与 top (0.86m x 1.10m) 可见直线边 + 1:10 变换
        scale = 0.1
        v_xform = SimpleNamespace(ArrayData=[scale, 0, 0, 0, scale, 0, 0, 0, scale, 0.35, 0.30, 0, 1.0, 0, 0, 0])
        top_xform = SimpleNamespace(ArrayData=[scale, 0, 0, 0, scale, 0, 0, 0, scale, 0.35, 0.16, 0, 1.0, 0, 0, 0])
        front_edges = [
            _FakeEdge((-0.43, 0.0, 0.0), (-0.43, 0.12, 0.0)),
            _FakeEdge((0.43, 0.0, 0.0), (0.43, 0.12, 0.0)),
            _FakeEdge((-0.43, 0.0, 0.0), (0.43, 0.0, 0.0)),
            _FakeEdge((-0.43, 0.12, 0.0), (0.43, 0.12, 0.0)),
        ]
        top_edge_1 = _FakeEdge((-0.43, 0.0, 0.0), (0.43, 0.0, 0.0))
        top_edge_1._item_no = "1"
        top_edge_2 = _FakeEdge((-0.43, 1.10, 0.0), (0.43, 1.10, 0.0))
        top_edge_2._item_no = "2"
        comp_1 = SimpleNamespace(GetPathName=lambda: "C:\\work\\机架纵梁_方管50x50x3.SLDPRT", Name2="纵梁-1", _edges=[top_edge_1])
        comp_2 = SimpleNamespace(GetPathName=lambda: "C:\\work\\动力滚筒_L800.SLDPRT", Name2="滚筒-1", _edges=[top_edge_2])

        v_front = _FakeView("工程图视图1", [0.307, 0.294, 0.393, 0.312], edges=front_edges, model_to_view=v_xform)
        v_top = _FakeView("工程图视图2", [0.307, 0.105, 0.393, 0.215], edges=[top_edge_1, top_edge_2], components=[comp_1, comp_2], model_to_view=top_xform)
        v_right = _FakeView("工程图视图3", [0.160, 0.294, 0.270, 0.312])
        sheet_view = _FakeView("图纸1", [0, 0, 0.594, 0.420])
        views = {"front": v_front, "top": v_top, "right": v_right}
        drawing = _FakeDrawing(sheet_view, views)
        driver = SimpleNamespace(app=SimpleNamespace())
        ev_data = {"annotations": [], "requested": {"annotation_count": 0}}

        dim_res = insert_overall_envelope_dimensions(driver, drawing, None, views, ev_data)
        self.assertEqual(dim_res["inserted_count"], 3)
        self.assertEqual(dim_res["inserted_ids"], ["overall_width", "overall_height", "overall_depth"])
        self.assertEqual(dim_res["pending"], [])
        self.assertEqual(ev_data["requested"]["annotation_count"], 3)

        # 验证 fallback InsertBOMBalloon2 路径与 BOM 同步校验
        bom_cells = [
            ["项目号", "零件号", "说明", "数量"],
            ["1", "机架纵梁_方管50x50x3", "方管", "2"],
            ["2", "动力滚筒_L800", "滚筒", "3"],
        ]
        sync = insert_auto_bom_balloons(driver, drawing, v_top, "top", {"cells": bom_cells}, ev_data)
        self.assertTrue(sync["in_sync"])
        self.assertEqual(sync["matched_items"], ["1", "2"])
        self.assertEqual(ev_data["requested"]["annotation_count"], 5)

        # 缺失某号球标应明确报告 missing_items，绝不伪造通过
        bad_sync = evaluate_bom_balloon_sync(bom_cells, ["1"])
        self.assertFalse(bad_sync["in_sync"])
        self.assertEqual(bad_sync["missing_items"], [{"item_no": "2", "part_key": "动力滚筒_L800"}])

        # 验证模拟重开枚举视图注解后 5 条注解全部匹配（无坐标/数值漂移）
        v_front._next = v_top
        v_top._next = v_right
        sheet_view._next = v_front
        v_front.GetNextView = lambda: v_top
        v_top.GetNextView = lambda: v_right
        v_right.GetNextView = lambda: None
        sheet_view.GetNextView = lambda: v_front
        reopened = verify_annotation_evidence(drawing, ev_data["annotations"])
        self.assertEqual(len(reopened), 5)
        self.assertTrue(all(r["reopened"] is True for r in reopened))

        # 验证缺直线边界边时记入 pending 而不是编造尺寸
        empty_view = _FakeView("工程图视图空", [0.3, 0.3, 0.4, 0.4], edges=[])
        ev_empty = {"annotations": [], "requested": {"annotation_count": 0}}
        pending_res = insert_overall_envelope_dimensions(driver, drawing, None, {"front": empty_view}, ev_empty)
        self.assertEqual(pending_res["inserted_count"], 0)
        self.assertEqual(len(pending_res["pending"]), 3)

    def test_5_native_activate_property_first_avoids_member_not_found_and_validate_items(self):
        # 属性型 ActiveDoc（模拟早绑定 SW2025 ISldWorks.ActiveDoc）：零 member_not_found 错误
        model = SimpleNamespace(GetTitle=lambda: "ASM_W800.SLDASM")
        events = []

        class _PropApp:
            ActiveDoc = model

            def ActivateDoc3(self, *_args):
                return model

        drv = NativeMachineDriver.__new__(NativeMachineDriver)
        drv.lease = object()
        drv.app = _PropApp()
        drv.guard = lambda: drv.app
        with observe_member_errors(lambda m, e: events.append((m, e))):
            drv.activate(model)
        self.assertEqual(events, [])

        # 且兼容可调用 ActiveDoc mock
        drv.app = SimpleNamespace(ActiveDoc=lambda: model, ActivateDoc3=lambda *_a: model)
        drv.activate(model)

        # 验证 batch_drawing_export 清单校验扩展字段透传与非法值拒绝
        valid = validate_batch_drawing_items(
            [
                {
                    "id": "w800_default",
                    "model_path": "w800.SLDASM",
                    "sheet": "A2",
                    "denominator": 10,
                    "configuration": "默认",
                    "title_block": {"name": {"value": "W800总成", "source": "工程图单", "confirmed": False}},
                    "place_unmatched_title_fields": True,
                    "auto_overall_dimensions": True,
                    "auto_balloons": True,
                    "balloon_view": "top",
                    "bom_descriptions": {"动力滚筒_L800": "201不锈钢 Φ50×L800"},
                    "populate_bom_descriptions_from_models": True,
                    "review_banner": "工程审图稿 - 待工程签认",
                }
            ]
        )
        self.assertEqual(valid[0]["balloon_view"], "top")
        self.assertTrue(valid[0]["auto_overall_dimensions"])
        self.assertTrue(valid[0]["auto_balloons"])
        with self.assertRaises(ValueError):
            validate_batch_drawing_items(
                [{"id": "bad", "model_path": "x.SLDASM", "sheet": "A2", "denominator": 10, "balloon_view": "iso"}]
            )

    def test_6_autoballoon_primary_path_dispatch_put_and_suppressed_config_sync(self):
        from ql5050px.native_drawings import _set_bom_cell

        # 验证 DISPATCH_PROPERTYPUT 回退路径
        invocations = []

        class _FakeOle:
            def GetIDsOfNames(self, name):
                return 42 if name == "Text" else 0

            def Invoke(self, dispid, lcid, flags, _res, r, c, text):
                invocations.append((dispid, flags, r, c, text))

        table_ole = SimpleNamespace(_oleobj_=_FakeOle())
        _set_bom_cell(table_ole, 2, 2, "201不锈钢管")
        self.assertEqual(len(invocations), 1)
        self.assertEqual(invocations[0][2:], (2, 2, "201不锈钢管"))

        # 验证 AutoBalloon5 主路径 + 多配置抑制件 BOM-球标同步
        def _run_autoballoon(view_obj):
            b1 = _FakeNote("AutoB1", "1", (0.31, 0.12, 0.0))
            b2 = _FakeNote("AutoB2", "2", (0.35, 0.12, 0.0))
            view_obj._annotations.extend([b1.GetAnnotation(), b2.GetAnnotation()])
            return [b1, b2]

        v_top = _FakeView("工程图视图2", [0.30, 0.10, 0.40, 0.20], on_autoballoon=_run_autoballoon)
        sheet_view = _FakeView("图纸1", [0, 0, 0.594, 0.420])
        drawing = _FakeDrawing(sheet_view, {"top": v_top})
        driver = SimpleNamespace(app=SimpleNamespace())
        ev_data = {"annotations": [], "requested": {"annotation_count": 0}}
        bom_suppressed = [
            ["项目号", "零件号", "说明", "数量"],
            ["1", "机架纵梁_方管50x50x3", "50x50x3 L=1100", "2"],
            ["2", "动力滚筒_L800", "动力滚筒_L800", "2"],
        ]
        sync = insert_auto_bom_balloons(driver, drawing, v_top, "top", {"cells": bom_suppressed}, ev_data)
        self.assertTrue(sync["in_sync"])
        self.assertEqual(sync["balloon_count"], 2)
        self.assertEqual(ev_data["requested"]["annotation_count"], 2)

        # 验证接口尺寸若返回 overridden=True 必须拒绝记录，转入 pending
        overridden_disp = _FakeDisplayDimension(
            "RD99@图纸视图",
            _FakeDimension("RD99@工程图视图1", 0.86, kind=0, overridden=True),
            (0.35, 0.32, 0.0),
        )

        class _OverriddenDrawing(_FakeDrawing):
            def AddHorizontalDimension2(self, *_a):
                return overridden_disp

            def AddVerticalDimension2(self, *_a):
                return None

        e_edges = [
            _FakeEdge((-0.43, 0.0, 0.0), (-0.43, 0.12, 0.0)),
            _FakeEdge((0.43, 0.0, 0.0), (0.43, 0.12, 0.0)),
        ]
        ev_bad = {"annotations": [], "requested": {"annotation_count": 0}}
        vf = _FakeView("工程图视图1", [0.307, 0.294, 0.393, 0.312], edges=e_edges, model_to_view=SimpleNamespace(ArrayData=[0.1, 0, 0, 0, 0.1, 0, 0, 0, 0.1, 0.35, 0.30, 0, 1.0, 0, 0, 0]))
        bad_res = insert_overall_envelope_dimensions(driver, _OverriddenDrawing(sheet_view, {"front": vf}), None, {"front": vf}, ev_bad)
        self.assertEqual(bad_res["inserted_count"], 0)
        self.assertTrue(any(p["reason"] == "invalid_display_dimension_state" for p in bad_res["pending"]))

    def test_7_overall_height_frozen_bounds_right_fallback_and_custom_prop_tuples(self):
        # 1. 模拟插入 overall_width 后 front.GetOutline 被撑高到 0.08m（原几何高度仅 0.012m，低于 0.4*0.08=0.032m）
        #    因插入前已冻结 initial_bounds 且使用 geom_span，overall_height 仍必须成功标出 3/3
        scale = 0.1
        v_xform = SimpleNamespace(ArrayData=[scale, 0, 0, 0, scale, 0, 0, 0, scale, 0.35, 0.30, 0, 1.0, 0, 0, 0])
        top_xform = SimpleNamespace(ArrayData=[scale, 0, 0, 0, scale, 0, 0, 0, scale, 0.35, 0.16, 0, 1.0, 0, 0, 0])
        front_edges = [
            _FakeEdge((-0.43, 0.0, 0.0), (-0.43, 0.12, 0.0)),
            _FakeEdge((0.43, 0.0, 0.0), (0.43, 0.12, 0.0)),
            _FakeEdge((-0.43, 0.0, 0.0), (0.43, 0.0, 0.0)),
            _FakeEdge((-0.43, 0.12, 0.0), (0.43, 0.12, 0.0)),
        ]
        top_edges = [
            _FakeEdge((-0.43, 0.0, 0.0), (0.43, 0.0, 0.0)),
            _FakeEdge((-0.43, 1.10, 0.0), (0.43, 1.10, 0.0)),
        ]
        v_front = _FakeView("工程图视图1", [0.307, 0.294, 0.393, 0.312], edges=front_edges, model_to_view=v_xform)
        v_top = _FakeView("工程图视图2", [0.307, 0.105, 0.393, 0.215], edges=top_edges, model_to_view=top_xform)
        v_right = _FakeView("工程图视图3", [0.160, 0.294, 0.270, 0.312], edges=[], model_to_view=v_xform)
        sheet_view = _FakeView("图纸1", [0, 0, 0.594, 0.420])
        views = {"front": v_front, "top": v_top, "right": v_right}

        class _BloatingDrawing(_FakeDrawing):
            def AddHorizontalDimension2(self, x, y, z):
                # 模拟 SolidWorks 标出水平总宽后，视图 GetOutline 上边被注释撑高
                v_front._bounds = [0.307, 0.294, 0.393, 0.380]
                return super().AddHorizontalDimension2(x, y, z)

        driver = SimpleNamespace(app=SimpleNamespace())
        ev_bloated = {"annotations": [], "requested": {"annotation_count": 0}}
        res_bloated = insert_overall_envelope_dimensions(
            driver, _BloatingDrawing(sheet_view, views), None, views, ev_bloated
        )
        self.assertEqual(res_bloated["inserted_count"], 3)
        self.assertEqual(res_bloated["inserted_ids"], ["overall_width", "overall_height", "overall_depth"])

        # 2. 当 front 缺失水平边和顶点时，overall_height 必须自动回退到 right 视图标出
        front_vert_only = [
            _FakeEdge((-0.43, 0.0, 0.0), (-0.43, 0.12, 0.0)),
            _FakeEdge((0.43, 0.0, 0.0), (0.43, 0.12, 0.0)),
        ]
        right_horiz = [
            _FakeEdge((0.0, 0.0, 0.0), (1.10, 0.0, 0.0)),
            _FakeEdge((0.0, 0.12, 0.0), (1.10, 0.12, 0.0)),
        ]
        v_f2 = _FakeView("工程图视图1", [0.307, 0.294, 0.393, 0.312], edges=front_vert_only, model_to_view=v_xform)
        v_r2 = _FakeView("工程图视图3", [0.160, 0.294, 0.270, 0.312], edges=right_horiz, model_to_view=v_xform)
        v_t2 = _FakeView("工程图视图2", [0.307, 0.105, 0.393, 0.215], edges=top_edges, model_to_view=top_xform)
        views2 = {"front": v_f2, "top": v_t2, "right": v_r2}
        ev_fb = {"annotations": [], "requested": {"annotation_count": 0}}
        res_fb = insert_overall_envelope_dimensions(driver, _FakeDrawing(sheet_view, views2), None, views2, ev_fb)
        self.assertEqual(res_fb["inserted_count"], 3)
        self.assertEqual(res_fb["inserted_ids"], ["overall_width", "overall_height", "overall_depth"])
        height_ann = next(a for a in ev_fb["annotations"] if a["requested"]["id"] == "overall_height")
        self.assertEqual(height_ann["requested"]["view"], "right")

        # 3. 验证 collect_component_descriptions 兼容 Get6 及多种 2/4/5 元组返回和富文本清洗
        def _mk_comp(stem, mgr):
            doc = SimpleNamespace(Extension=SimpleNamespace(CustomPropertyManager=lambda _c="": mgr))
            return SimpleNamespace(
                IsSuppressed=lambda: False,
                GetModelDoc2=lambda: doc,
                GetPathName=lambda: f"C:\\isolated\\{stem}.SLDPRT",
                Name2=f"{stem}-1",
                ReferencedConfiguration="默认",
            )

        mgr_get6 = SimpleNamespace(
            Get6=lambda name, _use: (2, "$PRP:SW-Material", "<FONT size=3.5>SUS304</FONT>", True, False)
            if name == "Material"
            else (0, "", "", False, False)
        )
        mgr_get4 = SimpleNamespace(
            Get4=lambda name, _use: ("raw-val", "Q235B 矩形管") if name == "说明" else (False, "")
        )
        asm = SimpleNamespace(
            GetType=lambda: 2,
            GetComponents=lambda _top: [_mk_comp("滚筒A", mgr_get6), _mk_comp("横梁B", mgr_get4)],
        )
        descs = collect_component_descriptions(asm)
        self.assertEqual(descs["滚筒A"], "SUS304")
        self.assertEqual(descs["横梁B"], "Q235B 矩形管")

        # 4. 验证 _read_custom_prop 过滤 "材质 <未指定>" 及 "SW-Material@..." 表达式并保留 PartCategory 真实值
        mgr_unassigned = SimpleNamespace(
            Get6=lambda name, _use: (2, '"SW-Material@机架纵梁.SLDPRT"', "材质 <未指定>", True, False)
            if name in ("Material", "材料")
            else ((2, "方管", "方管", True, False) if name == "PartCategory" else (1, "", "", True, False))
        )
        asm_unassigned = SimpleNamespace(
            GetType=lambda: 2,
            GetComponents=lambda _top: [_mk_comp("机架纵梁", mgr_unassigned)],
        )
        self.assertEqual(collect_component_descriptions(asm_unassigned), {"机架纵梁": "方管"})

        # 5. 验证 populate_bom_table_descriptions 对 204 属性绑定列切换为 UserDefined(0)、保留表头及已有说明
        class _SwitchableBomTable:
            def __init__(self):
                self.col_types = {0: 202, 1: 201, 2: 204, 3: 203}
                self.col_titles = {0: "项目号", 1: "零件号", 2: "说明", 3: "数量"}
                self.cells = {
                    (0, 0): "项目号", (0, 1): "零件号", (0, 2): "说明", (0, 3): "数量",
                    (1, 0): "1", (1, 1): "已有件", (1, 2): "原说明", (1, 3): "1",
                    (2, 0): "2", (2, 1): "机架纵梁", (2, 2): "", (2, 3): "2",
                }

            def GetColumnType3(self, idx, _hid):
                return (self.col_types[idx], '$PRP:"Description"' if self.col_types[idx] == 204 else "", 0)

            def GetColumnTitle2(self, idx, _hid):
                return self.col_titles[idx]

            def SetColumnType3(self, idx, ctype, _hid, _prop):
                self.col_types[idx] = ctype
                # 模拟切换列类型时清空绑定列历史内容
                for r in (1, 2):
                    self.cells[(r, idx)] = ""
                return 0

            def SetColumnTitle2(self, idx, title, _hid):
                self.col_titles[idx] = title
                self.cells[(0, idx)] = title
                return True

            def SetText(self, r, c, txt):
                self.cells[(r, c)] = str(txt)

            def DisplayedText(self, r, c):
                return self.cells.get((r, c), "")

            def Text(self, r, c):
                return self.cells.get((r, c), "")

        sw_tbl = _SwitchableBomTable()
        raw_bom = [
            ["项目号", "零件号", "说明", "数量"],
            ["1", "已有件", "原说明", "1"],
            ["2", "机架纵梁", "", "2"],
        ]
        updated_bom, desc_rep = populate_bom_table_descriptions(
            sw_tbl, raw_bom, model_descriptions={"机架纵梁": "方管"}
        )
        self.assertEqual(sw_tbl.col_types[2], 0)
        self.assertEqual(sw_tbl.col_titles[2], "说明")
        self.assertEqual(sw_tbl.cells[(1, 2)], "原说明")
        self.assertEqual(sw_tbl.cells[(2, 2)], "方管")
        self.assertEqual(updated_bom[2][2], "方管")
        self.assertEqual(desc_rep["missing_descriptions"], [])

    def test_8_cross_view_balloon_supplement_and_reopen_verify(self):
        # 模拟俯视图 AutoBalloon5 遗漏底层底座板 "4"（仅标 1, 2），主视图 front 可见组件 "4"
        def _top_autoballoon(view_obj):
            b1 = _FakeNote("TopB1", "1", (0.31, 0.12, 0.0))
            b2 = _FakeNote("TopB2", "2", (0.35, 0.12, 0.0))
            view_obj._annotations.extend([b1.GetAnnotation(), b2.GetAnnotation()])
            return [b1, b2]

        ent_plate4 = SimpleNamespace(_item_no="4")
        comp_plate4 = SimpleNamespace(
            GetPathName=lambda: r"C:\isolated\4.SLDPRT",
            Name2="4-1",
            _edges=[ent_plate4],
        )
        v_top = _FakeView("工程图视图2", [0.30, 0.10, 0.40, 0.20], on_autoballoon=_top_autoballoon)
        v_front = _FakeView("工程图视图1", [0.30, 0.25, 0.40, 0.35], components=[comp_plate4])
        v_right = _FakeView("工程图视图3", [0.18, 0.25, 0.28, 0.35])
        sheet_view = _FakeView("图纸1", [0, 0, 0.594, 0.420])
        sheet_view.GetNextView = lambda: v_front
        v_front.GetNextView = lambda: v_top
        v_top.GetNextView = lambda: v_right
        v_right.GetNextView = lambda: None
        views = {"front": v_front, "top": v_top, "right": v_right}
        drawing = _FakeDrawing(sheet_view, views)
        driver = SimpleNamespace(app=SimpleNamespace())
        bom_cells = [
            ["项目号", "零件号", "说明", "数量"],
            ["1", "装配体1", "侧架", "2"],
            ["2", "720琨管", "滚筒", "10"],
            ["4", "4", "底座板", "4"],
        ]
        ev_data = {"annotations": [], "requested": {"annotation_count": 0}}
        sync = insert_auto_bom_balloons(
            driver,
            drawing,
            v_top,
            "top",
            {"cells": bom_cells},
            ev_data,
            fallback_views=[("front", v_front), ("right", v_right)],
        )
        self.assertTrue(sync["in_sync"])
        self.assertEqual(sync["matched_items"], ["1", "2", "4"])
        self.assertEqual(sync["missing_items"], [])
        self.assertEqual(sync["supplemented_views"], ["front"])
        self.assertEqual(sync["supplemented_count"], 1)
        self.assertEqual(ev_data["requested"]["annotation_count"], 3)
        verified = verify_annotation_evidence(drawing, ev_data["annotations"])
        self.assertEqual(len(verified), 3)
        supp_row = next(r for r in verified if r["text"] == "4")
        self.assertEqual(supp_row["requested"]["view"], "front")
        self.assertTrue(supp_row["requested"]["supplemented"])

    def test_9_overall_height_picks_circle_foot_and_silhouette_roller_extremes(self):
        # 直边仅覆盖 y ∈ [0.0, 0.558223]，地脚底圆环在 y=-0.051277，顶部滚筒切线轮廓边在 y=0.6095 -> 全高 660.777 mm
        scale = 0.1
        v_xform = SimpleNamespace(ArrayData=[scale, 0, 0, 0, scale, 0, 0, 0, scale, 0.35, 0.30, 0, 1.0, 0, 0, 0])
        top_xform = SimpleNamespace(ArrayData=[scale, 0, 0, 0, scale, 0, 0, 0, scale, 0.35, 0.16, 0, 1.0, 0, 0, 0])

        class _CircleCurve:
            def IsLine(self):
                return False

            def IsCircle(self):
                return True

            def CircleParams(self):
                return [0.0, -0.051277, 0.0, 0.0, -1.0, 0.0, 0.05]

        class _FakeCircleEdge:
            def __init__(self):
                self._params = [0.0, -0.051277, 0.0, 0.05, -0.051277, 0.0, 0.0, 1.0]
                self._curve = _CircleCurve()

            def GetCurve(self):
                return self._curve

            def GetCurveParams2(self):
                return list(self._params)

        class _SilhouetteView(_FakeView):
            def __init__(self, name, outline_m, edges=(), silhouettes=(), model_to_view=None):
                super().__init__(name, outline_m, edges=edges, model_to_view=model_to_view)
                self._silhouettes = list(silhouettes)
                self.ScaleDecimal = scale

            def GetVisibleEntities2(self, comp, entity_type):
                if entity_type == 3 and comp is None:
                    return list(self._silhouettes)
                return super().GetVisibleEntities2(comp, entity_type)

        front_edges = [
            _FakeEdge((-0.50, 0.0, 0.0), (-0.50, 0.558223, 0.0)),
            _FakeEdge((0.50, 0.0, 0.0), (0.50, 0.558223, 0.0)),
            _FakeEdge((-0.50, 0.0, 0.0), (0.50, 0.0, 0.0)),
            _FakeEdge((-0.50, 0.558223, 0.0), (0.50, 0.558223, 0.0)),
            _FakeCircleEdge(),
        ]
        roller_silhouette = [
            _FakeEdge((-0.45, 0.6095, 0.0), (0.45, 0.6095, 0.0)),
        ]
        top_edges = [
            _FakeEdge((-0.50, 0.0, 0.0), (0.50, 0.0, 0.0)),
            _FakeEdge((-0.50, 0.819215, 0.0), (0.50, 0.819215, 0.0)),
        ]
        v_front = _SilhouetteView("工程图视图1", [0.30, 0.29487, 0.40, 0.36095], edges=front_edges, silhouettes=roller_silhouette, model_to_view=v_xform)
        v_top = _FakeView("工程图视图2", [0.30, 0.12, 0.40, 0.2019], edges=top_edges, model_to_view=top_xform)
        v_right = _FakeView("工程图视图3", [0.16, 0.29487, 0.24, 0.36095], edges=[], model_to_view=v_xform)
        sheet_view = _FakeView("图纸1", [0, 0, 0.594, 0.420])
        views = {"front": v_front, "top": v_top, "right": v_right}
        ev = {"annotations": [], "requested": {"annotation_count": 0}}
        res = insert_overall_envelope_dimensions(
            SimpleNamespace(app=SimpleNamespace()),
            _FakeDrawing(sheet_view, views),
            None,
            views,
            ev,
        )
        self.assertEqual(res["inserted_count"], 3)
        self.assertAlmostEqual(res["values_mm"]["overall_height"], 660.777, places=2)


if __name__ == "__main__":
    unittest.main()
