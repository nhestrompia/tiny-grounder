"""Direct SysListView32 row reading through LVM messages with cross-process buffers.

Classic Win32 list views (MMC consoles such as Event Viewer and Services, older Control Panel
applets, many installers) keep every row in the control itself; the UIA tree above them is either
virtualized or missing entirely. Reading rows through these window messages is the same fidelity
as reading what is on screen, at a fraction of the cross-process COM cost: one remote memory
allocation, one struct write per cell, one SendMessageTimeout per cell.

The packing logic is platform-neutral and unit-tested off Windows; the ctypes sender only runs on
Windows and degrades to None on any error so callers can fall back to UIA extraction.
"""
from __future__ import annotations

import struct
from typing import Any

LVM_GETITEMCOUNT = 0x1004
LVM_GETITEMTEXTW = 0x1073
LVM_ENSUREVISIBLE = 0x1013
LVM_GETHEADER = 0x101F
HDM_GETITEMCOUNT = 0x1200
HDM_GETITEMW = 0x120B
HDITEM_TEXT = 0x0002
LVIF_TEXT = 0x0001
SMTO_ABORTIFHUNG = 0x0002
PROCESS_VM_OPERATION = 0x0008
PROCESS_VM_READ = 0x0010
PROCESS_VM_WRITE = 0x0020
PROCESS_QUERY_INFORMATION = 0x0400
MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_RELEASE = 0x8000
PAGE_READWRITE = 0x04

CELL_CHARS = 260
STRUCT_SIZE = 128
TEXT_BYTES = CELL_CHARS * 2
# 64-bit LVITEMW offsets: mask(0) iItem(4) iSubItem(8) state(12) stateMask(16) pszText(24) cchTextMax(32).
# 64-bit HDITEMW offsets: mask(0) cxy(4) pszText(8) hbm(16) cchTextMax(24) fmt(28) lParam(32).


def pack_lvitem(buf: bytearray, item: int, subitem: int, text_ptr: int, chars: int = CELL_CHARS) -> None:
    """Pack the subset of LVITEMW fields a LVM_GETITEMTEXTW send needs, 64-bit layout."""
    struct.pack_into("<IiiI", buf, 0, 1, item, subitem, 0)  # mask=LVIF_TEXT, iItem, iSubItem, state
    struct.pack_into("<I", buf, 16, 0)  # stateMask
    struct.pack_into("<Q", buf, 24, text_ptr)  # pszText
    struct.pack_into("<i", buf, 32, chars)  # cchTextMax


def pack_hditem(buf: bytearray, index_mask: int, text_ptr: int, chars: int = CELL_CHARS) -> None:
    struct.pack_into("<Ii", buf, 0, index_mask, 0)  # mask, cxy
    struct.pack_into("<Q", buf, 8, text_ptr)  # pszText
    struct.pack_into("<Q", buf, 16, 0)  # hbm
    struct.pack_into("<i", buf, 24, chars)  # cchTextMax


def decode_wide(raw: bytes) -> str:
    """Decode one NUL-terminated UTF-16-LE buffer without ever raising.

    The terminator scan must stay on even byte alignment: ASCII text in UTF-16-LE places a zero
    byte after every character, so a naive byte-pair search terminates after the first character.
    """
    end = len(raw) - (len(raw) % 2)
    terminator = end
    for pos in range(0, end, 2):
        if raw[pos] == 0 and raw[pos + 1] == 0:
            terminator = pos
            break
    try:
        return raw[:terminator].decode("utf-16-le", errors="replace")
    except Exception:
        return ""


def is_listview_class(class_name: str) -> bool:
    if class_name in {"SysListView32", "MMCListView"} or class_name.startswith("SysListView32"):
        return True
    # WinForms ListView wraps the same common control under a versioned class name
    # (WindowsForms10.SysListView32.app.0.<hash>); MMC's managed consoles and most .NET
    # tools host their lists this way. It answers the same LVM window messages.
    return "syslistview32" in class_name.casefold()


def _bind_winapi(user32: Any, kernel32: Any) -> None:
    """Declare 64-bit-correct signatures on the Win32 calls this module uses.

    ctypes defaults every undeclared argument and return value to 32-bit c_int, which truncates
    pointers on 64-bit Windows: remote buffer addresses, process handles and message lparams all
    silently lose their high bits. Binding once here is what makes cross-process reads work at all
    on ARM64/x64; the declarations are idempotent because ctypes attribute assignment just replaces
    the same slots.
    """
    import ctypes
    from ctypes import wintypes

    c_ulonglong_p = ctypes.POINTER(ctypes.c_size_t)
    user32.SendMessageTimeoutW.restype = wintypes.BOOL
    user32.SendMessageTimeoutW.argtypes = [
        wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_size_t, wintypes.UINT, wintypes.UINT, c_ulonglong_p,
    ]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.VirtualAllocEx.restype = ctypes.c_void_p
    kernel32.VirtualAllocEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    kernel32.WriteProcessMemory.restype = wintypes.BOOL
    kernel32.WriteProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    kernel32.ReadProcessMemory.restype = wintypes.BOOL
    kernel32.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    kernel32.VirtualFreeEx.restype = wintypes.BOOL
    kernel32.VirtualFreeEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]


