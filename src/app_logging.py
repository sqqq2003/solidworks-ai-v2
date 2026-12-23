"""Per-process work journals and local diagnostic export; no CAD contents."""
import atexit
import hashlib
from datetime import datetime
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import re
import sys
import subprocess
import threading
import traceback
import uuid
import zipfile

_SECRET_KEYS={'password','api_key','apikey','x-api-key','secret','access_token','authorization','refresh_token','token','bearer'}
_CAD_BINARY_SUFFIXES={'.dxf','.dwg','.sldprt','.sldasm','.slddrw','.step','.stp','.iges','.igs','.x_t','.x_b','.pdf'}
_SECRET_PATTERNS=(
    re.compile(r'\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{20,}|ak-[A-Za-z0-9_-]{16,})\b'),
    re.compile(r'(?i)\bBearer\s+[A-Za-z0-9._\-]{8,}'),
    re.compile(r'(?i)((?:api[_-]?key|access[_-]?token|password|secret)\s*[=:]\s*)([^\s&"\',;]+)'),
)


def scrub_text(text: str) -> str:
    cleaned = str(text)
    cleaned = _SECRET_PATTERNS[0].sub('[REDACTED]', cleaned)
    cleaned = _SECRET_PATTERNS[1].sub('Bearer [REDACTED]', cleaned)
    cleaned = _SECRET_PATTERNS[2].sub(r'\1[REDACTED]', cleaned)
    return cleaned


