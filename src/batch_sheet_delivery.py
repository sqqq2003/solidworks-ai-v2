"""Serial, opt-in delivery after a complete batch; reuse single-sheet checks."""
from pathlib import Path


def selected_profile_map(job,*,require_binding=False):
    from cad_analyzer import analyze_cad_file
    from batch_export import discover_sheet_parts
    from sheet_desktop_delivery import sha
    if sha(job['source'])!=job['source_sha256']:raise ValueError('批量下料来源已变化')
    labels=job.get('selected_labels')
    if (not isinstance(labels,list) or not labels or len(labels)>400 or
            any(not isinstance(v,str) or not v for v in labels) or len(set(labels))!=len(labels)):
        raise ValueError('需要明确且唯一的批量选择清单')
    if Path(job['source']).suffix.casefold()!='.dxf':raise ValueError('批量身份绑定需要DXF工作副本')
    raw_frames = job.get('include_text_frame_labels')
    allowed_frames: set[str] = set()
    if raw_frames is not None:
        if (
            not isinstance(raw_frames, (list, tuple))
            or any(not isinstance(v, str) or not v.strip() for v in raw_frames)
            or len(set(raw_frames)) != len(raw_frames)
        ):
            raise ValueError('允许转为零件的文字框清单格式无效')
        if set(raw_frames) - set(labels):
            raise ValueError('允许转为零件的文字框清单包含未选中的零件')
        allowed_frames = set(raw_frames)
    known={p.label:p.profile_index+1 for p in discover_sheet_parts(analyze_cad_file(job['source'])) if (not p.text_frame or p.label in allowed_frames)}
    if set(labels)-set(known):raise ValueError('所选零件已不在来源图纸中')
    expected={label:known[label] for label in labels}
    bound=job.get('selected_profiles')
    if ((require_binding and bound is None) or (bound is not None and
            (bound!=expected or any(type(v) is not int for v in bound.values())))):
        raise ValueError('来源零件身份与确认任务不一致，请重新确认')
    if sha(job['source'])!=job['source_sha256']:raise ValueError('身份解析期间来源变化')
    return expected


def _claim_file(path,folder,seen):
    import os
    raw=Path(path)
    resolved=raw.resolve(strict=True)
    if raw.is_symlink() or resolved.parent!=folder or not resolved.is_file() or not resolved.stat().st_size:
        raise ValueError('批量模型路径不安全或文件为空')
    key=str(resolved).casefold();identity=os.stat(resolved)
    inode=(identity.st_dev,identity.st_ino)
    if key in seen or (identity.st_ino and inode in seen):raise ValueError('同一模型不能重复计作不同零件')
    seen.add(key)
    if identity.st_ino:seen.add(inode)
    return resolved


def model_inventory(done,job,expected):
    parts=done.get('parts');not_run=done.get('not_run');labels=set(expected)
    if not isinstance(parts,list) or not isinstance(not_run,list) or any(not isinstance(v,str) for v in not_run):
        raise ValueError('批量结果缺少逐件模型和未运行清单')
    by_label={};seen=set();folder=Path(job['output_dir']).resolve()
    for part in parts:
        if not isinstance(part,dict):raise ValueError('模型回执无效')
        label=part.get('label');status=part.get('status')
        if not isinstance(label,str) or label not in labels or label in by_label:raise ValueError('模型编号重复或不属于本任务')
        if 'profile' in part and (type(part['profile']) is not int or part['profile']!=expected[label]):
            raise ValueError('模型回执套用了其他来源轮廓')
        if status not in {'passed','degraded','unverified_existing','failed'}:raise ValueError('模型回执状态无效')
        if status!='failed':
            path=_claim_file(part.get('path',''),folder,seen)
            if path.suffix.casefold()!='.sldprt':raise ValueError('模型必须为SLDPRT')
        by_label[label]=part
    missing=labels-set(by_label)
    if len(set(not_run))!=len(not_run) or set(not_run)!=missing:raise ValueError('未运行清单与逐件模型不符')
    ok=sum(p['status']!='failed' for p in parts);failed=len(parts)-ok
    if (type(done.get('ok')) is not int or done['ok']!=ok or type(done.get('failed')) is not int or done['failed']!=failed
            or ('total' in done and (type(done['total']) is not int or done['total']!=len(parts)))):
        raise ValueError('批量汇总与逐件模型数量不符')
    return by_label,ok,failed,len(missing)


