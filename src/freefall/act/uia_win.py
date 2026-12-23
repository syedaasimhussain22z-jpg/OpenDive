"""Windows UI Automation element tree reader (zero extra dependencies).

Uses pure ctypes COM calls into `UIAutomationCore.dll` with one cached
`AutomationElementMode_None` snapshot of the foreground window. Every vtable
slot and property ID was verified against Windows SDK 10.0.26100.0
`UIAutomationClient.h`.

Never reads password field values (`IsPassword == True`). Fails soft (returns
`None`) on any error or timeout so pixel-based fallback always keeps working.
"""

from __future__ import annotations

import asyncio
import ctypes
import os
import sys
import threading
import time
import uuid
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from typing import Any

from ..elements import ACTIONABLE, MAX_ELEMENTS, ElementStore, ElementTable
from ..types import DisplayGeometry

# COM constants (UIAutomationClient.h)
_COINIT_MULTITHREADED = 0x0
_CLSCTX_INPROC_SERVER = 0x1
_CLSID_CUIAUTOMATION = "{ff48dba4-60ef-4201-aa87-54103eef594e}"
_IID_IUIAUTOMATION = "{30cbe57d-d9d0-452a-ab13-7ac5ac4825ee}"

_TREE_SCOPE_SUBTREE = 7  # Element(1) | Children(2) | Descendants(4)
_AUTOMATION_ELEMENT_MODE_NONE = 0

# UIA_*PropertyId values
_PROP_BOUNDING_RECT = 30001
_PROP_CONTROL_TYPE = 30003
_PROP_NAME = 30005
_PROP_IS_ENABLED = 30010
_PROP_AUTOMATION_ID = 30011
_PROP_IS_PASSWORD = 30019
_PROP_IS_OFFSCREEN = 30022

_CACHED_PROPS = (
    _PROP_BOUNDING_RECT,
    _PROP_CONTROL_TYPE,
    _PROP_NAME,
    _PROP_IS_ENABLED,
    _PROP_AUTOMATION_ID,
    _PROP_IS_PASSWORD,
    _PROP_IS_OFFSCREEN,
)

# COM vtable slot indices (x64 UIAutomationClient.h)
_VT_RELEASE = 2
_UIA_VT_ELEM_FROM_HWND_BUILD_CACHE = 10
_UIA_VT_GET_CONTROL_VIEW_COND = 18
_UIA_VT_CREATE_CACHE_REQUEST = 20

_CR_VT_ADD_PROPERTY = 3
_CR_VT_PUT_TREE_SCOPE = 7
_CR_VT_PUT_TREE_FILTER = 9
_CR_VT_PUT_AUTOMATION_MODE = 11

_EL_VT_GET_CACHED_CHILDREN = 19
_EL_VT_GET_CACHED_CONTROL_TYPE = 53
_EL_VT_GET_CACHED_NAME = 55
_EL_VT_GET_CACHED_IS_ENABLED = 60
_EL_VT_GET_CACHED_AUTOMATION_ID = 61
_EL_VT_GET_CACHED_IS_PASSWORD = 67
_EL_VT_GET_CACHED_IS_OFFSCREEN = 70
_EL_VT_GET_CACHED_BOUNDING_RECT = 75

_ARR_VT_GET_LENGTH = 3
_ARR_VT_GET_ELEMENT = 4

# UIA ControlTypeId -> Freefall AX role name (matching elements.ACTIONABLE)
_CONTROL_ROLES: dict[int, str] = {
    50000: "AXButton",
    50002: "AXCheckBox",
    50003: "AXComboBox",
    50004: "AXTextField",
    50005: "AXLink",
    50007: "AXRow",
    50011: "AXMenuItem",
    50013: "AXRadioButton",
    50015: "AXSlider",
    50016: "AXIncrementor",
    50019: "AXTab",
    50020: "AXStaticText",
    50024: "AXRow",
    50029: "AXCell",
    50030: "AXTextArea",
    50031: "AXMenuButton",
}

