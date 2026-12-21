"""Windows-only single-window capture helper, run as `python -m grounder_tool.server.uia_capture <hwnd> <pid> <output>`.

Uses ctypes GDI with a DIB section plus PrintWindow(PW_RENDERFULLCONTENT) so only the target window is
captured — never desktop pixels of whatever covers it. Some applications render blank through
PrintWindow; that is a known platform limitation. Exit codes: 1 usage, 2 missing dependencies,
3 window binding failure, 4 image too large, 5 capture failure.
"""

from __future__ import annotations

import sys

MAX_CAPTURE_PIXELS = 16_000_000


def capture_window(hwnd: int, pid: int, output: str) -> int:
    try:
        import pywinauto  # noqa: F401 - initialize the same DPI awareness as the adapter
        import win32gui
        import win32process
    except ImportError:
        print("pywinauto and pywin32 are required for window capture", file=sys.stderr)
        return 2
    if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd) or win32gui.IsIconic(hwnd):
        print("the target window is gone, hidden or minimised", file=sys.stderr)
        return 3
    if int(win32process.GetWindowThreadProcessId(hwnd)[1]) != int(pid):
        print("the window belongs to a different process", file=sys.stderr)
        return 3
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    if width <= 0 or height <= 0 or width * height > MAX_CAPTURE_PIXELS:
        print(f"the window size {width}x{height} is empty or above the pixel cap", file=sys.stderr)
        return 4

    import ctypes
    from ctypes import wintypes as w

    class BitmapInfo(ctypes.Structure):
        _fields_ = [
            ("size", w.DWORD),
            ("width", w.LONG),
            ("height", w.LONG),
            ("planes", w.WORD),
            ("bit_count", w.WORD),
            ("compression", w.DWORD),
            ("size_image", w.DWORD),
            ("xpels_per_meter", w.LONG),
            ("ypels_per_meter", w.LONG),
            ("clr_used", w.DWORD),
            ("clr_important", w.DWORD),
            ("colors", w.DWORD),
        ]

    gdi = ctypes.WinDLL("gdi32", use_last_error=True)
    user = ctypes.WinDLL("user32", use_last_error=True)

    gdi.CreateCompatibleDC.argtypes = [w.HDC]
    gdi.CreateCompatibleDC.restype = w.HDC
    gdi.CreateDIBSection.argtypes = [w.HDC, ctypes.POINTER(BitmapInfo), w.UINT, ctypes.POINTER(ctypes.c_void_p), w.HANDLE, w.DWORD]
    gdi.CreateDIBSection.restype = w.HBITMAP
    gdi.SelectObject.argtypes = [w.HDC, w.HGDIOBJ]
    gdi.SelectObject.restype = w.HGDIOBJ
    gdi.DeleteObject.argtypes = [w.HGDIOBJ]
    gdi.DeleteObject.restype = w.BOOL
    gdi.DeleteDC.argtypes = [w.HDC]
    gdi.DeleteDC.restype = w.BOOL
    gdi.GdiFlush.argtypes = []
    gdi.GdiFlush.restype = w.BOOL
    user.PrintWindow.argtypes = [w.HWND, w.HDC, w.UINT]
    user.PrintWindow.restype = w.BOOL
    user.GetWindowDC.argtypes = [w.HWND]
    user.GetWindowDC.restype = w.HDC
    user.ReleaseDC.argtypes = [w.HWND, w.HDC]
    user.ReleaseDC.restype = ctypes.c_int
    gdi.BitBlt.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, w.HDC, ctypes.c_int, ctypes.c_int, w.DWORD]
    gdi.BitBlt.restype = w.BOOL

    info = BitmapInfo()
    info.size = ctypes.sizeof(BitmapInfo) - ctypes.sizeof(w.DWORD)
    info.width = width
    info.height = -height  # top-down rows
    info.planes = 1
    info.bit_count = 32
    # compression/size_image/palette fields stay zero: BI_RGB, no palette

    memory = None
    dib = None
    previous = None
    source = None
    try:
        memory = gdi.CreateCompatibleDC(None)
        if not memory:
            print("CreateCompatibleDC failed", file=sys.stderr)
            return 5
        pixels = ctypes.c_void_p()
        dib = gdi.CreateDIBSection(memory, ctypes.byref(info), 0, ctypes.byref(pixels), None, 0)
        if not dib or not pixels.value:
            print("CreateDIBSection failed for the target size", file=sys.stderr)
            return 5
        previous = gdi.SelectObject(memory, dib)
        if not previous:
            print("SelectObject failed for the capture bitmap", file=sys.stderr)
            return 5
        # A window DC captures the visible window directly and avoids PrintWindow's multi-second
        # render wait on virtualized Task Manager/MMC surfaces. PrintWindow remains a fallback for
        # applications whose window DC is unavailable.
        source = user.GetWindowDC(hwnd)
        copied = bool(source and gdi.BitBlt(memory, 0, 0, width, height, source, 0, 0, 0x00CC0020))
        if not copied:
            # 2 = PW_RENDERFULLCONTENT
            copied = bool(user.PrintWindow(hwnd, memory, 2))
        if not copied:
            print("window capture failed", file=sys.stderr)
            return 5
        gdi.GdiFlush()
        from PIL import Image

        Image.frombytes("RGB", (width, height), ctypes.string_at(pixels, width * height * 4), "raw", "BGRX").save(output, "PNG")
    finally:
        if source:
            user.ReleaseDC(hwnd, source)
        if memory and previous:
            gdi.SelectObject(memory, previous)
        if dib:
            gdi.DeleteObject(dib)
        if memory:
            gdi.DeleteDC(memory)
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 3:
        print("usage: python -m grounder_tool.server.uia_capture <hwnd> <pid> <output>", file=sys.stderr)
        return 1
    try:
        return capture_window(int(args[0]), int(args[1]), args[2])
    except Exception as exc:
        print(f"capture failed: {exc}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    sys.exit(main())