def delivery_specs(jobs,args,*,thickness_overrides=None,part_bend_overrides=None):
    from batch_export import resolved_part_thickness, normalize_part_bend_overrides
    from factory_bend_rules import shop_bend_spec
    from sheet_desktop_delivery import delivery_rule
    norm_bend = normalize_part_bend_overrides(part_bend_overrides) if part_bend_overrides else {}
    specs={}
    for job in jobs:
        thickness=resolved_part_thickness(job,args.thickness,thickness_overrides=thickness_overrides)
        ov = norm_bend.get(job.label)
        if ov is not None and job.bend_indices:
            if ov['mode'] != 'bend_deduction':
                raise ValueError('批量下料资料要求本厂BD表，不支持K或BA模式')
            selection=delivery_rule(thickness,args.radius,args.angle,flat_only=False,
                k_factor=None,deduction=ov['bend_deduction_mm'],reverse=args.flip)
        else:
            selection=delivery_rule(thickness,args.radius,args.angle,flat_only=not job.bend_indices,
                k_factor=args.k_factor,deduction=args.bend_deduction,reverse=args.flip)
        expected=getattr(args,'batch_factory_table_sha256',None)
        if selection and expected and selection['table_file_sha256']!=expected:
            raise ValueError('下料资料扣除表与确认任务不一致')
        allowance=shop_bend_spec(thickness,args.radius,args.angle,reverse=args.flip)[0] if job.bend_indices else None
        specs[job.label]=(thickness,allowance,selection)
    return specs


def export_batch_deliveries(results,selected,analysis,args,verify,*,part_resizes=None,thickness_overrides=None,part_bend_overrides=None):
    from app_logging import get_journal
    from cad_analyzer import primitive_bounds
    from profile_sanitize import densify_closed_profile
    from sheet_desktop_delivery import export_sheet_delivery,resize_metadata,validate_delivery_receipt,sha
    from sw_session import SessionOwnershipError,SwCallTimeoutError,is_com_server_disconnect
    journal=get_journal();specs=delivery_specs(selected,args,thickness_overrides=thickness_overrides,part_bend_overrides=part_bend_overrides)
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
            current=delivery_specs([item.job],args,thickness_overrides=thickness_overrides,part_bend_overrides=part_bend_overrides)[item.job.label]
            if current!=specs[item.job.label]:raise ValueError('工艺表在导出期间变化，请重新确认')
            thickness,allowance,selection=current
            before=sha(item.path)
            reopened=verify(item,bends=item.job.bend_indices,thickness_mm=thickness,
                radius_mm=args.radius,angle_degrees=args.angle,allowance=allowance)
            if sha(item.path)!=before:raise ValueError('保存重开期间模型变化，不能继续导出')
            resize_spec=(part_resizes or {}).get(item.job.label)
            if resize_spec is not None:
                from sheet_part_resize import apply_part_resize
                part_analysis,_=apply_part_resize(analysis,item.job.profile_index,resize_spec)
                b=primitive_bounds(densify_closed_profile(part_analysis.profiles[item.job.profile_index]))
                resize_meta=resize_metadata(part_resize=resize_spec)
            else:
                b=primitive_bounds(analysis.profiles[item.job.profile_index])
                resize_meta=resize_metadata()
            x0,y0,x1,y1=b
            receipt=export_sheet_delivery(item.path,source=analysis.path,source_sha256=source_hash,
                expected_size_mm=[x1-x0,y1-y0],thickness_mm=thickness,bend_count=item.bend_count,
                selection=selection,reopen=reopened,resize=resize_meta,source_profile=item.job.profile_index+1)
            validate_delivery_receipt(receipt,item.path,source_hash,bend_count=item.bend_count,
                resize=resize_meta,source_profile=item.job.profile_index+1)
            records.append(dict(row,status='exported_pending_engineering_review',reopen=reopened,sheet_delivery=receipt))
        except Exception as error:
            journal.exception('batch_sheet_delivery_failed',error,label=item.job.label,model=str(item.path))
            blocked=isinstance(error,(SessionOwnershipError,SwCallTimeoutError)) or is_com_server_disconnect(error)
            records.append(dict(row,status='incomplete',error=str(error),model_preserved=Path(item.path).is_file(),
                                session_disconnected=blocked))
    return records


