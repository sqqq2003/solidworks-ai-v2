"""Build a checksummed source-only project test package; no customer CAD/secrets."""
import argparse
import io
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_SUFFIXES = {'.py','.md','.json','.txt','.yml','.yaml'}
SOURCE_ROOTS = {'ui':{'.py','.md'},'src':{'.py','.md'},'tests':{'.py','.json','.md'},
    'examples':{'.py','.json','.md'},'docs':{'.md'},'work':{'.py'},
    '.github':{'.yml','.yaml'},
    'dxf_extract':{'.py','.md','.json'},
    'csharp-bridge':{'.py','.md','.json','.txt','.cs','.csproj'},
    **{name:{'.py','.md','.json'} for name in ('geometry_ir','feature_tree','dependency_engine','offline_verify')}}
CONFIG_FILES = {'data/machine_spec.json','data/tasks.json','docs/ql5050px-handoff-index.json',
    'config/factory_bend_rules.json','config/factory_bend_rules.example.json',
    'delivery/design-platform/windows-matrix.json',
    'dxf_extract/examples/arcs_holes.dxf','dxf_extract/examples/flat_pattern.dxf',
    'dxf_extract/examples/rect_holes.dxf'}


def allowed_source(path):
    name = path.as_posix()
    if name in CONFIG_FILES:
        return True
    if len(path.parts)==1:
        return path.suffix=='.py' or name in {'README.md','AGENTS.md','TASK_STATUS.md',
            'requirements-cloud.txt','requirements-offline.lock.txt'}
    if path.parts[0]=='.github' and path.parts[1]!='workflows':
        return False
    return path.suffix in SOURCE_ROOTS.get(path.parts[0],set())


def collect(root, source_index=None):
    root = Path(root).resolve()
    # Only deliberately versioned source paths; never collect untracked files.
    names = (list(source_index['files']) if source_index is not None else
        subprocess.check_output(['git','ls-files','--cached','-z'],cwd=root,stdin=subprocess.DEVNULL,stderr=subprocess.PIPE).decode().split('\0'))
    result = []
    for name in sorted(set(names)-{''}):
        path = Path(name)
        if (not allowed_source(path) or path.parts[0] in {'.git','runtime','results','legacy','backups'}
                or any(part.startswith('.env') or any(word in part.casefold() for word in ('secret','credential','private_key')) for part in path.parts)):
            continue
        if path.is_absolute() or '..' in path.parts or '\\' in name:raise ValueError('unsafe source index path')
        full = root/path
        if not full.resolve().is_relative_to(root) or any((root/Path(*path.parts[:i])).is_symlink() for i in range(1,len(path.parts)+1)):
            raise ValueError('external/symlinked source path refused: '+name)
        if source_index is not None:
            data=full.read_bytes()
            actual=hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()
            if actual!=source_index['files'][name]:raise ValueError('source snapshot differs from pinned Git blob: '+name)
        if full.is_symlink() or not full.is_file():
            continue
        result.append(path)
    return result


def committed_sources(root, revision):
    """Read allowlisted regular files from one immutable Git commit, not disk."""
    root=Path(root).resolve()
    revision=subprocess.check_output(['git','rev-parse','--verify',revision+'^{commit}'],cwd=root,stdin=subprocess.DEVNULL,stderr=subprocess.PIPE).decode().strip()
    tree=subprocess.check_output(['git','ls-tree','-rz','--full-tree',revision],cwd=root,stdin=subprocess.DEVNULL,stderr=subprocess.PIPE)
    names=[]
    for entry in tree.split(b'\0'):
        if not entry:continue
        metadata,raw_name=entry.split(b'\t',1)
        mode,kind,_=metadata.decode().split();name=raw_name.decode('utf-8');path=Path(name)
        if (not allowed_source(path) or any(part.startswith('.env') or any(word in part.casefold() for word in ('secret','credential','private_key')) for part in path.parts)):continue
        if path.is_absolute() or '..' in path.parts or '\\' in name:raise ValueError('unsafe committed path')
        if kind!='blob' or mode not in ('100644','100755'):raise ValueError('non-regular committed source refused: '+name)
        names.append(name)
    if not names:raise ValueError('no committed source files')
    raw=subprocess.check_output(['git','archive','--format=zip',revision,'--',*names],cwd=root,stdin=subprocess.DEVNULL,stderr=subprocess.PIPE)
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        files={name:archive.read(name) for name in names}
    return revision,files


