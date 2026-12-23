"""Feature 5 tests: A01 / QL-5050PX pending parameters, read-only assembly scan, and mapping receipt."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


class _FakeEqMgr:
    def __init__(self, rows):
        self._rows = list(rows)

    def GetCount(self):
        return len(self._rows)

    def Equation(self, idx):
        return self._rows[idx]


class _FakeDim:
    def __init__(self, full_name: str, sys_val: float, dim_type: int = 0):
        self.FullName = full_name
        self.SystemValue = sys_val
        self._dim_type = dim_type

    def GetType(self):
        return self._dim_type


class _FakeDisplayDim:
    def __init__(self, dim):
        self._dim = dim

    def GetDimension2(self, _cfg_scope):
        return self._dim


class _FakeFeature:
    def __init__(self, displays):
        self._displays = list(displays)
        self._idx = 0

    def GetFirstDisplayDimension(self):
        self._idx = 0
        return self._displays[0] if self._displays else None

    def GetNextDisplayDimension(self):
        self._idx += 1
        return self._displays[self._idx] if self._idx < len(self._displays) else None


class _FakeComponent:
    def __init__(self, name, path, cfg, model=None):
        self.Name2 = name
        self._path = path
        self.ReferencedConfiguration = cfg
        self._model = model

    def GetPathName(self):
        return str(self._path)

    def IsSuppressed(self):
        return False

    def GetModelDoc2(self):
        return self._model


class _FakeModel:
    def __init__(self, asm_path: Path, active_cfg="默认", cfgs=("默认", "L1800"), features=(), equations=(), components=()):
        self._path = asm_path
        self._active_cfg = active_cfg
        self._cfgs = tuple(cfgs)
        self._features = list(features)
        self._equations = list(equations)
        self._components = list(components)
        self.saved = False

    def GetTitle(self):
        return self._path.name

    def GetPathName(self):
        return str(self._path)

    def GetConfigurationNames(self):
        return self._cfgs

    def GetActiveConfiguration(self):
        cfg = self._active_cfg
        return type("_Cfg", (), {"Name": cfg})()

    @property
    def ConfigurationManager(self):
        cfg = self._active_cfg
        return type("_CfgMgr", (), {"ActiveConfiguration": type("_Cfg", (), {"Name": cfg})()})()

    def GetEquationMgr(self):
        return _FakeEqMgr(self._equations)

    def FirstFeature(self):
        return None

    def GetComponents(self, _top_only):
        return list(self._components)

    def Save2(self, *_a, **_k):
        self.saved = True
        raise AssertionError("Read-only scanner must NEVER call Save2")

    def Save3(self, *_a, **_k):
        self.saved = True
        raise AssertionError("Read-only scanner must NEVER call Save3")


class _FakeApp:
    def __init__(self, model):
        self.model = model
        self.open_calls = []

    def OpenDoc6(self, filename, doc_type, options, configuration, errors, warnings):
        self.open_calls.append((filename, doc_type, options))
        assert doc_type == 2 and options == 3, f"Must open read-only Silent|ReadOnly (3), got options={options}"
        return (self.model, 0)

    def CloseDoc(self, _title):
        return None


class _FakeLease:
    def __init__(self):
        self.owned_docs = set()

    def note_owned_document(self, title, handle_id=None):
        self.owned_docs.add(title)


class Feature5AssemblyMappingBinderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _tk(self):
        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        root.withdraw()
        self.addCleanup(root.destroy)
        return root

    def test_pending_parameters_for_a01_and_ql5050px(self):
        from assembly_mapping_binder import load_pending_machine_parameters

        a01_rows = load_pending_machine_parameters("A01")
        names = {r["parameter"] for r in a01_rows}
        self.assertIn("passline_height", names)
        self.assertIn("roller_pitch", names)
        self.assertTrue(all(r["status"] == "pending_mapping" for r in a01_rows))

        ql_rows = load_pending_machine_parameters("QL-5050PX")
        ql_names = {r["parameter"] for r in ql_rows}
        self.assertIn("frame_length", ql_names)
        self.assertIn("drive_belt_length", ql_names)
        self.assertNotIn("motor_power", ql_names)
        self.assertNotIn("drive_speed", ql_names)

    def test_readonly_scan_never_saves_and_verifies_receipt_signatures(self):
        from unittest.mock import patch
        import assembly_mapping_binder as binder
        import solidworks_generator as sw

        asm = self.root / "MasterAsm.SLDASM"
        asm.write_bytes(b"FAKE-SLDASM-BYTES-DO-NOT-MODIFY")
        comp_path = self.root / "FramePart.SLDPRT"
        comp_path.write_bytes(b"FAKE-SLDPRT")

        comp_dim = _FakeDisplayDim(_FakeDim("D1@FrameSketch@FramePart.SLDPRT", 0.785, 0))
        comp_feat = _FakeFeature([comp_dim])
        comp_model = _FakeModel(comp_path, active_cfg="默认", features=[comp_feat], equations=['"DeckHeight" = Height - FootHeight'])
        comp = _FakeComponent("FramePart-1", comp_path, "默认", model=comp_model)

        asm_dim = _FakeDisplayDim(_FakeDim("D2@ConveyorMate@MasterAsm.SLDASM", 0.125, 0))
        asm_feat = _FakeFeature([asm_dim])
        asm_model = _FakeModel(
            asm,
            active_cfg="L1800",
            cfgs=("默认", "L1800"),
            features=[asm_feat],
            equations=['"RollerPitch" = 125'],
            components=[comp],
        )

        def fake_features(model, _module):
            return list(getattr(model, "_features", ()))

        app = _FakeApp(asm_model)
        lease = _FakeLease()
        with (
            patch.object(sw, "_features", side_effect=fake_features),
            patch.object(sw, "_as_interface", side_effect=lambda _m, obj, _iface: obj),
            patch("sw_session.close_owned_document", side_effect=lambda l, a, t: l.owned_docs.discard(t)),
        ):
            snap = binder.inspect_assembly_master_readonly(asm, active_session=(app, None, lease))

        self.assertTrue(snap["source_unchanged"])
        self.assertTrue(snap["read_only_mode"])
        self.assertFalse(asm_model.saved)
        self.assertEqual(snap["active_configuration"], "L1800")
        self.assertTrue(any(d["dimension"] == "D1" and d["value"] == 785.0 for d in snap["dimensions"]))
        self.assertTrue(any(e["lhs"] == "RollerPitch" for e in snap["equations"]))

        # Phantom dimension must be rejected for 'confirmed'
        with self.assertRaisesRegex(ValueError, "未在实机装配尺寸或方程中读回"):
            binder.build_customer_mapping_receipt(
                machine="A01",
                assembly_snapshot=snap,
                bindings=[
                    {
                        "parameter": "passline_height",
                        "document": "FramePart.SLDPRT",
                        "configuration": "默认",
                        "feature": "FakeFeat",
                        "dimension": "D999",
                        "unit": "mm",
                        "status": "confirmed",
                    }
                ],
                reviewer="张工",
            )

        receipt = binder.build_customer_mapping_receipt(
            machine="A01",
            assembly_snapshot=snap,
            bindings=[
                {
                    "parameter": "passline_height",
                    "document": "FramePart.SLDPRT",
                    "configuration": "默认",
                    "feature": "FrameSketch",
                    "dimension": "D1",
                    "unit": "mm",
                    "allowed_range": [500.0, 1200.0],
                    "status": "confirmed",
                },
                {
                    "parameter": "roller_pitch",
                    "document": "MasterAsm.SLDASM",
                    "configuration": "L1800",
                    "feature": "Equation",
                    "dimension": "RollerPitch",
                    "unit": "mm",
                    "allowed_range": [80.0, 200.0],
                    "status": "confirmed",
                },
                {
                    "parameter": "roller_count",
                    "document": "MasterAsm.SLDASM",
                    "configuration": "L1800",
                    "feature": "PendingMapping",
                    "dimension": "roller_count",
                    "unit": "count",
                    "status": "pending_mapping",
                },
            ],
            reviewer="张工",
        )
        out = binder.save_customer_mapping_receipt(self.root / "customer-mapping-receipt.json", receipt)
        self.assertFalse(receipt["production_approved"])
        self.assertEqual(receipt["confirmed_count"], 2)
        self.assertEqual(receipt["pending_count"], 1)
        verified = binder.verify_customer_mapping_receipt(out, expected_assembly_path=asm)
        self.assertEqual(verified["reviewer"], "张工")

        # Tampering with JSON content caught
        payload = json.loads(out.read_text(encoding="utf-8"))
        payload["reviewer"] = "伪造"
        out.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "篡改"):
            binder.verify_customer_mapping_receipt(out)

    def test_binder_ui_binds_and_exports_receipt(self):
        from assembly_mapping_binder import verify_customer_mapping_receipt
        from ui.assembly_mapping_binder import AssemblyMappingBinderWindow

        asm = self.root / "QL_Asm.SLDASM"
        asm.write_bytes(b"QL-MASTER")
        sha = __import__("hashlib").sha256(asm.read_bytes()).hexdigest()
        snap = {
            "schema_version": 1,
            "kind": "assembly_master_snapshot",
            "assembly_path": str(asm),
            "assembly_name": asm.name,
            "source_sha256_before": sha,
            "source_sha256_after": sha,
            "source_unchanged": True,
            "read_only_mode": True,
            "active_configuration": "Default",
            "configurations": ["Default"],
            "components": [],
            "equations": [{"document": asm.name, "configuration": "Default", "index": 0, "lhs": "FrameLen", "rhs": "1720", "raw": '"FrameLen"=1720'}],
            "dimensions": [{"document": asm.name, "configuration": "Default", "feature": "BaseSk", "dimension": "D1", "full_name": "D1@BaseSk", "value": 1720.0, "unit": "mm"}],
            "snapshot_sha256": "snap123",
        }
        win = AssemblyMappingBinderWindow(self._tk())
        self.addCleanup(lambda: None if win.closed else win.close())
        win.machine.set("QL-5050PX")
        win.load_pending()
        win.load_snapshot(snap)
        win.reviewer.set("李工")
        receipt_out = self.root / "customer-mapping-receipt.json"
        win.receipt_path.set(str(receipt_out))
        bound = win.bind_selected(parameter="frame_length", target_iid="dim_0", allowed_range=(1000.0, 2500.0))
        self.assertIsNotNone(bound)
        saved = win.export_receipt()
        self.assertEqual(saved, receipt_out.resolve())
        verified = verify_customer_mapping_receipt(saved, expected_assembly_path=asm)
        self.assertEqual(verified["confirmed_count"], 1)

    def test_confirmed_binding_must_have_been_scanned_in_target_configuration(self):
        from assembly_mapping_binder import build_customer_mapping_receipt
        snap = {
            "kind": "assembly_master_snapshot", "assembly_name": "master.SLDASM",
            "assembly_path": "master.SLDASM", "source_unchanged": True,
            "source_sha256_before": "a", "source_sha256_after": "a",
            "snapshot_sha256": "snapshot", "active_configuration": "Default",
            "dimensions": [{"document": "master.SLDASM", "configuration": "Default",
                            "feature": "Sketch", "dimension": "D1",
                            "feature_persistent_reference": "AQID"}],
        }
        row = {"parameter": "frame_length", "document": "master.SLDASM",
               "configuration": "Suppressed", "feature": "Sketch", "dimension": "D1",
               "allowed_range": [100, 200], "status": "confirmed"}
        with self.assertRaises(ValueError):
            build_customer_mapping_receipt(assembly_snapshot=snap, bindings=[row], machine="A01", reviewer="tester")
        row["configuration"] = "Default"
        receipt = build_customer_mapping_receipt(assembly_snapshot=snap, bindings=[row], machine="A01", reviewer="tester")
        self.assertEqual(receipt["native_feature_bindings"][0]["feature_persistent_reference"], "AQID")

    def test_readonly_scan_captures_unresolved_missing_deps_and_over_128_components(self):
        from unittest.mock import patch
        import assembly_mapping_binder as binder
        import solidworks_generator as sw

        asm = self.root / "LargeMaster.SLDASM"
        asm.write_bytes(b"LARGE-CUSTOMER-ASM-DO-NOT-TOUCH")
        existing_part = self.root / "ExistingPart.SLDPRT"
        existing_part.write_bytes(b"EXISTS")
        missing_part = self.root / "MissingPart.SLDPRT"
        suppressed_part = self.root / "SuppressedPart.SLDPRT"
        suppressed_part.write_bytes(b"SUPPRESSED")

        part_model = _FakeModel(existing_part, active_cfg="默认")

        class _RichComp(_FakeComponent):
            def __init__(self, name, path, cfg, *, model=None, supp_state=2, suppressed=False, virtual=False):
                super().__init__(name, path, cfg, model=model)
                self._supp_state = supp_state
                self._suppressed = suppressed
                self._virtual = virtual

            def IsSuppressed(self):
                return self._suppressed

            def GetSuppression2(self):
                return self._supp_state

            def IsVirtual(self):
                return self._virtual

        comps = [
            _RichComp(f"Bolt-{i}", existing_part, "默认", model=part_model, supp_state=2)
            for i in range(138)
        ]
        comps.append(_RichComp("MissingChain-1", missing_part, "默认", model=None, supp_state=2))
        comps.append(_RichComp("UnloadedDisk-1", existing_part, "默认", model=None, supp_state=1))
        comps.append(_RichComp("OptGuard-1", suppressed_part, "默认", model=None, supp_state=0, suppressed=True))

        class _RichAsmModel(_FakeModel):
            def GetDependencies2(self, _trav, _search, _ro):
                return [
                    "ExistingPart",
                    str(existing_part),
                    "MissingPart",
                    str(missing_part),
                ]

            def GetBox(self, _opts):
                return (-0.9, -0.45, 0.0, 0.9, 0.45, 1.5)

        asm_model = _RichAsmModel(asm, active_cfg="默认", cfgs=("默认", "ExportCfg"), components=comps)

        class _RichApp(_FakeApp):
            def OpenDoc6(self, filename, doc_type, options, configuration, errors, warnings):
                self.open_calls.append((filename, doc_type, options))
                return (self.model, 0, 128)

        app = _RichApp(asm_model)
        lease = _FakeLease()

        # Also test multi-dimension traversal with GetNextDisplayDimension(prev) & GetFirstSubFeature
        class _SubFeat:
            def __init__(self, name, kind, displays):
                self.Name = name
                self._kind = kind
                self._displays = list(displays)
                self._next = None

            def GetTypeName2(self):
                return self._kind

            def GetFirstDisplayDimension(self):
                return self._displays[0] if self._displays else None

            def GetNextDisplayDimension(self, prev):
                idx = self._displays.index(prev)
                return self._displays[idx + 1] if idx + 1 < len(self._displays) else None

            def GetNextSubFeature(self):
                return self._next

        class _ParentFeat:
            def __init__(self, name, sub):
                self.Name = name
                self._sub = sub

            def GetTypeName2(self):
                return "Extrusion"

            def GetFirstDisplayDimension(self):
                return None

            def GetFirstSubFeature(self):
                return self._sub

        sub_sketch = _SubFeat(
            "Sketch1",
            "ProfileFeature",
            [
                _FakeDisplayDim(_FakeDim("D1@Sketch1@Master.Part", 1.26, 0)),
                _FakeDisplayDim(_FakeDim("D2@Sketch1@Master.Part", 0.935, 0)),
            ],
        )
        asm_model._features = [_ParentFeat("Boss-Extrude1", sub_sketch)]

        with (
            patch.object(sw, "_features", side_effect=lambda m, _mod: list(getattr(m, "_features", ()))),
            patch.object(sw, "_as_interface", side_effect=lambda _m, obj, _iface: obj),
            patch("sw_session.close_owned_document", side_effect=lambda l, a, t: l.owned_docs.discard(t)),
        ):
            snap = binder.inspect_assembly_master_readonly(asm, active_session=(app, None, lease))

        self.assertTrue(snap["source_unchanged"])
        self.assertFalse(asm_model.saved)
        self.assertEqual(snap["open_errors"], 0)
        self.assertEqual(snap["open_warnings"], 128)
        self.assertEqual(snap["component_summary"]["total"], 141)
        self.assertEqual(snap["component_summary"]["resolved"], 138)
        self.assertEqual(snap["component_summary"]["suppressed"], 1)
        self.assertEqual(snap["component_summary"]["lightweight"], 1)
        self.assertEqual(snap["component_summary"]["unresolved"], 2)
        self.assertEqual(snap["assembly_envelope_mm"], [1800.0, 900.0, 1500.0])
        self.assertEqual(len(snap["missing_dependency_files"]), 1)
        self.assertEqual(snap["missing_dependency_files"][0]["path"], str(missing_part))
        reasons = {u["name"]: u["reason"] for u in snap["unresolved_references"]}
        self.assertEqual(reasons["MissingChain-1"], "missing_file_on_disk")
        self.assertEqual(reasons["UnloadedDisk-1"], "unsuppressed_model_not_loaded")
        dim_vals = {(d["dimension"], d["value"]) for d in snap["dimensions"]}
        self.assertIn(("D1", 1260.0), dim_vals)
        self.assertIn(("D2", 935.0), dim_vals)


if __name__ == "__main__":
    unittest.main()
