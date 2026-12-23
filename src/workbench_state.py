"""One local workspace database and one owning desktop process; no CAD ownership."""
from contextlib import closing
from pathlib import Path
import hashlib,json,os,re,sqlite3,time

FIELDS=('kind','source','output','sw_exe','machine','ql_action','profile','variant','thickness','radius','angle','k_factor','uniform_scale','length','width','height')

def state_root():
    return Path(os.environ.get('LOCALAPPDATA',str(Path.home()/'.local/share')))/'SolidWorksAI'


def _preferred_data_drive() -> Path | None:
    """Windows 下优先使用 D 盘作为导出根盘，避免堆在桌面或 C 盘。"""
    if os.name == 'nt':
        candidate = Path('D:/')
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            return None
    return None


def default_output_root(subpath: str | Path | None = None) -> Path:
    """Resolve the default workspace output directory with env override, D-drive default, and fallback."""
    env_root = os.environ.get('SOLIDWORKS_AI_OUTPUT_ROOT', '').strip()
    if env_root:
        base = Path(env_root).expanduser()
    else:
        drive = _preferred_data_drive()
        if drive is not None:
            base = drive / 'SolidWorksAI导出'
        else:
            desktop = Path.home() / 'Desktop'
            base = (desktop / 'text') if desktop.is_dir() else (Path.home() / 'SolidWorksAI-Output')
    return (base / subpath) if subpath else base

def clean(value):
    if isinstance(value,str):
        value=re.sub(r'\b(?:sk-|rc-|gh[pousr]_)[A-Za-z0-9_-]{16,}\b','[REDACTED]',value)
        return re.sub(r'(?i)bearer\s+[A-Za-z0-9._~-]+','Bearer [REDACTED]',value)
    if isinstance(value,list):return [clean(x) for x in value]
    if isinstance(value,dict):return {k:clean(v) for k,v in value.items() if k not in ('api_key','token','authorization','password')}
    return value

class WorkspaceStore:
    def __init__(self,path=None):
        self.path=Path(path) if path else state_root()/'workbench.sqlite3'
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self._last_saved_digest=None
        self._last_saved_file_sig=None
        self.write_count=0
    def _file_sig(self):
        try:
            st=self.path.stat()
            return (st.st_mtime_ns,st.st_size)
        except OSError:
            return None
    def save(self,state):
        payload={'messages':state.get('messages',[])[-200:],
                 'drawer_messages':state.get('drawer_messages',[])[-200:],
                 'values':{k:v for k,v in state.get('values',{}).items() if k in FIELDS},
                 'history':state.get('history',[])[-12:],'draft':state.get('draft','')[:8000]}
        raw=json.dumps(clean(payload),ensure_ascii=False,allow_nan=False)
        digest=hashlib.sha256(raw.encode('utf-8')).hexdigest()
        if (
            self._last_saved_digest==digest
            and self._last_saved_file_sig is not None
            and self._file_sig()==self._last_saved_file_sig
        ):
            return
        with closing(sqlite3.connect(self.path,timeout=3)) as db:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS workspace (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
                db.execute('INSERT OR REPLACE INTO workspace VALUES(1,?)',(raw,))
        self._last_saved_digest=digest
        self._last_saved_file_sig=self._file_sig()
        self.write_count+=1
    def load(self,session_id=None):
        if session_id is not None:
            self._last_saved_digest=None
            self._last_saved_file_sig=None
        if not self.path.exists():return {}
        with closing(sqlite3.connect(self.path,timeout=3)) as db:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS workspace (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
                if session_id is None:row=db.execute('SELECT payload FROM workspace WHERE id=1').fetchone()
                else:row=db.execute('SELECT payload FROM conversations WHERE id=?',(session_id,)).fetchone()
        if not row:return {}
        state=json.loads(row[0])
        if not isinstance(state,dict):raise ValueError('invalid saved workspace')
        return state

    def archive(self):
        with closing(sqlite3.connect(self.path,timeout=3)) as db:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS conversations (id INTEGER PRIMARY KEY, saved_at TEXT NOT NULL, payload TEXT NOT NULL)')
                db.execute('CREATE TABLE IF NOT EXISTS workspace (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
                row=db.execute('SELECT payload FROM workspace WHERE id=1').fetchone()
                if row:
                    loaded=json.loads(row[0])
                    if loaded.get('messages') or loaded.get('drawer_messages'):
                        previous=db.execute('SELECT payload FROM conversations ORDER BY id DESC LIMIT 1').fetchone()
                        if not previous or previous[0]!=row[0]:db.execute("INSERT INTO conversations(saved_at,payload) VALUES(datetime('now','localtime'),?)",(row[0],))
    def conversations(self):
        if not self.path.exists():return []
        with closing(sqlite3.connect(self.path,timeout=3)) as db:
            with db:
                db.execute('CREATE TABLE IF NOT EXISTS conversations (id INTEGER PRIMARY KEY, saved_at TEXT NOT NULL, payload TEXT NOT NULL)')
                return [{'id':row[0],'saved_at':row[1],'title':next((m['body'][:50] for m in json.loads(row[2]).get('messages',[]) if m.get('title')=='你'),'设计对话')} for row in db.execute('SELECT id,saved_at,payload FROM conversations ORDER BY id DESC LIMIT 100')]

class DesktopInstance:
    def __init__(self,folder=None):
        self.folder=Path(folder) if folder else state_root();self.folder.mkdir(parents=True,exist_ok=True)
        self.signal=self.folder/'workbench.focus';self.handle=None
    def acquire(self):
        import msvcrt
        handle=(self.folder/'workbench.lock').open('a+b')
        handle.seek(0,2)
        if handle.tell()==0:handle.write(b'0');handle.flush()
        handle.seek(0)
        try:msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            handle.close();self.signal.write_text(str(time.time_ns()),encoding='ascii');return False
        self.handle=handle;return True
    def release(self):
        if self.handle:
            import msvcrt
            try:self.handle.seek(0);msvcrt.locking(self.handle.fileno(),msvcrt.LK_UNLCK,1)
            finally:self.handle.close();self.handle=None

def source_version(root):
    h=hashlib.sha256()
    for name in ('app.py','src/desktop_ui.py','ui/desktop.py','src/ai_assistant/session.py','src/workbench_state.py'):
        h.update((Path(root)/name).read_bytes())
    return h.hexdigest()[:8]


def load_task_history(path: str | Path) -> list[dict]:
    """Load persisted cross-page task history; mark leftover 'running' rows as 'interrupted'."""
    target = Path(path).expanduser()
    if not target.is_file():
        return []
    try:
        raw = json.loads(target.read_text(encoding='utf-8'))
    except (OSError, ValueError, json.JSONDecodeError):
        return []
    if not isinstance(raw, list):
        return []
    rows: list[dict] = []
    for item in raw[-100:]:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        if row.get('status') == 'running':
            row['status'] = 'interrupted'
            if not row.get('detail'):
                row['detail'] = '上次会话未正常结束'
        rows.append(row)
    return rows


def save_task_history(entries: list[dict], path: str | Path) -> None:
    """Sanitize and atomically persist up to 100 recent cross-page task history entries."""
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    cleaned = clean([dict(row) for row in (entries or [])[-100:] if isinstance(row, dict)])
    payload = json.dumps(cleaned, ensure_ascii=False, indent=2, allow_nan=False)
    tmp_path = target.with_name(f'.{target.name}.{os.getpid()}.{time.time_ns()}.tmp')
    try:
        tmp_path.write_text(payload + '\n', encoding='utf-8')
        os.replace(tmp_path, target)
    except BaseException:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise
