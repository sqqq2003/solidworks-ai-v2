"""One local workspace database and one owning desktop process; no CAD ownership."""
from pathlib import Path
import hashlib,json,os,re,sqlite3,time

FIELDS=('kind','source','output','sw_exe','machine','ql_action','profile','variant','thickness','radius','angle','k_factor','uniform_scale','length','width','height')

def state_root():
    return Path(os.environ.get('LOCALAPPDATA',str(Path.home()/'.local/share')))/'SolidWorksAI'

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
    def save(self,state):
        payload={'messages':state.get('messages',[])[-200:],
                 'values':{k:v for k,v in state.get('values',{}).items() if k in FIELDS},
                 'history':state.get('history',[])[-12:],'draft':state.get('draft','')[:8000]}
        raw=json.dumps(clean(payload),ensure_ascii=False,allow_nan=False)
        with sqlite3.connect(self.path,timeout=3) as db:
            db.execute('CREATE TABLE IF NOT EXISTS workspace (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
            db.execute('INSERT OR REPLACE INTO workspace VALUES(1,?)',(raw,))
    def load(self):
        if not self.path.exists():return {}
        with sqlite3.connect(self.path,timeout=3) as db:
            db.execute('CREATE TABLE IF NOT EXISTS workspace (id INTEGER PRIMARY KEY, payload TEXT NOT NULL)')
            row=db.execute('SELECT payload FROM workspace WHERE id=1').fetchone()
        if not row:return {}
        state=json.loads(row[0])
        if not isinstance(state,dict):raise ValueError('invalid saved workspace')
        return state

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
    for name in ('app.py','src/desktop_ui.py','src/ai_assistant/session.py','src/workbench_state.py'):
        h.update((Path(root)/name).read_bytes())
    return h.hexdigest()[:8]
