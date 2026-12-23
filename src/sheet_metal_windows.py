"""Native bridge: existing generator, then fresh reopen and feature readback.

Call the entire pipeline in sw_session.run_on_task_sta. No implicit user-session
attachment and no process termination. COM imports remain Windows-call-only.
"""
from dataclasses import asdict
import gc
import logging
import sys
import time
from pathlib import Path

logger = logging.getLogger(__name__)


class WindowsSheetMetalPort:
    simulated = False

    def __init__(self, *, allow_relief_retries=True):
        self.allow_relief_retries = bool(allow_relief_retries)

    def guard(self):
        """Probe the owned application before Open, Save, Close, or readback.

        ``require_model_write`` calls ``GetProcessID`` on the bound IDispatch.
        ``CO_E_OBJNOTCONNECTED`` is normalized to ``ComSessionDisconnected`` and
        rediscovers that same PID once. If the part is already on disk, the
        pipeline records ``saved_com_disconnected_after_generation`` (exit 0)
        instead of failing the whole job.
        """
        if sys.platform != 'win32':
            raise RuntimeError('SolidWorks native execution requires Windows')
        from sw_session import require_model_write
        return require_model_write()

    def generate(self, analysis, plan, part):
        self.guard()
        from bend_allowance import BendAllowanceSpec
        from solidworks_generator import generate_sheet_metal_with_relief_retries, generate_sheet_metal
        p = plan['parameters']
        has_bends=bool(plan['bend_indices'])
        generate = generate_sheet_metal_with_relief_retries if has_bends and self.allow_relief_retries else generate_sheet_metal
        # SW stores a radius on every base flange, including a plate without bends.
        # Use thickness only for this unused native storage field; no K is supplied
        # or certified, and any future bend must pass a new fully specified plan.
        radius=p['radius_mm'] if has_bends else p['thickness_mm']
        angle=p['angle_degrees'] if has_bends else 90.0
        allowance=BendAllowanceSpec(**plan['bend_allowance']['spec']) if has_bends else None
        result = generate(analysis, plan['profile_index'], plan['bend_indices'],
            p['thickness_mm'], radius, angle, part,
            flip_direction=p['flip_direction'] if has_bends else False, auto_bend=has_bends, cad_import=False,
            relief_bend_indices=plan['relief_bend_indices'],
            bend_allowance=allowance,
            close_saved_document=True)
        data = asdict(result)
        data['path'] = Path(result.path).name
        if not has_bends:
            data['flat_only']=True
            data['native_storage_only']={'radius_mm':radius,'angle_degrees':angle,
                'source':'unused_base_flange_fields_not_manufacturing_parameters','k_factor_assigned':False}
        self.completed_bend_count = result.bend_count
        return data

    def reopen_inspect(self, part):
        lease = self.guard()
        import pythoncom
        import win32com.client
        from sw_session import close_owned_document, require_model_write
        from solidworks_generator import (_connect_task_solidworks, ensure_solidworks_typelib,
            _as_interface, _features, _com_read)
        apartment_owned = bool(getattr(lease, "com_initialized", False))
        if not apartment_owned:
            pythoncom.CoInitialize()
        _started = time.monotonic()
        _owned_before = list(lease.owned_docs)
        app = None
        title = None
        # COM wrappers created below. They are initialized here so the
        # finally block can release them even when the try body fails early.
        model = None
        features = []
        definition = None
        data = None
        custom = None
        raw_model = None
        opened = None
        try:
            raw, _ = _connect_task_solidworks(lease, win32com, pythoncom)
            module = ensure_solidworks_typelib()
            app = _as_interface(module, raw, 'ISldWorks')
            lease.note_bound_application(app)
            # A fresh reopening is mandatory, not inspecting an unsaved live handle.
            if str(part.name) in lease.owned_docs:
                close_owned_document(lease, app, part.name)
            require_model_write(lease)
            opened = app.OpenDoc6(str(part), 1, 1, '', 0, 0)
            raw_model = opened[0] if isinstance(opened, tuple) else opened
            if raw_model is None:
                raise RuntimeError('OpenDoc6 failed for generated native part')
            model = _as_interface(module, raw_model, 'IModelDoc2')
            title = str(_com_read(model, 'GetTitle'))
            if title in lease.foreign_titles:
                raise RuntimeError('reopened title belongs to another document')
            lease.note_owned_document(title, handle_id=id(raw_model))
            require_model_write(lease)
            rebuilt = bool(_com_read(model, 'EditRebuild3'))
            features = _features(model, module)
            types = [str(_com_read(f, 'GetTypeName2')) for f in features]
            evidence = {'reopened': True, 'rebuilt': rebuilt, 'feature_types': types,
                'editable': False, 'completed_bend_count': getattr(self, 'completed_bend_count', None), 'bend_feature_count': sum(t in {'SM3dBend', 'SketchBend', 'SMEdgeFlange'} for t in types)}
            for feature, kind in zip(features, types):
                if kind != 'SheetMetal':
                    continue
                definition = feature.GetDefinition()
                data = _as_interface(module, definition, 'ISheetMetalFeatureData')
                if not data.AccessSelections(model, None):
                    raise RuntimeError('sheet-metal definition selection access failed')
                try:
                    evidence['thickness_mm'] = float(data.Thickness) * 1000
                    evidence['radius_mm'] = float(data.BendRadius) * 1000
                    custom = _as_interface(module, data.GetCustomBendAllowance(), 'ICustomBendAllowance')
                    evidence['bend_allowance_type'] = int(custom.Type)
                    if int(custom.Type)==2:evidence['k_factor'] = float(custom.KFactor)
                    elif int(custom.Type)==4:evidence['bend_deduction_mm']=float(custom.BendDeduction)*1000
                    elif int(custom.Type)==3:evidence['bend_allowance_mm']=float(custom.BendAllowance)*1000
                    evidence['editable'] = int(custom.Type) in {2,3,4}
                finally:
                    data.ReleaseSelectionAccess()
                break
            positions=[];position_errors=[]
            for feature,kind in zip(features,types):
                if kind not in {'SM3dBend','SketchBend'}:continue
                try:
                    bend_data=_as_interface(module,feature.GetDefinition(),'ISketchedBendFeatureData')
                    positions.append(int(bend_data.PositionType))
                except Exception as error:
                    from sw_session import is_com_server_disconnect
                    if is_com_server_disconnect(error):raise
                    position_errors.append(str(error))
                finally:bend_data=None
            from native_hole_patterns import read_pattern
            pattern_evidence=[]
            for feature,kind in zip(features,types):
                effective_kind=str(_com_read(feature,'GetTypeName')) if kind=='ICE' else kind
                if effective_kind=='LPattern':
                    observed=read_pattern(feature,model,module)
                    pattern_evidence.append({**observed,'feature_name':str(feature.Name)})
            evidence['native_hole_patterns']=pattern_evidence
            evidence['sketched_bend_position_types']=positions
            evidence['bend_position_readback_errors']=position_errors
            from solidworks_generator import _read_sketched_bend_parameters
            evidence['sketched_bend_parameters']=_read_sketched_bend_parameters(model,module)
            try:
                evidence['geometry_states'] = measure_folded_and_flat(model, module)
            except Exception as exc:
                # The caller closes this unsaved inspection document in finally.
                # Failed restoration must not permit export or acceptance.
                raise RuntimeError("folded/flat measurement or state restoration failed: " + str(exc)) from exc
            return evidence
        finally:
            # Issue #19 S5: COM release order. Drop every wrapper this
            # function created, in reverse creation order, force a GC pass,
            # and only then unload COM. Unloading COM while wrappers are
            # still referenced is the prime suspect for the p248 teardown
            # AV (EXIT=139 / 0xC0000005). The app wrapper itself is owned
            # by the task lease, not by this function, so it is
            # intentionally NOT released here. pending_windows_validation:
            # this order has never run on real SolidWorks hardware.
            try:
                if title and title in lease.owned_docs and app is not None:
                    close_owned_document(lease, app, title)
            finally:
                from run_recovery import assert_release_order
                order = []
                if custom is not None:
                    order.append('release:custom')
                if data is not None:
                    order.append('release:data')
                if definition is not None:
                    order.append('release:definition')
                if features:
                    order.append('release:features')
                if model is not None:
                    order.append('release:model')
                if raw_model is not None:
                    order.append('release:raw_model')
                if opened is not None:
                    order.append('release:opened')
                custom = data = definition = None
                features = []
                model = raw_model = opened = None
                gc.collect()
                if not apartment_owned:
                    order.append('uninitialize')
                    pythoncom.CoUninitialize()
                assert_release_order(order)
                logger.info('teardown S5 com_release order=%s owned_docs_before=%s '
                            'owned_docs_after=%s pid=%s elapsed_ms=%s',
                            order, _owned_before, list(lease.owned_docs),
                            lease.spawned_pid,
                            int((time.monotonic() - _started) * 1000))

    def export_flat(self, part, dxf):
        self.guard()
        from solidworks_generator import export_flat_pattern_dxf
        export_flat_pattern_dxf(part, dxf, close_document=True)
        self._release_staging_folder_handle(part)

    def _release_staging_folder_handle(self, part):
        # SW holds its last-used folder open while alive, blocking the publish rename; a CWD redirect releases it.
        lease = self.guard()
        import pythoncom
        import win32com.client
        from solidworks_generator import _connect_task_solidworks
        apartment_owned = bool(getattr(lease, 'com_initialized', False))
        if not apartment_owned:
            pythoncom.CoInitialize()
        app = None
        try:
            app, _ = _connect_task_solidworks(lease, win32com, pythoncom)
            target = str(Path(part).resolve().parent.parent)
            ok = bool(app.SetCurrentWorkingDirectory(target))
            logger.info('publish folder handle release: cwd->%s ok=%s', target, ok)
        except Exception as exc:
            logger.warning('could not redirect SolidWorks working directory: %s', exc)
        finally:
            app = None
            gc.collect()
            if not apartment_owned:
                pythoncom.CoUninitialize()

    def abort(self, stage):
        # Generation/inspection/export close only their owned document in finally.
        # If a lease was poisoned, preserve staging for Windows recovery.
        self.guard()


