"""Accept Explorer file drops without extra desktop dependencies."""
import sys


def enable_file_drop(root, widgets, on_files, *, include_root=True):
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

    _def_subclass_proc = controls.DefSubclassProc
    _remove_subclass = controls.RemoveWindowSubclass
    _drag_query = shell.DragQueryFileW
    _drag_finish = shell.DragFinish

    @callback_type
    def receive(hwnd, message, wparam, lparam, identifier, _data):
        # 99.99% 的 Win32 消息（WM_MOUSEMOVE/WM_NCHITTEST/WM_PAINT 等）极速直通，降低后台线程期 GIL 争抢。
        if message != 0x0233 and message != 0x0082:
            return _def_subclass_proc(hwnd, message, wparam, lparam)
        if message == 0x0233:  # WM_DROPFILES
            files = []
            try:
                for index in range(_drag_query(wparam, 0xffffffff, None, 0)):
                    size = _drag_query(wparam, index, None, 0)
                    if size:
                        name = ct.create_unicode_buffer(size + 1)
                        if _drag_query(wparam, index, name, len(name)):
                            files.append(name.value)
                if files:
                    root.after_idle(on_files, tuple(files))
            except TclError:
                pass
            finally:
                _drag_finish(wparam)
            return 0
        _remove_subclass(hwnd, receive, identifier)
        return _def_subclass_proc(hwnd, message, wparam, lparam)

    # Register the visible child surfaces and optionally the outer Tk window.
    if not all(widget.winfo_id() for widget in widgets):
        root.update_idletasks()
    seen_hwnds = getattr(root, '_sw_file_drop_hwnds', None)
    if seen_hwnds is None:
        seen_hwnds = set()
        root._sw_file_drop_hwnds = seen_hwnds
    handles = {widget.winfo_id() for widget in widgets}
    if include_root:
        handles.add(int(root.tk.call('wm', 'frame', root._w), 0))
    registered = False
    for hwnd in handles:
        if hwnd and hwnd not in seen_hwnds and controls.SetWindowSubclass(hwnd, receive, 1, 0):
            shell.DragAcceptFiles(hwnd, True)
            seen_hwnds.add(hwnd)
            registered = True
    return receive if registered else None
