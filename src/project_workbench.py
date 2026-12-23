"""Shared project jobs for desktop UI and serial batch runner. No shell scripts."""
from __future__ import annotations
import csv
import hashlib
import importlib.util
import inspect
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import sys
import time
import uuid
import threading

ROOT = Path(__file__).resolve().parents[1]
MODES = {'sheet','roller','turned','tube'}


def uses_native_session(job):
    """DWG analysis may import/export in SW even without generating a part."""
    return job.get('kind') in {'plate_variant','tube_parametric','roller_turned_parametric'} or job.get('kind') in MODES and (job.get('action') in ('generate', 'batch') or (
        Path(job.get('source', '')).suffix.casefold() == '.dwg' and bool(job.get('sw_exe'))))


def confirm_job(job):
    """Bind review to input bytes and every generation option; return a copy."""
    job = dict(job)
    if job.get('kind')=='tube_parametric':
        from tube_workflow import validate_request
        validate_request(job.get('tube_request'))
    elif job.get('kind')=='roller_turned_parametric':
        from roller_turned_workflow import validate_roller_turned_request
        req=validate_roller_turned_request(job.get('rt_request'))
        job['source_sha256']=req['source_sha256']
    else:
        job['source_sha256'] = hashlib.sha256(Path(job['source']).read_bytes()).hexdigest()
    if job.get('kind')=='sheet' and job.get('action')=='batch' and job.get('sheet_delivery'):
        from batch_sheet_delivery import selected_profile_map
        job['selected_profiles']=selected_profile_map(job)
    job['confirmed'] = True
    job['confirmation_digest'] = confirmation_digest(job)
    return job


def confirmation_digest(job):
    payload = {k:v for k,v in job.items() if k not in {'confirmed','confirmation_digest','name'}}
    return hashlib.sha256(json.dumps(payload,sort_keys=True,allow_nan=False).encode()).hexdigest()


def _accepts_kwarg(fn, name):
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for param in sig.parameters.values():
        if param.kind is inspect.Parameter.VAR_KEYWORD or param.name == name:
            return True
    return False


