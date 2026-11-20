"""Inspect the Windows IME before treating Enter as a send action."""
import sys


def is_composing(window_id):
    if sys.platform != 'win32':
        return False
    import ctypes as ct
    from ctypes import wintypes as wt

    imm = ct.WinDLL('imm32')
    imm.ImmGetContext.argtypes = (wt.HWND,)
    imm.ImmGetContext.restype = wt.HANDLE
    imm.ImmReleaseContext.argtypes = (wt.HWND, wt.HANDLE)
    imm.ImmReleaseContext.restype = wt.BOOL
    imm.ImmGetCompositionStringW.argtypes = (wt.HANDLE, wt.DWORD, ct.c_void_p, wt.DWORD)
    imm.ImmGetCompositionStringW.restype = wt.LONG
    context = imm.ImmGetContext(window_id)
    if not context:
        return False
    try:
        return imm.ImmGetCompositionStringW(context, 0x0008, None, 0) > 0  # GCS_COMPSTR
    finally:
        imm.ImmReleaseContext(window_id, context)