def validate_batch_delivery_event(done,job):
    from sheet_desktop_delivery import resize_metadata,validate_delivery_receipt,sha
    if sha(job['source'])!=job['source_sha256']:raise ValueError('批量下料来源已变化')
    expected=selected_profile_map(job)
    models,_,_,_=model_inventory(done,job,expected)
    rows=done.get('deliveries');labels=job['selected_labels'];folder=Path(job['output_dir']).resolve()
    if (not isinstance(rows,list) or len(rows)!=len(labels) or
            len({r.get('label') for r in rows if isinstance(r,dict)})!=len(labels) or
            {r.get('label') for r in rows if isinstance(r,dict)}!=set(labels)):
        raise ValueError('批量下料资料回执与选择清单不符')
    policy=resize_metadata(job.get('uniform_scale'),job.get('preserve_circle_holes',False))
    resizes_by_label={item['label']:item for item in (job.get('part_resizes') or ()) if isinstance(item,dict) and 'label' in item}
    verified=[];seen=set();folders=set()
    for row in rows:
        if not isinstance(row,dict):raise ValueError('资料回执必须为对象')
        row_status=row.get('status')
        if row_status not in {'exported_pending_engineering_review','incomplete','not_run'}:
            raise ValueError('批量下料资料状态无效：'+str(row_status))
        if 'profile' in row and (type(row['profile']) is not int or row['profile']!=expected[row['label']]):
            raise ValueError('资料回执套用了其他来源轮廓')
        if row_status=='incomplete' and (row['label'] not in models or models[row['label']]['status']!='passed'):
            raise ValueError('资料失败项没有对应的完整模型')
        if row_status!='exported_pending_engineering_review':continue
        profile=row.get('profile')
        if type(profile) is not int or profile!=expected[row['label']]:raise ValueError('资料回执套用了其他来源轮廓')
        model=models.get(row['label'])
        if not model or model['status']!='passed':raise ValueError('资料成功但对应模型未完整通过')
        part=_claim_file(row['path'],folder,seen)
        if part!=Path(model['path']).resolve(strict=True):raise ValueError('资料模型与逐件模型清单不符')
        directory=Path((row.get('sheet_delivery') or {}).get('directory','')).resolve()
        if str(directory).casefold() in folders:raise ValueError('下料资料目录重复计件')
        folders.add(str(directory).casefold())
        if part.parent!=folder or part.suffix.casefold()!='.sldprt' or Path(row['path']).is_symlink():
            raise ValueError('批量下料模型不在本次输出目录')
        if (row.get('reopen') or {}).get('sheet_parameters_verified') is not True:raise ValueError('批量下料缺少重开参数核对')
        row_policy=resize_metadata(part_resize=resizes_by_label[row['label']]) if row['label'] in resizes_by_label else policy
        validate_delivery_receipt(row.get('sheet_delivery'),part,job['source_sha256'],
            bend_count=row.get('bend_count'),resize=row_policy,source_profile=profile)
        verified.append(str(part))
    return verified


def summarize_batch_delivery(done,job):
    """Compute verified batch counts from manifest evidence rather than CLI event strings."""
    from sheet_desktop_delivery import inspect_delivery_manifest
    validate_batch_delivery_event(done,job)
    rows=done.get('deliveries') or []
    labels=job.get('selected_labels') or []
    models_completed=sum(p['status']!='failed' for p in done['parts'])
    models_failed=sum(p['status']=='failed' for p in done['parts'])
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