def bounded_run(command, *, cwd, timeout, on_output_line=None, **kwargs):
    """Bound UI waiting without killing Python or an owned/unknown SW process.

    A timeout leaves the worker running and a persistent recovery marker. All
    subsequent native jobs refuse until the operator resolves the marker.
    """
    folder = Path(cwd)/'runtime'/'project-workers'
    folder.mkdir(parents=True,exist_ok=True)
    token = uuid.uuid4().hex
    stdout_path, stderr_path = folder/(token+'.stdout'),folder/(token+'.stderr')
    marker = folder/'native.pending.json'
    native = '--sw-exe' in command
    if native:
        try:
            # Reserve before launch; concurrent workbenches cannot both start.
            with marker.open('x',encoding='utf-8') as stream:
                json.dump({'state':'launching','command':command},stream)
        except FileExistsError:
            raise RuntimeError('unresolved native worker: inspect runtime/project-workers before continuing')
    with stdout_path.open('x',encoding='utf-8') as out, stderr_path.open('x',encoding='utf-8') as err:
        try:
            from runtime_env_selector import resolve_cli_python, subprocess_hidden_kwargs
            run_cmd = list(command)
            if run_cmd and run_cmd[0] == sys.executable:
                run_cmd[0] = resolve_cli_python(sys.executable)
            process = subprocess.Popen(run_cmd,cwd=cwd,stdout=out,stderr=err,shell=False,**subprocess_hidden_kwargs())
            from app_logging import get_journal
            get_journal().record('worker_started',worker_pid=process.pid,native=native,stdout_file=str(stdout_path),stderr_file=str(stderr_path))
        except Exception:
            if native:
                marker.unlink()
            raise
        if native:
            marker.write_text(json.dumps({'pid':process.pid,'command':command,
                'stdout':str(stdout_path),'stderr':str(stderr_path)}),encoding='utf-8')
        try:
            if callable(on_output_line):
                deadline = time.monotonic() + float(timeout)
                offset = 0
                carry = ''
                def _drain_stderr(*, flush_tail=False):
                    nonlocal offset, carry
                    try:
                        raw = stderr_path.read_bytes()
                    except OSError:
                        return
                    if len(raw) > offset:
                        chunk = raw[offset:].decode('utf-8', errors='replace')
                        offset = len(raw)
                        data = carry + chunk
                        lines = data.splitlines(keepends=True)
                        carry = ''
                        for part in lines:
                            if part.endswith(('\n', '\r')):
                                clean = part.rstrip('\r\n')
                                if clean:
                                    try:on_output_line(clean)
                                    except Exception:pass
                            else:
                                carry = part
                    if flush_tail and carry:
                        clean = carry.rstrip('\r\n')
                        carry = ''
                        if clean:
                            try:on_output_line(clean)
                            except Exception:pass
                while process.poll() is None:
                    _drain_stderr()
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    time.sleep(min(0.12, max(0.01, remaining)))
                _drain_stderr(flush_tail=True)
            else:
                process.wait(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            # Reap only the child process; never terminate it or SolidWorks.
            threading.Thread(target=process.wait,daemon=True).start()
            exc.worker_pid = process.pid
            exc.stdout_path,exc.stderr_path = str(stdout_path),str(stderr_path)
            exc.recovery_marker = str(marker) if native else None
            raise
        else:
            if native:
                marker.unlink()
    return subprocess.CompletedProcess(command,process.returncode,
        stdout_path.read_text(encoding='utf-8',errors='replace'),
        stderr_path.read_text(encoding='utf-8',errors='replace'))


def capabilities():
    return {'project':'SolidWorks AI V2', 'scope':'whole_project',
        'modules':[
            {'id':'unified_release','state':'offline_integrated_pending_native','entry':'work/project.py release'},
            {'id':'engineering_intelligence','state':'offline_implemented_pending_engineering_review','entry':'work/engineering_intelligence.py'},
            {'id':'design_platform','state':'offline_implemented_pending_native','entry':'work/design_platform.py'},
            {'id':'existing_roller_variant','state':'native_adapter_pending_live','entry':'work/roller_variant.py'},
            {'id':'native_part_batch','state':'native_adapter_pending_live','entry':'work/run_reviewed_parts.py'},
            {'id':'geometry_ir','state':'offline_prototype_pending_native','entry':'geometry_ir.cli'},
            {'id':'cad','state':'implemented','entry':'src/cad_analyzer.py'},
            {'id':'sheet','state':'native_implemented_partial_live','entry':'src/sw_tool_cli.py --mode sheet'},
            {'id':'roller','state':'native_implemented_pending_live','entry':'src/sw_tool_cli.py --mode roller'},
            {'id':'turned','state':'native_implemented_pending_live','entry':'src/sw_tool_cli.py --mode turned'},
            {'id':'tube','state':'native_implemented_pending_live','entry':'src/sw_tool_cli.py --mode tube'},
            {'id':'parametric','state':'offline_implemented_pending_mapping','entry':'src.a01_parametric.cli'},
            {'id':'function_parametric','state':'integrated_pending_native_validation','entry':'work/parametric.py'},
            {'id':'ai_model_api','state':'integrated_pending_user_connection','entry':'app.py > API settings'},
            {'id':'ql5050px','state':'offline_implemented_pending_mapping','entry':'work/project.py ql'},
            {'id':'ql_assembly_bom_drawing','state':'offline_implemented_pending_native','entry':'ql5050px.workflow'},
            {'id':'assembly_mates_motion','state':'scaffold_pending_native','entry':'src/a01_next/mate_check.py'},
            {'id':'native_assembly_acceptance','state':'native_implemented_pending_engineering_review','entry':'work/project.py assembly-audit'},
            {'id':'native_engineering_drawings','state':'scaffold_pending_native','entry':'src/a01_next/drawing_export.py'},
            {'id':'batch_drawing_export','state':'native_implemented_pending_engineering_review','entry':'work/project.py batch-drawings'},
            {'id':'five_sheet_drawing','state':'native_implemented_pending_engineering_review','entry':'work/project.py five-sheets'},
            {'id':'assembly_laser_export','state':'native_implemented_pending_engineering_review','entry':'work/project.py export-laser-dxf'},
            {'id':'excel_summary_export','state':'offline_implemented_pending_engineering_review','entry':'work/project.py export-excel'},
            {'id':'batch_custom_properties','state':'native_implemented_pending_engineering_review','entry':'work/project.py batch-props'},
            {'id':'drawing_visual_review','state':'offline_implemented_pending_engineering_review','entry':'work/project.py visual-review'},
            {'id':'sw_mcp_server','state':'offline_implemented_pending_engineering_review','entry':'work/project.py mcp-server'},
            {'id':'full_delivery_pipeline','state':'native_implemented_pending_engineering_review','entry':'src/full_delivery_pipeline.py'},
            {'id':'desktop','state':'implemented_pending_desktop_test','entry':'app.py'},
        ], 'mechanical_acceptance':'unverified','pending_original_feature_contracts':0,'separately_tested_original_feature_contracts':36}


def _default_pid_alive(pid: int) -> bool:
    if type(pid) is not int or pid <= 0:
        return False
    if sys.platform == 'win32':
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return False
            try:
                exit_code = ctypes.c_ulong()
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == STILL_ACTIVE
                return False
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            pass
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def inspect_native_pending_marker(root=ROOT, *, process_alive_fn=None) -> dict:
    """T-SES-03.B1：只读检查 runtime/project-workers/native.pending.json 及对应后台进程是否仍在运行。"""
    marker = Path(root) / 'runtime' / 'project-workers' / 'native.pending.json'
    if not marker.exists():
        return {'present': False, 'worker_alive': False, 'marker_path': str(marker), 'pid': None, 'data': None}
    probe = process_alive_fn or _default_pid_alive
    try:
        data = json.loads(marker.read_text(encoding='utf-8'))
    except Exception as exc:
        return {'present': True, 'worker_alive': False, 'marker_path': str(marker), 'pid': None, 'parse_error': str(exc), 'data': None}
    pid = data.get('pid') if isinstance(data, dict) else None
    alive = bool(probe(pid)) if isinstance(pid, int) else False
    return {
        'present': True,
        'worker_alive': alive,
        'marker_path': str(marker),
        'pid': pid,
        'state': data.get('state') if isinstance(data, dict) else None,
        'data': data,
    }


def resolve_native_pending_marker(reviewer_note: str, *, root=ROOT, process_alive_fn=None) -> dict:
    """T-SES-03.B1：仅当旧后台进程已退出且人工填写复核说明后，归档并解除超时恢复标记；绝不强杀进程，绝不自动启动未确认任务。"""
    note = str(reviewer_note or '').strip()
    if not note:
        raise ValueError('请填写人工核实说明（确认旧 SolidWorks 后台任务已结束且无未保存冲突）')
    info = inspect_native_pending_marker(root, process_alive_fn=process_alive_fn)
    if not info['present']:
        return {'status': 'already_clear', 'marker_path': info['marker_path'], 'auto_executed': False}
    if info['worker_alive']:
        raise RuntimeError(
            f"旧后台进程 PID {info['pid']} 仍在运行，禁止重发新任务或清除恢复标记；请等待其自然结束。"
        )
    marker = Path(info['marker_path'])
    archive = marker.parent / f"native.recovered-{int(time.time())}-{uuid.uuid4().hex[:8]}.json"
    receipt = {
        'recovered_at_epoch': time.time(),
        'reviewer_note': note,
        'previous_pid': info['pid'],
        'previous_marker': info['data'],
        'auto_executed': False,
    }
    archive.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    marker.unlink()
    from app_logging import get_journal
    get_journal().record('native_worker_recovered', archive_path=str(archive), previous_pid=info['pid'], reviewer_note=note)
    return {'status': 'recovered', 'archive_path': str(archive), 'previous_pid': info['pid'], 'auto_executed': False}


def discover_installed_solidworks() -> list[str]:
    """只读探测常见安装盘符下的 SLDWORKS.exe，不启动 COM。"""
    found = []
    seen = set()
    for drive in ('C:', 'D:', 'E:', 'F:'):
        for sub in (
            'Program Files/SOLIDWORKS Corp/SOLIDWORKS/SLDWORKS.exe',
            'SOLIDWORKS Corp/SOLIDWORKS/SLDWORKS.exe',
        ):
            cand = Path(f'{drive}/{sub}')
            if cand.is_file():
                resolved = str(cand.resolve())
                if resolved.casefold() not in seen:
                    seen.add(resolved.casefold())
                    found.append(resolved)
    return found


def preflight_environment_diagnostics(root=ROOT, *, sw_exe='', output_dir='') -> dict:
    """UX 6：启动/执行前诊断依赖、SLDWORKS.exe、转换器、图框与BOM模板、Magpie及输出权限（只读不启动CAD）。"""
    import shutil
    base_doc = doctor()
    discovered_sw = discover_installed_solidworks()
    chosen_sw = str(sw_exe or '').strip() or (discovered_sw[0] if discovered_sw else '')
    from capability_registry import installed_file_version
    sw_info = installed_file_version(chosen_sw) if chosen_sw else {'path': None, 'version': None, 'reason': '未配置且未在常见路径发现 SLDWORKS.exe'}
    templates_info = {'ready': False, 'templates': {}, 'bom_template': None, 'reason': '需先定位 SLDWORKS.exe'}
    if sw_info.get('version'):
        try:
            from drawing_setup import detect_drawing_resources
            tpls, bom_tpl = detect_drawing_resources(chosen_sw, sheets=('A2', 'A3'))
            templates_info = {'ready': True, 'templates': tpls, 'bom_template': bom_tpl, 'reason': None}
        except Exception as exc:
            templates_info = {'ready': False, 'templates': {}, 'bom_template': None, 'reason': str(exc)}
    dwg2dxf_bin = shutil.which('dwg2dxf')
    magpie_info = {'configured': False, 'model': None, 'reason': None}
    try:
        from ai_assistant.magpie import load_magpie_config
        cfg = load_magpie_config()
        magpie_info = {'configured': True, 'model': cfg.model, 'base_url': cfg.normalized_base(), 'reason': None}
    except Exception as exc:
        magpie_info = {'configured': False, 'model': None, 'reason': f'未检测到本机 Magpie 配置（可使用本地审核或手动配置 API）：{exc}'}
    target_dir = Path(output_dir).expanduser().resolve() if str(output_dir or '').strip() else (Path(root) / 'runtime')
    probe_dir = target_dir if target_dir.is_dir() else target_dir.parent
    writable = bool(probe_dir.is_dir() and os.access(probe_dir, os.W_OK))
    pending_marker = inspect_native_pending_marker(root)
    return {
        'doctor': base_doc,
        'discovered_solidworks': discovered_sw,
        'solidworks': sw_info,
        'dwg_converter': {
            'dwg2dxf_path': dwg2dxf_bin,
            'sw_dwg_import_available': bool(sw_info.get('version')),
        },
        'templates': templates_info,
        'magpie': magpie_info,
        'output_permission': {'checked_dir': str(probe_dir), 'writable': writable},
        'pending_native_worker': pending_marker,
    }


def doctor():
    def available(name):
        try:
            return importlib.util.find_spec(name) is not None
        except (ValueError,ModuleNotFoundError):
            return False
    return {'platform':platform.system(),'python':platform.python_version(),
        'python_executable':sys.executable,'ezdxf_available':available('ezdxf'),
        'tkinter_available':available('tkinter'),
        'pywin32_available':available('pythoncom'),
        'pillow_available':available('PIL'),
        'matplotlib_available':available('matplotlib'),
        'openpyxl_available':available('openpyxl'),
        'single_python_unified':all(available(m) for m in ('ezdxf','tkinter','PIL','matplotlib','openpyxl')) and (sys.platform!='win32' or available('pythoncom')),
        'sw_started':False,'cad_executed':False,'desktop_display_tested':False,
        'note':'Import availability is not SolidWorks installation or ownership proof.'}


def number(value, name):
    if type(value) not in (float,int) or not math.isfinite(value) or value <= 0:
        raise ValueError(name+' must be finite positive numeric')
    return str(value)


def build_command(job: dict, *, root=ROOT):
    kind = job.get('kind')
    if kind == 'tube_parametric':
        from tube_workflow import validate_request
        request=validate_request(job.get('tube_request'))
        if job.get('confirmed') is not True or job.get('confirmation_digest')!=confirmation_digest(job):
            raise ValueError('请审核并确认当前方管参数任务')
        executable=Path(job.get('sw_exe','')).expanduser().resolve()
        if not executable.is_file() or executable.name.casefold()!='sldworks.exe':raise ValueError('请选择已安装的SLDWORKS.exe')
        output=Path(job['output']).expanduser().resolve()
        if output.exists():raise ValueError('方管输出目录必须是新目录')
        payload=json.dumps(request,ensure_ascii=False,allow_nan=False)
        if len(payload)>10000:raise ValueError('方管审核记录过大')
        return [sys.executable,'-X','utf8',str(Path(root)/'work/tube_parametric.py'),
                '--request-json',payload,'--live','--sw-exe',str(executable),'--out',str(output)]
    if kind == 'roller_turned_parametric':
        from roller_turned_workflow import validate_roller_turned_request
        request=validate_roller_turned_request(job.get('rt_request'))
        if job.get('confirmed') is not True or job.get('confirmation_digest')!=confirmation_digest(job):
            raise ValueError('请审核并确认当前滚筒/车件改型任务')
        executable=Path(job.get('sw_exe','')).expanduser().resolve()
        if not executable.is_file() or executable.name.casefold()!='sldworks.exe':raise ValueError('请选择已安装的SLDWORKS.exe')
        output=Path(job['output']).expanduser().resolve()
        if output.exists():raise ValueError('改型输出目录必须是新目录')
        payload=json.dumps(request,ensure_ascii=False,allow_nan=False)
        if len(payload)>10000:raise ValueError('滚筒/车件改型审核记录过大')
        return [sys.executable,'-X','utf8',str(Path(root)/'work/roller_turned_parametric.py'),
                '--request-json',payload,'--live','--sw-exe',str(executable),'--out',str(output)]
    if kind == 'plate_variant':
        from sheet_metal_pipeline import code_hash
        source=Path(job['source']).expanduser().resolve()
        request=job.get('plate_request')
        if not source.is_file() or source.suffix.lower()!='.dxf':raise ValueError('平板改型请选择已有DXF图纸')
        if not isinstance(request,dict) or request.get('source_sha256')!=hashlib.sha256(source.read_bytes()).hexdigest():
            raise ValueError('图纸已变化，请重新预览平板改型')
        if request.get('source_plan',{}).get('code_sha256')!=code_hash():raise ValueError('建模代码已更新，请重新预览')
        if job.get('confirmed') is not True or job.get('confirmation_digest')!=confirmation_digest(job):
            raise ValueError('请审核并确认当前平板改型任务')
        executable=Path(job.get('sw_exe','')).expanduser().resolve()
        if not executable.is_file() or executable.name.casefold()!='sldworks.exe':raise ValueError('请选择已安装的SLDWORKS.exe')
        output=Path(job['output']).expanduser().resolve()
        if output.exists():raise ValueError('平板改型输出目录必须是新目录')
        text=json.dumps(request,ensure_ascii=False,allow_nan=False)
        if len(text)>10000:raise ValueError('预览记录过大，不能提交桌面改型队列')
        width,height=request['target_size_mm']
        cmd=[sys.executable,'-X','utf8',str(Path(root)/'work/resize_plate.py'),str(source),
             '--profile',str(request['profile_index']+1),'--thickness',number(request['thickness_mm'],'thickness'),
             '--width',number(width,'width'),'--height',number(height,'height'),'--policy',request['policy'],
             '--reviewed-request-json',text,'--live','--sw-exe',str(executable),'--out',str(output)]
        if request.get('units_confirmed') is True:cmd.append('--confirm-unitless-mm')
        return cmd
    if kind == 'unified':
        config=Path(job['config']).expanduser().resolve()
        if not config.is_file() or config.suffix.lower()!='.json':raise ValueError('unified configuration requires JSON file')
        output=Path(job['output_dir']).expanduser().resolve()
        if output.exists():raise ValueError('unified output directory must be new')
        return [sys.executable,'-X','utf8',str(Path(root)/'work/project.py'),'release',str(config),'--out',str(output)]
    if kind == 'ql5050px' or (kind == 'parametric' and job.get('machine') == 'QL-5050PX'):
        from ql5050px.workflow import ACTIONS
        action = job.get('action','plan')
        if action not in ACTIONS:
            raise ValueError('QL action must be plan/assembly/bom/drawing/pipeline')
        cmd = [sys.executable,'-X','utf8',str(Path(root)/'work/ql5050px.py'),'--action',action]
        if job.get('config'):
            if 'request' in job:
                raise ValueError('choose QL config file or request, not both')
            config = Path(job['config']).expanduser().resolve()
            if not config.is_file() or config.suffix.lower()!='.json':
                raise ValueError('QL configuration must be an existing JSON file')
            cmd.extend(['--config',str(config)])
        else:
            request = job.get('request',{})
            if kind=='parametric':
                request = {'machine':'QL-5050PX','envelope':{k:float(number(job.get(k),k)) for k in ('length','width','height')}}
            if not isinstance(request,dict):
                raise ValueError('QL request must be an object')
            cmd.extend(['--request-json',json.dumps(request,ensure_ascii=False,allow_nan=False)])
        if job.get('output_dir'):
            output = Path(job['output_dir']).expanduser().resolve()
            if output.exists() and not (action=='pipeline' and job.get('resume') is True):
                raise ValueError('QL output directory already exists')
            cmd.extend(['--output-dir',str(output)])
        elif action in {'pipeline','machine_package','production_package'}:
            raise ValueError('QL pipeline/machine_package/production_package requires output_dir')
        if job.get('resume'):
            if action!='pipeline':
                raise ValueError('QL resume requires pipeline action')
            cmd.append('--resume')
        return cmd
    if kind == 'parametric':
        if job.get('machine') != 'GT-ZX':
            raise ValueError('legacy parametric planner requires machine=GT-ZX; QL-5050PX uses the separate QL pipeline (PR #7)')
        cmd = [sys.executable,'-X','utf8','-m','src.a01_parametric.cli']
        for key in ('length','width','height'):
            cmd.extend(['--'+key,number(job.get(key),key)])
        return cmd  # Parameter planning only; never silently run a live assembly.
    if kind not in MODES:
        raise ValueError('unknown job kind')
    action = job.get('action','analyze')
    if action not in {'analyze','plan','generate','batch'}:
        raise ValueError('unknown action')
    source = Path(job['source']).expanduser().resolve()
    if not source.is_file() or source.suffix.casefold() not in {'.dwg','.dxf'}:
        raise ValueError('source must be an existing DWG/DXF file')
    cmd = [sys.executable,'-X','utf8',str(Path(root)/'src/sw_tool_cli.py'),
           '--mode',kind,'--input',str(source)]
    if job.get('line_role_review'):
        if kind!='sheet' or action not in {'plan','generate'} or 'uniform_scale' in job:
            raise ValueError('逐线审核仅用于未缩放的单件钣金计划或生成')
        from line_role_review import load_line_role_review
        from sheet_metal_pipeline import code_hash
        review_path=Path(job['line_role_review']).expanduser().resolve(strict=True)
        expected=job.get('line_role_review_file_sha256')
        if not expected:raise ValueError('逐线审核缺少文件哈希绑定')
        review=load_line_role_review(review_path,expected_file_sha256=expected)
        if type(job.get('profile')) is not int or job['profile']<1:raise ValueError('逐线审核需要有效的单件外轮廓编号')
        if review.get('source_sha256')!=hashlib.sha256(source.read_bytes()).hexdigest() or review.get('profile_index')!=job['profile']-1 or review.get('code_sha256')!=code_hash():
            raise ValueError('逐线审核与当前图纸、轮廓或建模代码不一致，请重新核对')
        if action=='generate':
            if review.get('confirmed') is not True:raise ValueError('逐线审核仍是草稿，不能原生生成')
            if any(line.get('role')=='reverse_bend' for line in review.get('lines',[])):
                raise ValueError('反刀折弯方向基准尚未实机验证，本次记录不能直接原生生成')
        cmd.extend(['--line-role-review',str(review_path),'--line-role-review-sha256',expected])
    if job.get('flat_only') and (kind!='sheet' or action=='batch'):
        raise ValueError('flat-only applies to a single sheet contour')
    if job.get('batch_line_reviews') is not None and (kind!='sheet' or action!='batch'):
        raise ValueError('逐件审核清单仅用于钣金批量任务')
    if action == 'batch':
        # 一键批量导出：串行导出整张图的全部钣金外轮廓到新目录。
        if kind != 'sheet':
            raise ValueError('batch action only supports sheet kind')
        if job.get('batch_line_reviews') is not None:
            if not job.get('selected_labels'):raise ValueError('逐件审核需要明确的批量选择清单')
            from batch_line_reviews import read_batch_review_bindings
            read_batch_review_bindings(source,job['batch_line_reviews'])
            for entry in job['batch_line_reviews']:
                cmd.extend(['--batch-line-review',json.dumps(entry,ensure_ascii=False,separators=(',',':'))])
        if job.get('confirmed') is not True:
            raise ValueError('review identified geometry and parameters before native batch export')
        if (not job.get('source_sha256') or
                hashlib.sha256(source.read_bytes()).hexdigest() != job['source_sha256'] or
                job.get('confirmation_digest') != confirmation_digest(job)):
            raise ValueError('source or options changed since review; confirm the current job again')
        executable = Path(job.get('sw_exe','')).expanduser().resolve()
        if not executable.is_file() or executable.name.casefold() != 'sldworks.exe':
            raise ValueError('native batch export requires installed SLDWORKS.exe')
        out_dir = job.get('output_dir')
        if not out_dir:
            raise ValueError('batch export requires output_dir')
        out_path = Path(out_dir).expanduser().resolve()
        if out_path.exists() and any(out_path.iterdir()):
            raise ValueError('batch output directory already exists and is not empty')
        cmd.extend(['--batch','--batch-out-dir',str(out_path),
                    '--sw-exe',str(executable)])
        if 'selected_labels' in job:
            labels=job['selected_labels']
            if not isinstance(labels,(list,tuple)) or not labels or any(not isinstance(v,str) or not v.strip() for v in labels) or len(set(labels))!=len(labels):
                raise ValueError('batch selection must contain unique nonempty labels')
            for label in labels:cmd.extend(['--batch-label',label])
            cmd.extend(['--batch-source-sha256',job['source_sha256']])
        if job.get('part_resizes') is not None:
            if not job.get('selected_labels'):
                raise ValueError('逐件改尺寸需要明确的批量选择清单')
            from batch_sheet_delivery import selected_profile_map
            from sheet_part_resize import normalize_part_resizes
            profiles = selected_profile_map(job)
            norm_resizes = normalize_part_resizes(job['part_resizes'], selected_profiles=profiles)
            if norm_resizes != job['part_resizes']:
                raise ValueError('逐件改尺寸参数与确认清单不一致')
            for spec in norm_resizes:
                cmd.extend(['--batch-part-resize', json.dumps(spec, ensure_ascii=False, separators=(',', ':'))])
        if job.get('part_thickness_overrides') is not None:
            if not job.get('selected_labels'):
                raise ValueError('逐件板厚指定需要明确的批量选择清单')
            overrides = job['part_thickness_overrides']
            selected_set = set(job['selected_labels'])
            if not isinstance(overrides, dict) or any(k not in selected_set for k in overrides):
                raise ValueError('逐件板厚指定包含未选中的零件')
            for k in sorted(overrides):
                v = overrides[k]
                if type(v) not in (int, float) or not math.isfinite(float(v)) or float(v) <= 0:
                    raise ValueError(f'{k} 的指定板厚无效')
                cmd.extend(['--batch-part-thickness', json.dumps({'label': k, 'thickness_mm': float(v)}, ensure_ascii=False, separators=(',', ':'))])
        norm_bend_overrides = None
        if job.get('part_bend_overrides') is not None:
            if not job.get('selected_labels'):
                raise ValueError('逐件折弯覆写需要明确的批量选择清单')
            from batch_export import normalize_part_bend_overrides
            norm_bend_overrides = normalize_part_bend_overrides(
                job['part_bend_overrides'],
                selected_labels=job['selected_labels'],
            )
            if norm_bend_overrides:
                payload = json.dumps(
                    norm_bend_overrides,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(',', ':'),
                    allow_nan=False,
                )
                if len(payload) > 30000:
                    raise ValueError('逐件折弯覆写参数过大')
                cmd.extend(['--part-bend-overrides-json', payload])
        if job.get('include_text_frame_labels') is not None:
            if not job.get('selected_labels'):
                raise ValueError('文字框转零件确认需要明确的批量选择清单')
            inc_frames = job['include_text_frame_labels']
            if (
                not isinstance(inc_frames, (list, tuple))
                or any(not isinstance(v, str) or not v.strip() for v in inc_frames)
                or len(set(inc_frames)) != len(inc_frames)
            ):
                raise ValueError('允许转为零件的文字框清单必须是非空且唯一的编号列表')
            selected_set = set(job['selected_labels'])
            if set(inc_frames) - selected_set:
                raise ValueError('允许转为零件的文字框清单包含未选中的零件')
            for lbl in inc_frames:
                cmd.extend(['--batch-include-text-frame', lbl])
        if job.get('factory_bend_table_sha256') is not None:
            from factory_bend_rules import shop_bend_table_sha256
            expected=job['factory_bend_table_sha256']
            if expected!=shop_bend_table_sha256():raise ValueError('factory bend table changed; confirm batch again')
            cmd.extend(['--batch-factory-table-sha256',expected])
        for key in ('thickness','radius','angle'):
            cmd.extend(['--'+key,number(job.get(key),key)])
        batch_mode = job.get('bend_mode')
        if batch_mode is not None and batch_mode not in {'factory_table', 'k_factor', 'bend_deduction', 'bend_allowance'}:
            raise ValueError(f'无效的批量折弯模式：{batch_mode!r}')
        batch_k = job.get('k_factor')
        batch_bd = job.get('bend_deduction_mm')
        batch_ba = job.get('bend_allowance_mm')
        supplied_bend = [name for name, val in (('k_factor', batch_k), ('bend_deduction', batch_bd), ('bend_allowance', batch_ba)) if val is not None]
        if len(supplied_bend) > 1:
            raise ValueError('批量折弯参数 K / BD / BA 不可同时指定')
        if batch_mode == 'factory_table' and supplied_bend:
            raise ValueError('本厂扣除表模式不能同时指定显式 K / BD / BA')
        if batch_mode in {'k_factor', 'bend_deduction', 'bend_allowance'} and supplied_bend != [batch_mode]:
            raise ValueError(f'批量折弯模式 {batch_mode} 与传入参数不匹配')
        if batch_k is not None:
            if type(batch_k) not in (int, float) or not math.isfinite(batch_k) or not 0 <= batch_k <= 1:
                raise ValueError('explicit K factor from 0 to 1 required')
            cmd.extend(['--k-factor', str(batch_k)])
        elif batch_bd is not None:
            if type(batch_bd) not in (int, float) or not math.isfinite(batch_bd) or batch_bd < 0:
                raise ValueError('explicit nonnegative bend deduction required')
            cmd.extend(['--bend-deduction', str(batch_bd)])
        elif batch_ba is not None:
            if type(batch_ba) not in (int, float) or not math.isfinite(batch_ba) or batch_ba <= 0:
                raise ValueError('explicit positive bend allowance required')
            cmd.extend(['--bend-allowance', str(batch_ba)])
        if job.get('flip') is True:
            cmd.append('--flip')
        if job.get('sheet_delivery'):
            if job['sheet_delivery'] is not True or not job.get('selected_labels'):
                raise ValueError('批量下料资料需要明确选择清单')
            if (
                batch_k is not None
                or batch_ba is not None
                or any(v.get('mode') != 'bend_deduction' for v in (norm_bend_overrides or {}).values())
            ):
                raise ValueError('批量下料资料要求本厂BD表，不支持K或BA模式')
            from batch_sheet_delivery import selected_profile_map
            selected_profile_map(job,require_binding=True)
            cmd.extend(['--sheet-delivery','--verify-reopen'])
        return cmd
    if action == 'analyze':
        cmd.append('--analyze-only')
    elif action == 'plan':
        cmd.append('--plan-only')
    else:
        if job.get('confirmed') is not True:
            raise ValueError('review identified geometry and parameters before native generation')
        if (not job.get('source_sha256') or
                hashlib.sha256(source.read_bytes()).hexdigest() != job['source_sha256'] or
                job.get('confirmation_digest') != confirmation_digest(job)):
            raise ValueError('source or options changed since review; confirm the current job again')
        executable = Path(job.get('sw_exe','')).expanduser().resolve()
        if not executable.is_file() or executable.name.casefold() != 'sldworks.exe':
            raise ValueError('native generation requires installed SLDWORKS.exe')
        output = Path(job['output']).expanduser().resolve()
        if output == source or output.exists() or output.suffix.casefold() != '.sldprt':
            raise ValueError('output must be a new .SLDPRT path, distinct from source')
        cmd.extend(['--out',str(output),'--sw-exe',str(executable),'--verify-reopen'])
    if job.get('sheet_delivery'):
        if job.get('sheet_delivery') is not True or kind!='sheet' or action!='generate':raise ValueError('下料资料只支持单件钣金原生生成')
        from sheet_desktop_delivery import delivery_directory,delivery_rule,resize_metadata
        delivery_rule(job.get('thickness'),job.get('radius'),job.get('angle'),flat_only=job.get('flat_only',False),
            k_factor=job.get('k_factor'),deduction=job.get('bend_deduction_mm'),reverse=bool(job.get('flip')))
        if delivery_directory(job['output']).exists():raise ValueError('下料资料目录已存在，请选择新的模型输出路径')
        resize_metadata(job.get('uniform_scale'),job.get('preserve_circle_holes',False))
        cmd.append('--sheet-delivery')
    if job.get('part_delivery'):
        if job.get('part_delivery') is not True or kind not in {'roller','turned','tube'} or action!='generate':
            raise ValueError('单件零件资料包仅支持滚筒/车件/方管原生生成')
        from square_tube_part import part_delivery_directory
        if part_delivery_directory(job['output']).exists():
            raise ValueError('单件零件资料目录已存在，请选择新的模型输出路径')
        cmd.append('--part-delivery')
    if action in {'analyze','plan'} and source.suffix.casefold() == '.dwg' and job.get('sw_exe'):
        executable = Path(job['sw_exe']).expanduser().resolve()
        if not executable.is_file() or executable.name.casefold() != 'sldworks.exe':
            raise ValueError('DWG conversion requires an installed SLDWORKS.exe, or clear the path to use LibreDWG/DXF')
        cmd.extend(['--sw-exe',str(executable)])
    if kind == 'sheet' and action != 'analyze':
        flat_only=job.get('flat_only',False)
        if type(flat_only) is not bool:raise ValueError('flat_only must be boolean')
        for key in (('thickness',) if flat_only else ('thickness','radius','angle')):
            cmd.extend(['--'+key,number(job.get(key),key)])
        if flat_only:
            cmd.append('--flat-only')
            if job.get('flip'):raise ValueError('flat-only plate cannot specify a bend direction')
        else:
            k = job.get('k_factor')
            bd=job.get('bend_deduction_mm')
            ba=job.get('bend_allowance_mm')
            if sum(v is not None for v in (k, bd, ba)) > 1:
                raise ValueError('explicit deduction, bend allowance, or K required, not multiple')
            if bd is not None:
                if type(bd) not in (int,float) or not math.isfinite(bd) or bd<0:raise ValueError('explicit nonnegative deduction or K required, not both')
                if job.get('factory_bend_selection'):
                    from factory_bend_rules import shop_bend_spec
                    spec,current=shop_bend_spec(job['thickness'],job['radius'],job['angle'],reverse=bool(job.get('flip')))
                    if current!=job['factory_bend_selection'] or spec.bend_deduction_mm!=bd:raise ValueError('factory table changed since task review')
                cmd.extend(['--bend-deduction',str(bd)])
            elif ba is not None:
                if type(ba) not in (int,float) or not math.isfinite(ba) or ba<=0:raise ValueError('explicit positive bend allowance required')
                cmd.extend(['--bend-allowance',str(ba)])
            elif type(k) not in (int,float) or not math.isfinite(k) or not 0 <= k <= 1:
                raise ValueError('explicit K factor from 0 to 1 required')
            else:cmd.extend(['--k-factor',str(k)])
        if type(job.get('profile')) is not int or job['profile'] < 1:
            raise ValueError('sheet profile is one-based, positive integer')
        cmd.extend(['--profile',str(job['profile'])])
        if 'uniform_scale' in job:
            factor=job['uniform_scale']
            if type(factor) not in (int,float) or not math.isfinite(factor) or factor<=0:
                raise ValueError('等比例缩放倍数必须大于零')
            cmd.extend(['--uniform-scale',str(factor)])
        if job.get('preserve_circle_holes') is True:
            if 'uniform_scale' not in job:raise ValueError('保持孔径需要填写缩放倍数')
            cmd.append('--preserve-circle-holes')
        if job.get('flip') is True:
            cmd.append('--flip')
    if kind == 'roller' and job.get('allow_inferred') is True:
        cmd.append('--allow-inferred')
    if kind in {'roller','turned','tube'}:
        variant = job.get('variant',0)
        if type(variant) is not int or variant < 0:
            raise ValueError('variant is a nonnegative zero-based integer')
        cmd.extend(['--variant',str(variant)])
        if 'configuration' in job and job['configuration'] is not None:
            cfg = job['configuration']
            if not isinstance(cfg, str) or not cfg.strip():
                raise ValueError('configuration must be a non-empty string')
            cmd.extend(['--configuration', cfg.strip()])
        if 'expected_configuration' in job and job['expected_configuration'] is not None:
            ecfg = job['expected_configuration']
            if not isinstance(ecfg, str) or not ecfg.strip():
                raise ValueError('expected_configuration must be a non-empty string')
            cmd.extend(['--expected-configuration', ecfg.strip()])
    return cmd


def execute_job(job, *, root=ROOT, runner=bounded_run, on_worker_progress=None):
    from app_logging import get_journal
    journal=get_journal();job_id=uuid.uuid4().hex[:16];journal.record('job_started',job_id=job_id,job=job)
    started = time.monotonic()
    base = {'name':job.get('name',job.get('kind','job')),'kind':job.get('kind'),
            'mechanical_acceptance':'unverified','cad_verified':False}
    try:
        command = build_command(job,root=root)
        native = uses_native_session(job)
        if native and sys.platform != 'win32':
            raise RuntimeError('native SolidWorks conversion/generation requires Windows; use DXF or LibreDWG on cloud')
        # No shell interpolation, environment dump or automatic native-process kill.
        timeout = job.get('timeout_seconds',600)
        number(timeout,'timeout_seconds')
        run_kwargs = dict(cwd=root,capture_output=True,text=True,encoding='utf-8',errors='replace',shell=False,timeout=timeout)
        if callable(on_worker_progress) and _accepts_kwarg(runner, 'on_output_line'):
            from cad_live_progress import LiveProgressTracker
            total_hint = len(job.get('selected_labels') or ()) if job.get('action') == 'batch' else 1
            tracker = LiveProgressTracker(total_parts=total_hint)
            def _handle_line(line):
                ev = tracker.feed_line(line)
                if ev is not None:
                    try:on_worker_progress(ev)
                    except Exception:pass
            run_kwargs['on_output_line'] = _handle_line
        completed = runner(command,**run_kwargs)
        events, raw = [], []
        for line in completed.stdout.splitlines():
            try:
                event = json.loads(line)
                if isinstance(event,dict):
                    events.append(event)
                else:
                    raw.append(line)
            except ValueError:
                raw.append(line)
        if job.get('kind') == 'parametric' and not events:
            try:
                payload = json.loads(completed.stdout)
                if isinstance(payload,dict) and isinstance(payload.get('plan'),dict):
                    events.append({'event':'plan','kind':'parametric','plan':payload['plan'],'cad_executed':False})
            except ValueError:
                pass
        if job.get('kind') == 'unified':
            try:
                payload=json.loads(completed.stdout)
                if isinstance(payload,dict) and payload.get('schema_version')==1 and 'stages' in payload:
                    events=[dict(payload,event='plan',kind='unified')];raw=[]
            except ValueError:pass
        if job.get('kind')=='plate_variant':
            payload=json.loads(completed.stdout)
            if not isinstance(payload,dict):raise ValueError('平板改型未返回结果记录')
            events=[dict(payload,event='done',kind='plate_variant')];raw=[]
        errors = [e for e in events if e.get('event') == 'error']
        done = next((e for e in reversed(events) if e.get('event') in {'done','plan','analysis'}),None)
        if completed.returncode not in (0,3) or errors:
            status = 'failed'
        elif done is not None and done.get('kind')=='unified':
            status = 'failed' if done.get('status')=='failed' else 'review_required'
        elif done is not None and done.get('kind')=='ql5050px':
            status = 'pending_mapping' if done.get('status')=='pending_mapping' else 'review_required'
        elif job.get('kind') == 'parametric' and done is not None:
            status = 'review_required' if completed.returncode == 3 else 'planned'
        elif done is None:
            status = 'failed'  # No success from rc=0 alone.
        elif done.get('event') == 'analysis':
            status = 'analyzed'
        elif done.get('event') == 'plan':
            status = 'review_required' if completed.returncode == 3 else 'planned'
        elif done.get('status') == 'degraded' or completed.returncode == 3:
            status = 'review_required'
        else:
            status = 'generated_unverified'
            if (done.get('reopen') or {}).get('status') == 'reopen_geometry_verified':
                status = 'reopen_geometry_verified'
            elif job.get('kind')=='sheet' and done.get('kind')=='sheet' and (done.get('reopen') or {}).get('sheet_parameters_verified') is True:
                from sheet_metal_pipeline import validate_native
                count=done.get('bend_count')
                if type(count) is not int or not 0<=count<=4096:raise ValueError('invalid sheet bend count in reopen receipt')
                deduction=job.get('bend_deduction_mm')
                allowance_val=job.get('bend_allowance_mm')
                mode_name='bend_deduction' if deduction is not None else ('bend_allowance' if allowance_val is not None else 'k_factor')
                expected={'bend_indices':list(range(count)),
                    'parameters':{'thickness_mm':job.get('thickness'),'radius_mm':job.get('radius'),
                        'angle_degrees':job.get('angle'),'k_factor':job.get('k_factor'),
                        'bend_deduction_mm':deduction,'bend_allowance_mm':allowance_val},
                    'bend_allowance':{'spec':{'mode':mode_name}}}
                validate_native(expected,(done.get('reopen') or {}).get('sheet_native') or {})
                status='reopen_sheet_parameters_verified'
            elif (done.get('reopen') or {}).get('status') in {'reopen_dimensions_verified','reopened_rebuilt'}:
                status = done['reopen']['status']
        result = {**base,'status':status,'returncode':completed.returncode,'events':events,
                  'stderr':completed.stderr,'non_json_output':raw,'command':command,
                  'elapsed_seconds':round(time.monotonic()-started,3)}
        if job.get('kind') == 'sheet' and job.get('action') == 'batch' and done and done.get('kind') == 'sheet_batch':
            if job.get('confirmation_digest'):
                result['sheet_batch_digest'] = job['confirmation_digest']
            if ((done.get('accounting') or {}).get('session_disconnected') is True or
                    any(part.get('session_disconnected') is True for part in done.get('deliveries') or ())):
                result['native_session_disconnected'] = True
        if status=='reopen_sheet_parameters_verified':result['native_parameters_verified']=True
        if job.get('action')=='batch' and job.get('sheet_delivery') and status!='failed':
            from batch_sheet_delivery import summarize_batch_delivery
            result.update(output_dir=str(Path(job['output_dir']).resolve()),**summarize_batch_delivery(done,job))
            if not result['batch_delivery_verified']:result['status']=status='review_required'
        elif job.get('action')=='batch' and status!='failed' and done.get('kind')=='sheet_batch':
            folder=Path(job['output_dir']).resolve()
            models=[]
            for part in done.get('parts',[]):
                if part.get('status') not in {'passed','degraded'} or not part.get('path'):
                    continue
                model=Path(part['path']).resolve()
                if model.parent==folder and model.suffix.lower()=='.sldprt' and model.is_file() and model.stat().st_size:
                    models.append(str(model))
            reported_ok=done.get('ok',0)
            if reported_ok and not models:
                raise RuntimeError('报告已生成模型，但找不到可打开的零件文件')
            if reported_ok > len(models):result['status']=status='review_required'
            result.update(batch_model_paths=models,
                          batch_selected_parts=len(done.get('selected_labels',[])),
                          batch_excluded_parts=len(done.get('excluded_labels',[])))
            if models:result['output_dir']=str(folder)
        if job.get('action') == 'generate' and job.get('kind') in MODES and status != 'failed':
            output = Path(job['output']).resolve()
            if not output.is_file() or output.stat().st_size == 0:
                raise RuntimeError('generation reported success without a nonempty product')
            result['artifact'] = {'path':str(output),'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}
            result['cad_verified'] = status == 'reopen_geometry_verified'
            if job.get('part_delivery'):
                if status not in {'reopen_dimensions_verified','reopened_rebuilt','reopen_geometry_verified'}:
                    raise ValueError('单件零件资料包缺少保存重开核验证据')
                reopen_info = done.get('reopen') if isinstance(done, dict) else None
                if not isinstance(reopen_info, dict):
                    raise ValueError('单件零件资料包缺少保存重开详情记录')
                reopen_cfg = reopen_info.get('active_configuration')
                event_cfg = done.get('configuration') if isinstance(done, dict) else None
                if not isinstance(reopen_cfg, str) or not reopen_cfg.strip():
                    raise ValueError('单件零件资料包缺少保存重开读回的真实配置名')
                if isinstance(event_cfg, str) and event_cfg.strip() and event_cfg.strip() != reopen_cfg.strip():
                    raise ValueError(f'任务完成事件配置 {event_cfg!r} 与保存重开配置 {reopen_cfg!r} 不一致')
                wanted_cfg = job.get('expected_configuration') or job.get('configuration')
                if wanted_cfg is not None and reopen_cfg.strip() != str(wanted_cfg).strip():
                    raise ValueError(f'保存重开读回配置 {reopen_cfg!r} 与任务要求配置 {wanted_cfg!r} 不一致')
                reopen_dims = reopen_info.get('dimensions_mm')
                if not isinstance(reopen_dims, (list, tuple)) or not reopen_dims:
                    raise ValueError('单件零件资料包缺少保存重开实测尺寸数组')
                exp_qty = job.get('quantity', 1)
                if type(exp_qty) is not int or exp_qty <= 0:
                    raise ValueError('任务交付数量必须是正整数')
                from square_tube_part import part_delivery_directory, verify_part_delivery_bundle
                bundle_dir = part_delivery_directory(output)
                verify_part_delivery_bundle(
                    bundle_dir,
                    expected_source_sha256=job['source_sha256'],
                    expected_model_sha256=result['artifact']['sha256'],
                    expected_part_kind=job['kind'],
                    expected_configuration=reopen_cfg.strip(),
                    expected_quantity=exp_qty,
                    expected_dimensions_mm=reopen_dims,
                )
                result['output_dir'] = str(bundle_dir)
                result['part_delivery_verified'] = True
                result['verified_configuration'] = reopen_cfg.strip()
            if job.get('sheet_delivery'):
                if status!='reopen_sheet_parameters_verified':raise ValueError('下料资料缺少保存重开参数证据')
                from sheet_desktop_delivery import inspect_delivery_manifest,resize_metadata,validate_delivery_receipt
                result['output_dir']=validate_delivery_receipt(done.get('sheet_delivery'),output,job['source_sha256'],bend_count=done.get('bend_count'),
                    resize=resize_metadata(job.get('uniform_scale'),job.get('preserve_circle_holes',False)),source_profile=job.get('profile'))
                manifest_info=inspect_delivery_manifest(output)
                result['sheet_delivery_verified']=True
                result['hole_check_status']=manifest_info['hole_check_status']
                if manifest_info.get('hole_check_reason'):result['hole_check_reason']=manifest_info['hole_check_reason']
                result['verification_scope']=manifest_info['verification_scope']
        if job.get('kind')=='tube_parametric' and status!='failed':
            from tube_workflow import validate_job_result
            if (done.get('status')!='reopen_geometry_verified' or done.get('production_approved') is not False
                    or done.get('request_sha256')!=job['tube_request']['request_sha256']):
                raise ValueError('方管任务未返回当前审核的重开核验回执')
            artifact=validate_job_result(job['tube_request'],job['output'])
            result.update(status='reopen_geometry_verified',cad_verified=True,artifact=artifact,
                          output_dir=str(Path(job['output']).resolve()))
            status=result['status']
        if job.get('kind')=='roller_turned_parametric' and status!='failed':
            from roller_turned_workflow import validate_roller_turned_result
            if (done.get('status')!='reopen_geometry_verified' or done.get('production_approved') is not False
                    or done.get('request_sha256')!=job['rt_request']['request_sha256']):
                raise ValueError('滚筒/车件改型未返回当前审核的重开核验回执')
            artifact=validate_roller_turned_result(job['rt_request'],job['output'])
            result.update(status='reopen_geometry_verified',cad_verified=True,artifact=artifact,
                          output_dir=str(Path(job['output']).resolve()))
            status=result['status']
        if job.get('kind')=='plate_variant' and status!='failed':
            if (done.get('status')!='native_variant_verified' or done.get('production_approved') is not False or
                    done.get('request')!=job['plate_request'] or done.get('equations_persisted') is not True or
                    done.get('source_and_baseline_unchanged') is not True or
                    (done.get('reopened_geometry') or {}).get('hole_centers_and_radius_verified') is not True):
                raise RuntimeError('平板改型缺少保存重开或实际孔位证据')
            folder=Path(job['output']).resolve()
            hashes=done.get('artifact_sha256',{})
            required={'baseline.SLDPRT','variant.SLDPRT','cutting.DXF','尺寸与工艺说明.txt'}
            if set(hashes)!=required:raise RuntimeError('平板改型交付文件不完整')
            for name,expected in hashes.items():
                path=folder/name
                if not path.is_file() or path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
                    raise RuntimeError('平板改型文件缺失或哈希不符：'+name)
            result.update(status='reopen_geometry_verified',cad_verified=True,
                artifact={'path':str(folder/'variant.SLDPRT'),'sha256':hashes['variant.SLDPRT']},output_dir=str(folder))
            status=result['status']
        journal.record('job_finished',job_id=job_id,level='ERROR' if status=='failed' else 'INFO',status=status,returncode=completed.returncode,
                       elapsed_seconds=result['elapsed_seconds'],artifact=result.get('artifact'),stderr=completed.stderr,errors=errors)
        return result
    except subprocess.TimeoutExpired as exc:
        journal.exception('job_timed_out',exc,job_id=job_id,worker_pid=getattr(exc,'worker_pid',None))
        return {**base,'status':'timed_out','error':'worker wait limit reached; worker was NOT terminated',
                'worker_pid':getattr(exc,'worker_pid',None),
                'stdout_file':getattr(exc,'stdout_path',None),'stderr_file':getattr(exc,'stderr_path',None),
                'recovery_marker':getattr(exc,'recovery_marker',None),'worker_may_be_running':True,
                'elapsed_seconds':round(time.monotonic()-started,3)}
    except Exception as exc:
        journal.exception('job_failed',exc,job_id=job_id)
        return {**base,'status':'failed','error':str(exc),'elapsed_seconds':round(time.monotonic()-started,3)}


def run_batch(jobs, *, execute=execute_job, stop_requested=lambda:False, on_progress=None):
    if not isinstance(jobs,list) or not jobs:
        raise ValueError('nonempty jobs array required')
    # Preflight every command before the first native side effect.
    outputs = set()
    for job in jobs:
        build_command(job)
        if job.get('output_dir'):
            output = str(Path(job['output_dir']).resolve()).casefold()
            if output in outputs:
                raise ValueError('duplicate output directory in batch')
            outputs.add(output)
        if job.get('action') == 'generate':
            output = str(Path(job['output']).resolve()).casefold()
            if output in outputs:
                raise ValueError('duplicate native output path in batch')
            outputs.add(output)
    results = []
    blocked = False
    total = len(jobs)
    for idx, job in enumerate(jobs, start=1):
        if blocked or stop_requested():
            reason = 'blocked after native session failure/timeout' if blocked else 'queue stopped after current job'
            not_run_row = {'name':job.get('name',job['kind']),'kind':job['kind'],
                'status':'not_run','reason':reason,'cad_verified':False}
            results.append(not_run_row)
            if on_progress is not None:
                try:on_progress(idx, total, 'skipped', not_run_row)
                except Exception:pass
            continue
        if on_progress is not None:
            try:on_progress(idx, total, 'starting', job)
            except Exception:pass
        if on_progress is not None and _accepts_kwarg(execute, 'on_worker_progress'):
            def _worker_cb(ev, _idx=idx, _tot=total):
                try:on_progress(_idx, _tot, 'worker_progress', ev)
                except Exception:pass
            result = execute(job, on_worker_progress=_worker_cb)
        else:
            result = execute(job)
        results.append(result)
        if on_progress is not None:
            try:on_progress(idx, total, 'finished', result)
            except Exception:pass
        # Never continue CAD writes after an unknown native failure.
        if (result['status'] == 'timed_out' or result.get('native_session_disconnected') is True
                or (uses_native_session(job) and result['status'] == 'failed')):
            blocked = True
    counts = {state:sum(r['status']==state for r in results) for state in sorted({r['status'] for r in results})}
    return {'schema_version':1,'status':'failed' if counts.get('failed') or counts.get('timed_out') else (
        'review_required' if counts.get('review_required') or counts.get('pending_mapping') or counts.get('not_run') else 'completed'),
        'results':results,'counts':counts,'mechanical_acceptance':'unverified'}


def write_report(report, folder):
    folder = Path(folder).resolve()
    folder.mkdir(parents=True,exist_ok=True)
    path = folder/('project-report-'+uuid.uuid4().hex+'.json')
    path.write_text(json.dumps(report,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')
    with path.with_suffix('.csv').open('w',newline='',encoding='utf-8-sig') as stream:
        writer = csv.writer(stream)
        writer.writerow(['name','kind','status','returncode','artifact','cad_verified'])
        for row in report.get('results',[]):
            values = [row.get('name',''),row.get('kind',''),row['status'],row.get('returncode',''),
                      row.get('artifact',{}).get('path',''),row.get('cad_verified',False)]
            writer.writerow(["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v for v in values])
    # Export real parameter-register entries only. Unmapped values stay blank.
    with path.with_name(path.stem+'-parameters.csv').open('w',newline='',encoding='utf-8-sig') as stream:
        writer = csv.writer(stream)
        writer.writerow(['job','parameter','value_mm','unit','confirmation','source'])
        for row in report.get('results',[]):
            for event in row.get('events',[]):
                plan = event.get('plan',{})
                register = plan.get('parameter_register',{})
                for parameter,metadata in register.items():
                    value = plan.get('values_mm',{}).get(parameter)
                    cells = [row.get('name',''),parameter,'' if value is None else value,
                        metadata.get('unit',''),metadata.get('confirmation_status',metadata.get('status','')),metadata.get('source','')]
                    writer.writerow(["'"+v if isinstance(v,str) and v.startswith(('=','+','-','@')) else v for v in cells])
    return path