def build_package(root, output, revision, *, source_index=None, committed=False):
    root, output = Path(root).resolve(), Path(output).resolve()
    if output.suffix.lower() != '.zip':
        output = output.with_name(output.name + '.zip')
    if output.exists():
        raise FileExistsError('test package already exists; use a new path')
    if committed:
        if source_index is not None:raise ValueError('choose committed revision or source index')
        revision,payloads=committed_sources(root,revision)
        files=[Path(name) for name in payloads]
    else:
        files = collect(root, source_index) if source_index is not None else collect(root)
        payloads={p.as_posix():(root/p).read_bytes() for p in files}
    dirty = False if committed or source_index is not None else bool(subprocess.check_output(['git','status','--porcelain','--untracked-files=no'],cwd=root,stdin=subprocess.DEVNULL,stderr=subprocess.PIPE).strip())
    manifest = {'schema_version':1,'revision':revision,'scope':'whole_project_source_only',
        'tracked_workspace_dirty':dirty,'untracked_files_included':False,
        'collection_policy':'immutable_git_commit' if committed else ('pinned_git_blob_source_index' if source_index is not None else 'tracked_source_allowlist_v2'),
        'sw_live_acceptance':'pending','excluded':['customer CAD','credentials','git history','results/windows'],
        'files':{name:hashlib.sha256(data).hexdigest() for name,data in payloads.items()}}
    output.parent.mkdir(parents=True,exist_ok=True)
    # Exclusive create: never overwrite a tester's previous bundle.
    with zipfile.ZipFile(output,'x',zipfile.ZIP_DEFLATED) as bundle:
        for path in files:
            bundle.writestr(path.as_posix(),payloads[path.as_posix()])
        # Do not attach stale test statistics to a changed source snapshot.
        manifest['test_status'] = 'not_attached_requires_matching_source_revision'
        bundle.writestr('HANDOFF.json',json.dumps(manifest,indent=2,ensure_ascii=False)+'\n')
        bundle.writestr('READ-FIRST.txt',
            'SolidWorks AI V2 whole-project test bundle\n'
            'First extract this ZIP archive into a separate folder, then open a terminal in that folder.\n'
            'Run the following commands from the extracted folder, not from inside the ZIP archive.\n'
            '1. python work/verify_test_handoff.py .\n'
            '2. python -m pip install -r requirements-cloud.txt\n'
            '3. python work/run_cloud_tests.py\n'
            '4. python work/project.py doctor\n'
            '5. python app.py (desktop display required)\n'
            'Windows native: install pywin32 in the test virtual environment; see docs/project-testing.md.\n'
            'No original CAD, native mechanical acceptance or complete assembly/drawing engine is bundled.\n')
    return {
        'package': str(output),
        'kind': 'zip',
        'sha256': hashlib.sha256(output.read_bytes()).hexdigest(),
        'file_count': len(files),
        'revision': revision,
        'extract_then_verify': "Extract the zip archive first, then run: python work/verify_test_handoff.py <extracted_folder>"
    }


def main():
    p = argparse.ArgumentParser(description=__doc__, epilog=(
        'Extract the ZIP archive into a separate folder first, then run: '
        'python work/verify_test_handoff.py <extracted_folder>'))
    p.add_argument('--out', type=Path, required=True, metavar='ZIP_PATH',
                   help='output ZIP archive path (not a directory); .zip is appended if missing')
    p.add_argument('--revision',required=True)
    p.add_argument('--committed',action='store_true',help='package exact Git commit bytes; ignore later working-tree edits')
    args = p.parse_args()
    print(json.dumps(build_package(ROOT,args.out,args.revision,committed=args.committed),indent=2))


if __name__ == '__main__':
    main()