def send_message_result(user32: Any, hwnd: int, message: int, wparam: int, lparam: int, timeout_ms: int) -> int | None:
    """SendMessageTimeoutW returning the message result, or None when the send itself failed.

    The WINAPI function returns a BOOL success flag; the receiver's LRESULT answer is written to the
    final out-parameter. Reading the BOOL as the answer is the classic misuse that makes every count
    look like 1, so all callers go through this helper.
    """
    import ctypes
    from ctypes import wintypes

    result = ctypes.c_size_t(0)
    ok = user32.SendMessageTimeoutW(
        wintypes.HWND(hwnd), int(message), int(wparam), int(lparam), SMTO_ABORTIFHUNG, int(timeout_ms), ctypes.byref(result)
    )
    if not ok:
        return None
    return int(result.value)


def ensure_listview_row_visible(hwnd: int, index: int, per_message_ms: int = 150) -> bool:
    """Scroll one SysListView32 row into the visible slice so UIA materializes it.

    Virtualized list views only realize on-screen rows in the UIA tree; direct-read rows beyond
    the fold exist as data but have no clickable backing element. LVM_ENSUREVISIBLE needs no
    cross-process memory — index and the partial-ok flag travel in wparam/lparam directly.
    """
    import ctypes

    if not hwnd or index < 0:
        return False
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        _bind_winapi(user32, kernel32)
        sent = send_message_result(user32, hwnd, LVM_ENSUREVISIBLE, int(index), 0, per_message_ms)
        return sent is not None
    except Exception:
        return False


def read_listview_rows(hwnd: int, *, max_rows: int = 5000, per_message_ms: int = 150) -> dict[str, Any] | None:
    """Read every row of one SysListView32 directly. Windows-only; None on any failure.

    Returns {"columns": [labels], "rows": [[cell, ...], ...], "count": int} or None.
    """
    import ctypes
    from ctypes import wintypes

    if not hwnd:
        return None
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    _bind_winapi(user32, kernel32)
    pid = wintypes.DWORD(0)
    if not user32.GetWindowThreadProcessId(wintypes.HWND(hwnd), ctypes.byref(pid)):
        return None
    access = PROCESS_VM_OPERATION | PROCESS_VM_READ | PROCESS_VM_WRITE | PROCESS_QUERY_INFORMATION
    process = kernel32.OpenProcess(access, False, pid.value)
    if not process:
        return None
    remote = None
    try:
        count_result = send_message_result(user32, hwnd, LVM_GETITEMCOUNT, 0, 0, per_message_ms)
        if count_result is None:
            return None
        count = count_result
        if count <= 0 or count > max_rows:
            return None
        remote = kernel32.VirtualAllocEx(process, None, STRUCT_SIZE + TEXT_BYTES, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE)
        remote = int(remote) if remote else 0
        if not remote:
            return None
        text_ptr = int(remote) + STRUCT_SIZE
        struct_buf = bytearray(STRUCT_SIZE)
        written = ctypes.c_size_t(0)
        read_len = ctypes.c_size_t(0)

        def send_text(item: int, subitem: int) -> str:
            pack_lvitem(struct_buf, item, subitem, text_ptr)
            # zero the remote text buffer so short/absent cells cannot leak the previous cell
            zero = b"\x00" * 4
            kernel32.WriteProcessMemory(process, text_ptr, zero, len(zero), ctypes.byref(written))
            if not kernel32.WriteProcessMemory(process, int(remote), bytes(struct_buf), STRUCT_SIZE, ctypes.byref(written)):
                return ""
            sent = send_message_result(user32, hwnd, LVM_GETITEMTEXTW, item, int(remote), per_message_ms)
            if sent is None:
                return ""
            raw = ctypes.create_string_buffer(TEXT_BYTES)
            if not kernel32.ReadProcessMemory(process, text_ptr, raw, TEXT_BYTES, ctypes.byref(read_len)):
                return ""
            return decode_wide(raw.raw)

        columns = _read_columns(user32, kernel32, process, hwnd, remote, struct_buf, text_ptr, per_message_ms)
        width = max(1, len(columns))
        rows: list[list[str]] = []
        for item in range(count):
            rows.append([send_text(item, sub) for sub in range(width)])
        return {"columns": columns, "rows": rows, "count": count}
    except Exception:
        return None
    finally:
        if remote:
            kernel32.VirtualFreeEx(process, remote, 0, MEM_RELEASE)
        kernel32.CloseHandle(process)


def _read_columns(user32: Any, kernel32: Any, process: Any, hwnd: int, remote: Any, struct_buf: bytearray, text_ptr: int, per_message_ms: int) -> list[str]:
    """Header labels for the list view; empty list when no header control exists."""
    import ctypes
    from ctypes import wintypes

    try:
        header = send_message_result(user32, hwnd, LVM_GETHEADER, 0, 0, per_message_ms)
        if not header:
            return []
        count_result = send_message_result(user32, header, HDM_GETITEMCOUNT, 0, 0, per_message_ms)
        if count_result is None:
            return []
        count = count_result
        if count <= 0 or count > 40:
            return []
        written = ctypes.c_size_t(0)
        read_len = ctypes.c_size_t(0)
        labels: list[str] = []
        for index in range(count):
            pack_hditem(struct_buf, HDITEM_TEXT, text_ptr)
            kernel32.WriteProcessMemory(process, text_ptr, b"\x00" * 4, 4, ctypes.byref(written))
            kernel32.WriteProcessMemory(process, int(remote), bytes(struct_buf), STRUCT_SIZE, ctypes.byref(written))
            sent = send_message_result(user32, header, HDM_GETITEMW, index, int(remote), per_message_ms)
            if sent is None:
                labels.append("")
                continue
            raw = ctypes.create_string_buffer(TEXT_BYTES)
            kernel32.ReadProcessMemory(process, text_ptr, raw, TEXT_BYTES, ctypes.byref(read_len))
            labels.append(decode_wide(raw.raw))
        return labels
    except Exception:
        return []
