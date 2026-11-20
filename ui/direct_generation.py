"""Route dropped design files using the same file formats as the workbench."""
from pathlib import Path


def generation_inputs(files):
    paths = tuple(dict.fromkeys(Path(value).expanduser().resolve(strict=True) for value in files))
    if not paths:
        raise ValueError('请选择要生成的文件。')
    if any(not path.is_file() for path in paths):
        raise ValueError('请拖入图纸或模型文件。文件夹可以在「整单预检」里打开。')
    suffixes = {path.suffix.casefold() for path in paths}
    if suffixes <= {'.dxf', '.dwg'}:
        return 'sheet', paths
    if suffixes <= {'.sldprt', '.sldasm'}:
        return 'drawing', paths
    raise ValueError('请分开拖入 CAD 图纸和 SolidWorks 模型。支持 DXF、DWG、SLDPRT、SLDASM。')


def installed_solidworks():
    import os
    if os.name != 'nt':
        return ''
    import winreg

    root = r'SOFTWARE\SolidWorks'
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root) as company:
            names = [winreg.EnumKey(company, i) for i in range(winreg.QueryInfoKey(company)[0])]
    except OSError:
        return ''
    for name in sorted(names, reverse=True):
        if not name.startswith('SOLIDWORKS 20'):
            continue
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, root+'\\'+name+r'\Setup') as setup:
                install, _ = winreg.QueryValueEx(setup, 'SolidWorks Folder')
        except OSError:
            continue
        exe = Path(install)/'SLDWORKS.exe'
        if exe.is_file():
            return str(exe)
    return ''
