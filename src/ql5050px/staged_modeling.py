"""Audited serial execution. Model success and cleanup success are independent."""
import hashlib,json,os,time,traceback
from pathlib import Path


def hash_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class Journal:
    def __init__(self,path):self.path=Path(path)
    def record(self,phase,status,**evidence):
        row={'phase':phase,'status':status,'time':time.time(),**evidence}
        with self.path.open('a',encoding='utf-8') as stream:
            stream.write(json.dumps(row,ensure_ascii=False,allow_nan=False)+'\n');stream.flush();os.fsync(stream.fileno())


def atomic_checkpoint(path,result):
    path=Path(path);temporary=path.with_suffix('.new')
    with temporary.open('w',encoding='utf-8') as stream:
        json.dump(result,stream,indent=2,allow_nan=False);stream.flush();os.fsync(stream.fileno())
    temporary.replace(path)


def execute_part_job(plan,host,folder):
    """Host is already inside the proved STA. No unknown process shutdown."""
    folder=Path(folder);folder.mkdir(parents=True,exist_ok=False)
    log=Journal(folder/'stages.jsonl')
    result={'worker_pid':os.getpid(),'modeling':'not_started','cleanup':'not_started','native_acceptance':'pending_windows_validation'}
    created=False
    def checkpoint(phase):
        result['last_durable_phase']=phase
        result['process_exit']='pending_external_observation'
        atomic_checkpoint(folder/'checkpoint.json',result)
    checkpoint('queued')
    try:
        host.preflight(plan,folder);log.record('preflight','ok');checkpoint('preflight')
        host.create();created=True;log.record('document','created');checkpoint('document_created')
        for feature in plan['features']:
            result['active_feature']={'id':feature['id'],'kind':feature['kind']}
            log.record('feature','started',**result['active_feature']);checkpoint('before_feature_call')
            value=host.create_editable_feature(feature)
            host.rebuild();log.record('feature','rebuilt',id=feature['id'],source=feature.get('evidence'),native=value)
            result['last_feature']=feature['id'];checkpoint('feature_rebuilt')
        host.verify_feature_tree([f['id'] for f in plan['features']]);log.record('readback','ok')
        output=folder/'part.SLDPRT';host.save(output)
        if not output.is_file() or not output.stat().st_size:raise RuntimeError('missing output after save')
        log.record('save','ok',sha256=hash_file(output),bytes=output.stat().st_size)
        result.update(modeling='saved_pending_reopen',output=str(output),sha256=hash_file(output));checkpoint('saved_before_close')
        host.close();created=False;log.record('close_before_reopen','ok');checkpoint('closed_before_reopen')
        host.reopen(output);created=True;host.rebuild()
        result['readback']=host.verify_feature_tree([f['id'] for f in plan['features']])
        result['flat_export']=host.export_flat(output)
        log.record('flat_export','recorded',result=result['flat_export'])
        result.update(modeling='saved_reopened',output=str(output),sha256=hash_file(output))
        log.record('reopen','ok',readback=result['readback']);checkpoint('reopen_readback')
    except Exception as exc:
        result.update(modeling='failed',error=type(exc).__name__+': '+str(exc));log.record('modeling','failed',error=result['error'],feature=result.get('active_feature'),traceback=traceback.format_exc())
    finally:
        try:
            if created:host.close()
            result['cleanup']='owned_document_closed';log.record('cleanup','document_closed')
        except Exception as exc:
            result.update(cleanup='failed',cleanup_error=str(exc));log.record('cleanup','failed',error=str(exc))
        # Persist before Python/COM process teardown; cannot certify its exit.
        result['process_exit']='pending_external_observation'
        checkpoint('final_document_cleanup')
    return result


class MockHost:
    """Offline feature contract only, never writes a fake SLDPRT."""
    supported_feature_kinds={'sketch','extrude','cut','hole','fillet','chamfer','mirror','pattern','revolve','base_flange','sketched_bend','relief'}
    def inspect(self,plan):
        seen=set();rows=[]
        for f in plan['features']:
            if f['kind'] not in self.supported_feature_kinds:raise ValueError('unsupported mock feature')
            if not set(f.get('depends_on',[]))<=seen:raise ValueError('dependency order invalid')
            if not f.get('confirmed'):raise ValueError('unconfirmed feature')
            seen.add(f['id']);rows.append({'id':f['id'],'kind':f['kind'],'simulated':True})
        return {'features':rows,'status':'mock_only','cad_executed':False,'native_acceptance':'pending_windows_validation'}


def modeling_batch(request,output_dir=None):
    if output_dir is None:raise ValueError('batch requires isolated output_dir')
    root=Path(output_dir);resume=request.get('resume',False)
    root.mkdir(parents=True,exist_ok=resume)
    signature=hashlib.sha256(json.dumps(request.get('jobs',[]),sort_keys=True).encode()).hexdigest()
    spec=root/'request.sha256'
    if spec.exists() and spec.read_text(encoding='utf-8-sig')!=signature:raise ValueError('changed batch cannot resume')
    spec.write_text(signature,encoding='utf-8')
    rows=[];ids=set()
    for job in request['jobs']:
        name=job['id']
        if not name.replace('-','').replace('_','').isalnum() or name in ids:raise ValueError('unique safe ids required')
        ids.add(name);path=root/(name+'.json')
        if path.exists() and resume:
            rows.append(json.loads(path.read_text(encoding='utf-8-sig')));continue
        try:result={'id':name,**MockHost().inspect(job['plan'])}
        except Exception as exc:result={'id':name,'status':'failed','error':str(exc)}
        with path.open('x',encoding='utf-8') as stream:json.dump(result,stream,indent=2)
        rows.append(result)
    return {'results':rows,'status':'review_required','cad_executed':False,'plan':{},'native_acceptance':'pending_windows_validation'}
