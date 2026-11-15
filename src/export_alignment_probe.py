"""One isolated export per probe. A file written before COM failure is not a pass."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import shutil

VARIANTS={
    'default':([0.0]*12,False,False),
    'xy_zero_normal':([0.,0.,0.,1.,0.,0.,0.,1.,0.,0.,0.,0.],False,False),
    'xflip':([0.0]*12,True,False),
}


def sha(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def run_single_probe(source,output,variant,sw_exe,*,driver_context=None):
    if variant not in VARIANTS:raise ValueError('unknown probe variant')
    source=Path(source).resolve(strict=True);output=Path(output).resolve()
    if source.suffix.casefold()!='.sldprt':raise ValueError('probe requires SLDPRT')
    original_hash=sha(source);output.mkdir(parents=True,exist_ok=False)
    model=output/'isolated.SLDPRT';shutil.copy2(source,model);target=output/'export.DXF'
    alignment,xflip,yflip=VARIANTS[variant]
    r={'scope':'single_variant_isolated_native_probe','variant':variant,'alignment':alignment,
        'xflip':xflip,'yflip':yflip,'source':str(source),'source_sha256':original_hash,
        'native_api_transform_verified':False,'production_approved':False,'export_calls':0}
    def event(stage,**data):
        with (output/'events.jsonl').open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(dict(stage=stage,**data),ensure_ascii=False)+'\n')
    phase='session_start'
    try:
        with (driver_context or native_driver)(model,Path(sw_exe),r) as driver:
            phase='before_export';event(phase)
            # The context must refuse document closure after this call raises.
            r['export_calls']=1;phase='export_call'
            ok=driver(target,alignment,xflip,yflip)
            r['api_return']=bool(ok);event('export_returned',ok=bool(ok))
            phase='session_cleanup'
        phase='session_finished'
        r['status']='api_returned_true' if r.get('api_return') else 'api_returned_false'
    except Exception as error:
        r.update(status='native_probe_failed',failure_phase=phase,error_type=type(error).__name__,error=str(error),
            hresult=getattr(error,'hresult',None))
        event('exception',phase=phase,error=str(error))
    finally:
        # No COM access here; inspect files even if the native connection failed.
        r.update(output_exists=target.is_file(),source_unchanged=sha(source)==original_hash,
            isolated_model_unchanged=sha(model)==original_hash)
        if target.is_file():
            r['output_sha256']=sha(target)
            try:
                import ezdxf
                from ezdxf import bbox
                d=ezdxf.readfile(target);space=d.modelspace();bounds=bbox.extents(list(space))
                r['output_readonly']={'units':d.units,'entity_count':len(space),
                    'bounds':list(bounds.extmin)+list(bounds.extmax) if bounds.has_data else None,
                    'circles':[{'center':list(e.dxf.center),'radius':float(e.dxf.radius)} for e in space.query('CIRCLE')]}
            except Exception as error:r['output_read_error']=str(error)
        if not r['source_unchanged'] or not r['isolated_model_unchanged']:r['status']='model_changed_review_required'
        event('finished',status=r['status'],output_exists=r['output_exists'])
        with (output/'result.json').open('x',encoding='utf-8') as stream:json.dump(r,stream,ensure_ascii=False,indent=2)
    return r


@contextmanager
def native_driver(model,sw_exe,result):
    import pythoncom
    import win32com.client
    from sw_owned_launch import owned_solidworks
    from sw_session import current_lease,require_model_write
    from solidworks_generator import _as_interface,_connect_task_solidworks,ensure_solidworks_typelib
    binding=None
    try:
        with owned_solidworks(sw_exe) as binding:
            lease=current_lease();sw,_=_connect_task_solidworks(lease,win32com,pythoncom)
            tlb=ensure_solidworks_typelib();app=_as_interface(tlb,sw,'ISldWorks')
            result['sw_revision']=str(app.RevisionNumber())
            require_model_write(lease)
            opened=app.OpenDoc6(str(model),1,1,'',0,0);raw=opened[0] if isinstance(opened,tuple) else opened
            if raw is None:raise RuntimeError('probe model did not open')
            title=raw.GetTitle();lease.note_owned_document(title,handle_id=id(raw))
            part=_as_interface(tlb,raw,'IPartDoc');fault=False
            def export(target,alignment,xflip,yflip):
                nonlocal fault
                require_model_write(lease)
                try:
                    return part.ExportToDWG2(str(target),str(model),1,True,
                        win32com.client.VARIANT(pythoncom.VT_ARRAY|pythoncom.VT_R8,alignment),
                        xflip,yflip,1,win32com.client.VARIANT(pythoncom.VT_EMPTY,None))
                except Exception:
                    fault=True;raise
            try:yield export
            finally:
                if fault:result['document_cleanup']='deferred_after_COM_fault_no_more_document_calls'
                else:
                    try:
                        require_model_write(lease);app.CloseDoc(title)
                        result['document_cleanup']='close_owned_document_requested'
                    except Exception as error:
                        result['document_cleanup_error']=str(error);raise
    finally:
        if binding is not None:result['session_after_context']=binding.evidence()