_MAX_NODES_VISITED = 700
_WIN_MAX_ELEMENTS = 90
_MAX_READ_S = 0.55
_tls = threading.local()


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "_GUID":
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


def _vfunc(ptr: ctypes.c_void_p, index: int, restype, *argtypes):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    fn_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return fn_type(vtbl[index])


def _release(ptr: ctypes.c_void_p | None) -> None:
    if ptr and ptr.value:
        try:
            _vfunc(ptr, _VT_RELEASE, ctypes.c_ulong)(ptr)
        except Exception:
            pass


def _get_uia() -> ctypes.c_void_p | None:
    """Thread-local IUIAutomation instance (COM MTA initialized once per thread)."""
    if sys.platform != "win32":
        return None
    cached = getattr(_tls, "uia", None)
    if cached and cached.value:
        return cached
    ole32 = ctypes.windll.ole32
    ole32.CoInitializeEx(None, _COINIT_MULTITHREADED)
    clsid = _GUID.from_str(_CLSID_CUIAUTOMATION)
    iid = _GUID.from_str(_IID_IUIAUTOMATION)
    p_uia = ctypes.c_void_p()
    hr = ole32.CoCreateInstance(
        ctypes.byref(clsid), None, _CLSCTX_INPROC_SERVER, ctypes.byref(iid), ctypes.byref(p_uia)
    )
    if hr != 0 or not p_uia.value:
        return None
    _tls.uia = p_uia
    return p_uia


def _bstr_to_str(oleaut32, bstr_val: ctypes.c_void_p) -> str:
    if not bstr_val.value:
        return ""
    try:
        text = ctypes.wstring_at(bstr_val.value)
        return " ".join(text.split())[:120]
    except Exception:
        return ""
    finally:
        oleaut32.SysFreeString(bstr_val)


_PROTECTED_WIN_CLASSES = frozenset({
    "TkTopLevel",
    "TkChild",
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "ConsoleWindowClass",
    "CASCADIA_HOSTING_WINDOW_CLASS",
})
_last_non_protected_hwnd: int = 0
_OWN_PID_SET: set[int] = {os.getpid()}

if sys.platform == "win32":
    ctypes.windll.user32.GetForegroundWindow.restype = wintypes.HWND


def _is_protected_hwnd(hwnd: int) -> bool:
    if sys.platform != "win32" or not hwnd:
        return False
    u32 = ctypes.windll.user32
    cls_buf = ctypes.create_unicode_buffer(256)
    u32.GetClassNameW(hwnd, cls_buf, 256)
    if (cls_buf.value or "") in _PROTECTED_WIN_CLASSES:
        return True
    pid = wintypes.DWORD(0)
    u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if pid.value and int(pid.value) in _OWN_PID_SET:
        return True
    return False