def scrub(value):
    if isinstance(value,dict):return {str(k):('[REDACTED]' if str(k).casefold() in _SECRET_KEYS else scrub(v)) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [scrub(v) for v in value]
    if isinstance(value,str):return scrub_text(value)
    if value is None or isinstance(value,(bool,int,float)):return value
    return scrub_text(str(value))


class _JsonFormatter(logging.Formatter):
    def format(self,record):return json.dumps(record.work_event,ensure_ascii=False,default=str)


class _TextFormatter(logging.Formatter):
    def format(self,record):
        event=record.work_event;details=dict(event['details']);trace=details.pop('traceback',None)
        return f"{event['time']} [{event['level']}] {event['event']} "+json.dumps(details,ensure_ascii=False,default=str)+('\n'+trace if trace else '')


class WorkJournal:
    def __init__(self,folder,component='workbench'):
        self.folder=Path(folder);self.folder.mkdir(parents=True,exist_ok=True)
        self.run_id=datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+str(os.getpid())+'-'+uuid.uuid4().hex[:8]
        self.component=component;self.logger=logging.getLogger('swai.'+self.run_id)
        self.logger.setLevel(logging.INFO);self.logger.propagate=False
        for suffix,formatter in (('jsonl',_JsonFormatter()),('log',_TextFormatter())):
            handler=RotatingFileHandler(self.folder/(self.run_id+'.'+suffix),maxBytes=2*1024*1024,backupCount=2,encoding='utf-8')
            handler.setFormatter(formatter);self.logger.addHandler(handler)
        self.record('session_started',python=sys.version,platform=platform.platform(),component=component)
        try:
            prune_runtime_logs(self.folder, keep_runs=100, active_run_id=self.run_id)
        except OSError:
            pass

    def record(self,event,level='INFO',**details):
        payload={'time':datetime.now().astimezone().isoformat(timespec='milliseconds'),'run_id':self.run_id,
                 'pid':os.getpid(),'thread':threading.current_thread().name,'component':self.component,
                 'event':event,'level':level,'details':scrub(details)}
        self.logger.log(getattr(logging,level,logging.INFO),event,extra={'work_event':payload})

    def exception(self,event,error,**details):
        self.record(event,level='ERROR',error_type=type(error).__name__,error=str(error),
                    traceback=''.join(traceback.format_exception(type(error),error,error.__traceback__)),**details)

    def events(self,limit=200):
        records=[]
        for path in sorted(self.folder.glob('*.jsonl'))[-30:]:
            for line in path.read_text(encoding='utf-8',errors='replace').splitlines():
                try:records.append(json.loads(line))
                except ValueError:continue
        return sorted(records,key=lambda row:row.get('time',''))[-limit:]

    def export(self,destination,*,root=None):
        return export_developer_fault_bundle(self,destination,root=root)

    def close(self):
        for handler in list(self.logger.handlers):handler.close();self.logger.removeHandler(handler)


class _NullJournal:
    def record(self,*args,**kwargs):pass
    def exception(self,*args,**kwargs):pass


_journal=_NullJournal()


def prune_runtime_logs(folder, *, keep_runs: int = 100, active_run_id: str = '') -> dict:
    """Prune expired session logs beyond keep_runs newest sessions while never touching active_run_id."""
    target = Path(folder)
    if not target.is_dir():
        return {'removed_files': 0, 'removed_bytes': 0}
    keep = max(0, int(keep_runs))
    sessions: dict[str, dict] = {}
    for entry in target.iterdir():
        try:
            if entry.is_symlink() or not entry.is_file():
                continue
            st = entry.stat()
        except OSError:
            continue
        sess = re.sub(r'\.(?:jsonl|log)(?:\.\d+)?$', '', entry.name)
        if sess == entry.name:
            sess = entry.stem
        info = sessions.setdefault(sess, {'mtime_ns': 0, 'files': []})
        mtime_ns = getattr(st, 'st_mtime_ns', int(st.st_mtime * 1_000_000_000))
        if mtime_ns > info['mtime_ns']:
            info['mtime_ns'] = mtime_ns
        info['files'].append((entry, st.st_size))

    ordered = sorted(sessions.items(), key=lambda kv: (kv[1]['mtime_ns'], kv[0]), reverse=True)
    preserved = {active_run_id} if active_run_id else set()
    kept_non_active = 0
    removed_files = 0
    removed_bytes = 0
    for sess, info in ordered:
        if sess in preserved:
            continue
        if kept_non_active < keep:
            kept_non_active += 1
            continue
        for path, size in info['files']:
            try:
                path.unlink()
                removed_files += 1
                removed_bytes += int(size)
            except OSError:
                continue
    return {'removed_files': removed_files, 'removed_bytes': removed_bytes}


def get_journal():return _journal


def configure_utf8_streams():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.closed:
            stream.reconfigure(encoding="utf-8", errors="replace")


def project_version(root):
    root = Path(root)
    revision = 'unknown (source metadata unavailable)'
    if (root / '.git').exists():
        try:
            result = subprocess.run(
                ['git', 'describe', '--always', '--dirty', '--exclude', '*'],
                cwd=root, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5, check=True,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            revision = result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    elif (root / 'HANDOFF.json').is_file():
        try:
            data = json.loads((root / 'HANDOFF.json').read_text(encoding='utf-8'))
            if isinstance(data, dict) and isinstance(data.get('revision'), str):
                revision = data['revision'] + ('-dirty' if data.get('tracked_workspace_dirty') else '') + ' (handoff)'
        except (OSError, ValueError):
            pass
    return 'SolidWorks AI V2 @ ' + revision


def bootstrap(root,component='workbench'):
    configure_utf8_streams()
    global _journal
    if isinstance(_journal,WorkJournal):return _journal
    try:_journal=WorkJournal(Path(root)/'runtime/logs',component)
    except OSError:_journal=WorkJournal(Path(os.environ.get('LOCALAPPDATA',Path.home()))/'SolidWorksAI/logs',component)
    fingerprints={}
    for name in ('app.py','src/desktop_ui.py','src/project_workbench.py','src/solidworks_generator.py','src/sw_session.py'):
        path=Path(root)/name
        if path.is_file():fingerprints[name]=hashlib.sha256(path.read_bytes()).hexdigest()
    _journal.record('code_identified',sha256=fingerprints)
    manifest=Path(root).parent/'build-info.json'
    if manifest.is_file():
        _journal.record('package_identified',manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest())
    sys.excepthook=lambda kind,error,tb:_journal.exception('unhandled_exception',error)
    threading.excepthook=lambda args:_journal.exception('worker_unhandled_exception',args.exc_value,worker=args.thread.name)
    atexit.register(lambda:_journal.record('session_finished'))
    return _journal


def install_tk_hook(root):
    def callback(kind,error,tb):
        get_journal().exception('ui_callback_exception',error)
        from tkinter import messagebox
        messagebox.showerror('操作未完成','错误已写入运行日志。请从“运行记录”导出诊断包。',parent=root)
    root.report_callback_exception=callback


def export_developer_fault_bundle(journal, destination, *, root=None):
    """T-LOG-04.B1：导出可交给开发者的脱敏故障包（含任务编号、版本、环境诊断、异常阶段，默认不含API密钥或客户CAD）。"""
    destination = Path(destination).expanduser().resolve()
    proj_root = Path(root).resolve() if root is not None else Path(__file__).resolve().parents[1]
    try:
        from project_workbench import doctor
        env_diag = scrub(doctor())
    except Exception as exc:
        env_diag = {'error': scrub_text(str(exc))}

    events = journal.events(limit=500) if hasattr(journal, 'events') else []
    redacted_events = scrub(events)
    task_ids = []
    seen_ids = set()
    failure_stages = []
    for ev in redacted_events:
        if not isinstance(ev, dict):
            continue
        details = ev.get('details') if isinstance(ev.get('details'), dict) else {}
        for key in ('job_id', 'task_id', 'run_id'):
            val = details.get(key) or ev.get(key)
            if isinstance(val, str) and val and val not in seen_ids:
                seen_ids.add(val)
                task_ids.append(val)
        if ev.get('level') in {'ERROR', 'WARNING', 'WARN'} or str(ev.get('event', '')).endswith(('_failed', '_timed_out', '_error', '_exception')):
            failure_stages.append({
                'time': ev.get('time'),
                'run_id': ev.get('run_id'),
                'job_id': details.get('job_id'),
                'stage': details.get('stage') or ev.get('event'),
                'error_type': details.get('error_type'),
                'message': details.get('error') or details.get('message') or '',
            })

    summary = {
        'schema_version': 1,
        'exported_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'software_version': project_version(proj_root),
        'python_version': platform.python_version(),
        'platform': platform.platform(),
        'task_ids': task_ids,
        'environment_doctor': env_diag,
        'failure_stage_count': len(failure_stages),
        'failure_stages': failure_stages,
        'cad_files_excluded': True,
        'secrets_redacted': True,
    }

    folder = getattr(journal, 'folder', None)
    with zipfile.ZipFile(destination, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        if folder is not None and Path(folder).is_dir():
            for path in sorted(Path(folder).iterdir()):
                if not path.is_file() or path.is_symlink():
                    continue
                if path.suffix.casefold() in _CAD_BINARY_SUFFIXES:
                    continue
                if re.fullmatch(r'\d{8}-\d{6}-\d+-[0-9a-f]{8}\.(?:log|jsonl)(?:\.\d+)?', path.name):
                    raw_text = path.read_text(encoding='utf-8', errors='replace')
                    if path.name.endswith('.jsonl') or '.jsonl.' in path.name:
                        out_lines = []
                        for ln in raw_text.splitlines():
                            try:
                                out_lines.append(json.dumps(scrub(json.loads(ln)), ensure_ascii=False, default=str))
                            except ValueError:
                                out_lines.append(scrub_text(ln))
                        redacted_text = '\n'.join(out_lines) + ('\n' if out_lines else '')
                    else:
                        redacted_text = scrub_text(raw_text)
                    archive.writestr('logs/' + path.name, redacted_text.encode('utf-8'))
        archive.writestr('fault-summary.json', (json.dumps(summary, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))
        archive.writestr(
            'README.txt',
            'Local diagnostic fault bundle only.\n'
            'API keys/tokens are redacted and customer CAD/drawing/model binaries are excluded by default.\n',
        )
    if hasattr(journal, 'record'):
        journal.record('diagnostics_exported', destination=str(destination), task_count=len(task_ids), failure_count=len(failure_stages))
    return destination


def archive_and_clean_self_generated_samples(sample_paths, archive_zip_path, *, allowed_root):
    """T-LOG-05.B1：仅对受控目录内的自产过期样件先归档、重开校验 SHA256 一致后再清理，绝不触碰外部/客户文件。"""
    base_root = Path(allowed_root).expanduser().resolve(strict=True)
    archive_target = Path(archive_zip_path).expanduser().resolve()
    if archive_target.exists():
        raise FileExistsError(f'归档包路径已存在，拒绝覆盖：{archive_target}')
    if not sample_paths:
        raise ValueError('待归档清理的自产样件列表不能为空')

    staged = []
    seen = set()
    for raw in sample_paths:
        raw_path = Path(raw)
        if raw_path.is_symlink():
            raise ValueError(f'拒绝归档或删除符号链接：{raw_path}')
        resolved = raw_path.resolve(strict=True)
        if not resolved.is_relative_to(base_root):
            raise ValueError(f'拒绝处置受控目录之外的文件：{resolved}')
        if not resolved.is_file():
            raise ValueError(f'待归档项不是普通文件：{resolved}')
        st = resolved.stat()
        if getattr(st, 'st_nlink', 1) != 1:
            raise ValueError(f'拒绝处置硬链接文件（st_nlink={st.st_nlink}）：{resolved}')
        if resolved == archive_target:
            raise ValueError('归档目标不能位于待删除列表中')
        rel = resolved.relative_to(base_root).as_posix()
        if rel in seen:
            continue
        seen.add(rel)
        staged.append({
            'path': resolved,
            'archive_member': 'samples/' + rel,
            'size_bytes': st.st_size,
            'sha256': hashlib.sha256(resolved.read_bytes()).hexdigest(),
        })

    archive_target.parent.mkdir(parents=True, exist_ok=True)
    manifest = {
        'schema_version': 1,
        'archived_at': datetime.now().astimezone().isoformat(timespec='seconds'),
        'allowed_root': str(base_root),
        'file_count': len(staged),
        'files': [
            {
                'archive_member': item['archive_member'],
                'original_path': str(item['path']),
                'size_bytes': item['size_bytes'],
                'sha256': item['sha256'],
            }
            for item in staged
        ],
    }
    with zipfile.ZipFile(archive_target, 'x', compression=zipfile.ZIP_DEFLATED) as zf:
        for item in staged:
            zf.write(item['path'], item['archive_member'])
        zf.writestr('archive-manifest.json', (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode('utf-8'))

    # 归档重开逐文件校验 SHA256 无误后，才允许清理原自产过期样件
    with zipfile.ZipFile(archive_target, 'r') as zf_verify:
        for item in staged:
            archived_bytes = zf_verify.read(item['archive_member'])
            actual_sha = hashlib.sha256(archived_bytes).hexdigest()
            if actual_sha != item['sha256'] or len(archived_bytes) != item['size_bytes']:
                raise RuntimeError(f"归档重开校验失败，保留原文件未删除：{item['path']}")

    removed = []
    for item in staged:
        item['path'].unlink()
        removed.append(str(item['path']))

    return {
        'status': 'archived_and_cleaned',
        'archive_zip': str(archive_target),
        'archive_sha256': hashlib.sha256(archive_target.read_bytes()).hexdigest(),
        'verified_count': len(staged),
        'removed_paths': removed,
    }
