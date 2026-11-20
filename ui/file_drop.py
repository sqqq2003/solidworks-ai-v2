"""Accept Explorer file drops without extra desktop dependencies."""
import sys


def enable_file_drop(root, widgets, on_files):
    if sys.platform != 'win32':
        return None
    import ctypes as ct
    from ctypes import wintypes as wt
    from tkinter import TclError

    shell = ct.WinDLL('shell32')
    controls = ct.WinDLL('comctl32')
    callback_type = ct.WINFUNCTYPE(ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM,
                                  ct.c_size_t, ct.c_size_t)
    controls.SetWindowSubclass.argtypes = (wt.HWND, callback_type, ct.c_size_t, ct.c_size_t)
    controls.SetWindowSubclass.restype = wt.BOOL
    controls.RemoveWindowSubclass.argtypes = (wt.HWND, callback_type, ct.c_size_t)
    controls.RemoveWindowSubclass.restype = wt.BOOL
    controls.DefSubclassProc.argtypes = (wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    controls.DefSubclassProc.restype = ct.c_ssize_t
    shell.DragAcceptFiles.argtypes = (wt.HWND, wt.BOOL)
    shell.DragAcceptFiles.restype = None
    shell.DragFinish.argtypes = (wt.HANDLE,)
    shell.DragFinish.restype = None
    shell.DragQueryFileW.argtypes = (wt.HANDLE, wt.UINT, wt.LPWSTR, wt.UINT)
    shell.DragQueryFileW.restype = wt.UINT

    @callback_type
    def receive(hwnd, message, wparam, lparam, identifier, _data):
        if message == 0x0233:  # WM_DROPFILES
            files = []
            try:
                for index in range(shell.DragQueryFileW(wparam, 0xffffffff, None, 0)):
                    size = shell.DragQueryFileW(wparam, index, None, 0)
                    if size:
                        name = ct.create_unicode_buffer(size + 1)
                        if shell.DragQueryFileW(wparam, index, name, len(name)):
                            files.append(name.value)
                if files:
                    root.after_idle(on_files, tuple(files))
            except TclError:
                pass
            finally:
                shell.DragFinish(wparam)
            return 0
        if message == 0x0082:  # WM_NCDESTROY
            controls.RemoveWindowSubclass(hwnd, receive, identifier)
        return controls.DefSubclassProc(hwnd, message, wparam, lparam)

    # Register the visible child surfaces as well as the outer Tk window.
    root.update_idletasks()
    handles = {widget.winfo_id() for widget in widgets}
    handles.add(int(root.tk.call('wm', 'frame', root._w), 0))
    registered = False
    for hwnd in handles:
        if hwnd and controls.SetWindowSubclass(hwnd, receive, 1, 0):
            shell.DragAcceptFiles(hwnd, True)
            registered = True
    return receive if registered else None