def read_foreground_elements(
    display: DisplayGeometry,
    frame_w: int,
    frame_h: int,
    frame_seq: int,
    *,
    max_nodes: int = _MAX_NODES_VISITED,
    max_elements: int = _WIN_MAX_ELEMENTS,
    time_budget_s: float = _MAX_READ_S,
) -> ElementTable | None:
    """Snapshot actionable UI Automation elements of the foreground window
    mapped into frame pixel coordinates. Returns None on error or empty tree."""
    global _last_non_protected_hwnd
    if sys.platform != "win32" or frame_w <= 0 or frame_h <= 0:
        return None
    if display.width_pt <= 0 or display.height_pt <= 0:
        return None

    user32 = ctypes.windll.user32
    oleaut32 = ctypes.windll.oleaut32
    oleaut32.SysFreeString.argtypes = [ctypes.c_void_p]

    hwnd = int(user32.GetForegroundWindow() or 0)
    if not hwnd or _is_protected_hwnd(hwnd):
        if _last_non_protected_hwnd and user32.IsWindow(_last_non_protected_hwnd) and user32.IsWindowVisible(_last_non_protected_hwnd):
            hwnd = _last_non_protected_hwnd
        else:
            return None
    else:
        _last_non_protected_hwnd = hwnd
    uia = _get_uia()
    if uia is None:
        return None

    deadline = time.monotonic() + time_budget_s
    cache_req = ctypes.c_void_p()
    cond = ctypes.c_void_p()
    root_el = ctypes.c_void_p()

    try:
        hr = _vfunc(uia, _UIA_VT_CREATE_CACHE_REQUEST, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
            uia, ctypes.byref(cache_req)
        )
        if hr != 0 or not cache_req.value:
            return None

        add_prop = _vfunc(cache_req, _CR_VT_ADD_PROPERTY, ctypes.c_long, ctypes.c_int)
        for pid in _CACHED_PROPS:
            add_prop(cache_req, pid)
        _vfunc(cache_req, _CR_VT_PUT_TREE_SCOPE, ctypes.c_long, ctypes.c_int)(cache_req, _TREE_SCOPE_SUBTREE)
        _vfunc(cache_req, _CR_VT_PUT_AUTOMATION_MODE, ctypes.c_long, ctypes.c_int)(
            cache_req, _AUTOMATION_ELEMENT_MODE_NONE
        )

        hr = _vfunc(uia, _UIA_VT_GET_CONTROL_VIEW_COND, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
            uia, ctypes.byref(cond)
        )
        if hr == 0 and cond.value:
            _vfunc(cache_req, _CR_VT_PUT_TREE_FILTER, ctypes.c_long, ctypes.c_void_p)(cache_req, cond)

        hr = _vfunc(
            uia,
            _UIA_VT_ELEM_FROM_HWND_BUILD_CACHE,
            ctypes.c_long,
            wintypes.HWND,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )(uia, wintypes.HWND(hwnd), cache_req, ctypes.byref(root_el))
        if hr != 0 or not root_el.value:
            return None

        sx = frame_w / display.width_pt
        sy = frame_h / display.height_pt
        ox, oy = display.x, display.y

        actionable_items: list[dict[str, Any]] = []
        passive_items: list[dict[str, Any]] = []
        seen: set[tuple[str, str, int, int]] = set()
        queue: deque[tuple[ctypes.c_void_p, bool]] = deque([(root_el, False)])
        root_el = ctypes.c_void_p()  # ownership transferred to queue
        visited = 0
        truncated = False

        try:
            while queue:
                if visited >= max_nodes or time.monotonic() >= deadline:
                    truncated = True
                    break
                el, under_pw = queue.popleft()
                visited += 1
                try:
                    # ControlType
                    ct = ctypes.c_int(0)
                    _vfunc(el, _EL_VT_GET_CACHED_CONTROL_TYPE, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(
                        el, ctypes.byref(ct)
                    )
                    # IsPassword (never inspect password field or children values)
                    is_pw = wintypes.BOOL(0)
                    _vfunc(el, _EL_VT_GET_CACHED_IS_PASSWORD, ctypes.c_long, ctypes.POINTER(wintypes.BOOL))(
                        el, ctypes.byref(is_pw)
                    )
                    pw_branch = under_pw or bool(is_pw.value)

                    # IsOffscreen
                    off = wintypes.BOOL(0)
                    _vfunc(el, _EL_VT_GET_CACHED_IS_OFFSCREEN, ctypes.c_long, ctypes.POINTER(wintypes.BOOL))(
                        el, ctypes.byref(off)
                    )
                    if not off.value:
                        role = _CONTROL_ROLES.get(ct.value)
                        if role is not None and not pw_branch:
                            rc = _RECT()
                            hr_rc = _vfunc(
                                el,
                                _EL_VT_GET_CACHED_BOUNDING_RECT,
                                ctypes.c_long,
                                ctypes.POINTER(_RECT),
                            )(el, ctypes.byref(rc))
                            if hr_rc == 0 and rc.right > rc.left and rc.bottom > rc.top:
                                x = int(round((rc.left - ox) * sx))
                                y = int(round((rc.top - oy) * sy))
                                w = max(1, int(round((rc.right - rc.left) * sx)))
                                h = max(1, int(round((rc.bottom - rc.top) * sy)))
                                cx, cy = x + w // 2, y + h // 2
                                if 0 <= cx < frame_w and 0 <= cy < frame_h:
                                    name_b = ctypes.c_void_p()
                                    _vfunc(
                                        el,
                                        _EL_VT_GET_CACHED_NAME,
                                        ctypes.c_long,
                                        ctypes.POINTER(ctypes.c_void_p),
                                    )(el, ctypes.byref(name_b))
                                    name = _bstr_to_str(oleaut32, name_b)

                                    if name or role in ("AXTextField", "AXComboBox", "AXSlider"):
                                        en = wintypes.BOOL(1)
                                        _vfunc(
                                            el,
                                            _EL_VT_GET_CACHED_IS_ENABLED,
                                            ctypes.c_long,
                                            ctypes.POINTER(wintypes.BOOL),
                                        )(el, ctypes.byref(en))

                                        key = (role, name.lower(), cx // 6, cy // 6)
                                        if key not in seen:
                                            seen.add(key)
                                            entry: dict[str, Any] = {
                                                "role": role,
                                                "x": x,
                                                "y": y,
                                                "w": w,
                                                "h": h,
                                            }
                                            if name:
                                                entry["title"] = name
                                            if not en.value:
                                                entry["enabled"] = False
                                            if role in ACTIONABLE:
                                                actionable_items.append(entry)
                                            else:
                                                passive_items.append(entry)

                    # Enqueue cached children
                    if len(actionable_items) < max_elements and not pw_branch:
                        children = ctypes.c_void_p()
                        hr_ch = _vfunc(
                            el, _EL_VT_GET_CACHED_CHILDREN, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p)
                        )(el, ctypes.byref(children))
                        if hr_ch == 0 and children.value:
                            try:
                                length = ctypes.c_int(0)
                                _vfunc(
                                    children, _ARR_VT_GET_LENGTH, ctypes.c_long, ctypes.POINTER(ctypes.c_int)
                                )(children, ctypes.byref(length))
                                get_el = _vfunc(
                                    children,
                                    _ARR_VT_GET_ELEMENT,
                                    ctypes.c_long,
                                    ctypes.c_int,
                                    ctypes.POINTER(ctypes.c_void_p),
                                )
                                for i in range(max(0, length.value)):
                                    child = ctypes.c_void_p()
                                    if get_el(children, i, ctypes.byref(child)) == 0 and child.value:
                                        queue.append((child, pw_branch))
                            finally:
                                _release(children)
                finally:
                    _release(el)
        finally:
            while queue:
                rem, _ = queue.popleft()
                _release(rem)

        items = (actionable_items + passive_items)[:max_elements]
        if not items:
            return None
        elements = {i + 1: item for i, item in enumerate(items)}
        table_id = f"uia-{frame_seq}-{hwnd & 0xFFFF:x}"
        return ElementTable(
            table=table_id,
            frame_seq=frame_seq,
            width=frame_w,
            height=frame_h,
            elements=elements,
            truncated=truncated or (len(actionable_items) + len(passive_items) > max_elements),
        )
    except Exception:
        return None
    finally:
        _release(root_el)
        _release(cond)
        _release(cache_req)


class WindowsElementStore(ElementStore):
    """On-demand Windows UI Automation ElementStore for the Python CLI."""

    def __init__(self, display: DisplayGeometry) -> None:
        super().__init__()
        self.display = display
        # One dedicated worker thread prevents timed-out UIA COM reads from
        # piling up threads in the default asyncio executor.
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="uia")

    async def wait_for(self, seq: int, width: int, height: int, timeout: float = 0.6) -> ElementTable | None:
        cur = self.latest
        if cur is not None and cur.frame_seq == seq and cur.fits(width, height):
            return cur
        budget = max(timeout, 0.6)
        try:
            async with asyncio.timeout(budget):
                table = await asyncio.get_running_loop().run_in_executor(
                    self._pool, read_foreground_elements, self.display, width, height, seq
                )
        except Exception:
            return None
        if table is not None and len(table) > 0:
            self.put(table)
            return table
        return None
