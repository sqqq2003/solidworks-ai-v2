"""Serial, opt-in delivery after a complete batch; reuse single-sheet checks."""
from pathlib import Path


def delivery_specs(jobs,args):
    from batch_export import resolved_part_thickness
    from factory_bend_rules import shop_bend_spec
    from sheet_desktop_delivery import delivery_rule
    specs={}
    for job in jobs:
        thickness=resolved_part_thickness(job,args.thickness)
        selection=delivery_rule(thickness,args.radius,args.angle,flat_only=not job.bend_indices,
            k_factor=args.k_factor,deduction=args.bend_deduction,reverse=args.flip)
        expected=getattr(args,'batch_factory_table_sha256',None)
        if selection and expected and selection['table_file_sha256']!=expected:
            raise ValueError('下料资料扣除表与确认任务不一致')
        allowance=shop_bend_spec(thickness,args.radius,args.angle,reverse=args.flip)[0] if job.bend_indices else None
        specs[job.label]=(thickness,allowance,selection)
    return specs


def export_batch_deliveries(results,selected,analysis,args,verify):
    from app_logging import get_journal
    from cad_analyzer import primitive_bounds
    from sheet_desktop_delivery import export_sheet_delivery,validate_delivery_receipt,sha
    from sw_session import SessionOwnershipError,SwCallTimeoutError,is_com_server_disconnect
    journal=get_journal();specs=delivery_specs(selected,args)
    # An incomplete generation may have left an unknown session. Do no more CAD.
    if (len(results)!=len(selected) or any(not item.ok or item.auto_bend_abandoned or
            item.bend_failed_count or item.bend_count!=len(item.job.bend_indices) for item in results)):
        return [{'label':job.label,'status':'not_run','error':'模型批次未完整完成，未继续CAD导出'} for job in selected]
    source_hash=getattr(args,'batch_source_sha256',None)
    if not source_hash or sha(analysis.path)!=source_hash:raise ValueError('批量下料资料缺少有效来源SHA绑定')
    records=[];blocked=False
    for item in results:
        row={'label':item.job.label,'profile':item.job.profile_index+1,'path':str(item.path),
             'bend_count':item.bend_count,'line_role_review_sha256':item.job.line_role_review_sha256}
        if blocked:
            records.append(dict(row,status='not_run',error='原生会话状态不明，未继续导出'));continue
        try:
            if sha(analysis.path)!=source_hash:raise ValueError('来源在导出期间变化')
            current=delivery_specs([item.job],args)[item.job.label]
            if current!=specs[item.job.label]:raise ValueError('工艺表在导出期间变化，请重新确认')
            thickness,allowance,selection=current
            before=sha(item.path)
            reopened=verify(item,bends=item.job.bend_indices,thickness_mm=thickness,
                radius_mm=args.radius,angle_degrees=args.angle,allowance=allowance)
            if sha(item.path)!=before:raise ValueError('保存重开期间模型变化，不能继续导出')
            x0,y0,x1,y1=primitive_bounds(analysis.profiles[item.job.profile_index])
            receipt=export_sheet_delivery(item.path,source=analysis.path,source_sha256=source_hash,
                expected_size_mm=[x1-x0,y1-y0],thickness_mm=thickness,bend_count=item.bend_count,
                selection=selection,reopen=reopened,source_profile=item.job.profile_index+1)
            validate_delivery_receipt(receipt,item.path,source_hash,bend_count=item.bend_count,
                source_profile=item.job.profile_index+1)
            records.append(dict(row,status='exported_pending_engineering_review',reopen=reopened,sheet_delivery=receipt))
        except Exception as error:
            journal.exception('batch_sheet_delivery_failed',error,label=item.job.label,model=str(item.path))
            records.append(dict(row,status='incomplete',error=str(error),model_preserved=Path(item.path).is_file()))
            blocked=isinstance(error,(SessionOwnershipError,SwCallTimeoutError)) or is_com_server_disconnect(error)
    return records


def validate_batch_delivery_event(done,job):
    from sheet_desktop_delivery import resize_metadata,validate_delivery_receipt,sha
    if sha(job['source'])!=job['source_sha256']:raise ValueError('批量下料来源已变化')
    rows=done.get('deliveries');labels=job['selected_labels'];folder=Path(job['output_dir']).resolve()
    if (not isinstance(rows,list) or len(rows)!=len(labels) or
            len({r.get('label') for r in rows if isinstance(r,dict)})!=len(labels) or
            {r.get('label') for r in rows if isinstance(r,dict)}!=set(labels)):
        raise ValueError('批量下料资料回执与选择清单不符')
    policy=resize_metadata(job.get('uniform_scale'),job.get('preserve_circle_holes',False))
    verified=[]
    for row in rows:
        row_status=row.get('status')
        if row_status not in {'exported_pending_engineering_review','incomplete','not_run'}:
            raise ValueError('批量下料资料状态无效：'+str(row_status))
        if row_status!='exported_pending_engineering_review':continue
        profile=row.get('profile')
        if type(profile) is not int or profile<1:raise ValueError('批量下料缺少有效来源轮廓编号')
        part=Path(row['path']).resolve(strict=True)
        if part.parent!=folder or part.suffix.casefold()!='.sldprt' or Path(row['path']).is_symlink():
            raise ValueError('批量下料模型不在本次输出目录')
        if (row.get('reopen') or {}).get('sheet_parameters_verified') is not True:raise ValueError('批量下料缺少重开参数核对')
        validate_delivery_receipt(row.get('sheet_delivery'),part,job['source_sha256'],
            bend_count=row.get('bend_count'),resize=policy,source_profile=profile)
        verified.append(str(part))
    return verified


def summarize_batch_delivery(done,job):
    """Compute verified batch counts from manifest evidence rather than CLI event strings."""
    from sheet_desktop_delivery import inspect_delivery_manifest
    rows=done.get('deliveries') or []
    labels=job.get('selected_labels') or []
    models_completed=done.get('ok',0) if type(done.get('ok')) is int else 0
    models_failed=done.get('failed',0) if type(done.get('failed')) is int else 0
    models_not_run=len(done.get('not_run') or [])
    delivery_complete=0;delivery_incomplete=0;delivery_not_run=0
    hole_matched=0;hole_pending=0;hole_details=[]
    for row in rows:
        st=row.get('status')
        if st=='exported_pending_engineering_review':
            delivery_complete+=1
            info=inspect_delivery_manifest(Path(row['path']).resolve(strict=True))
            hc_status=info['hole_check_status']
            hole_details.append({'label':row.get('label'),'status':hc_status,'reason':info.get('hole_check_reason')})
            if hc_status=='matched':hole_matched+=1
            else:hole_pending+=1
        elif st=='incomplete':delivery_incomplete+=1
        else:delivery_not_run+=1
    return {
        'batch_selected_parts':len(labels),
        'batch_models_completed':models_completed,
        'batch_models_failed':models_failed,
        'batch_models_not_run':models_not_run,
        'batch_delivery_verified_parts':delivery_complete,
        'batch_delivery_incomplete_parts':delivery_incomplete,
        'batch_delivery_not_run_parts':delivery_not_run,
        'batch_delivery_verified':delivery_complete==len(labels) and models_failed==0 and models_not_run==0,
        'hole_checks_matched':hole_matched,
        'hole_checks_pending':hole_pending,
        'hole_check_details':hole_details,
    }