def measure_folded_and_flat(model, module):
    """Inspect the owned work part in both states, restore suppression, never save.

    Bounding boxes are in model axes, in mm; DXF axes may differ. These are
    diagnostics, not automatic validation of a dimensional manufacturing datum.
    """
    from sw_session import require_model_write
    from solidworks_generator import _features, _body_bounds, _as_interface, _com_read
    lease = require_model_write()
    features = [f for f in _features(model, module) if _com_read(f, 'GetTypeName2') == 'FlatPattern']
    if len(features) != 1:
        raise RuntimeError('expected one FlatPattern for geometry measurements')
    feature = features[0]
    suppressed = _com_read(feature, 'IsSuppressed')
    if type(suppressed) is not bool:
        raise RuntimeError('flat suppression state unavailable')
    part = _as_interface(module, model, 'IPartDoc')

    def set_flat(flat):
        require_model_write(lease)
        model.ClearSelection2(True)
        if not model.Extension.SelectByID2(feature.Name, 'BODYFEATURE', 0., 0., 0., False, 0, None, 0):
            raise RuntimeError('cannot select flat feature for measurement')
        _com_read(model, 'EditUnsuppress2' if flat else 'EditSuppress2')
        model.ClearSelection2(True)
        require_model_write(lease)
        if not _com_read(model, 'EditRebuild3'):
            raise RuntimeError('geometry measurement rebuild failed')
        if bool(_com_read(feature, 'IsSuppressed')) == flat:
            raise RuntimeError('flat suppression did not change')

    try:
        set_flat(False)
        folded = [v * 1000 for v in _body_bounds(part, module)]
        set_flat(True)
        flat = [v * 1000 for v in _body_bounds(part, module)]
        return {'status': 'measured', 'units': 'mm', 'folded_bounds': folded,
                'flat_bounds': flat, 'axes': 'model_axes', 'saved': False}
    finally:
        set_flat(not suppressed)

