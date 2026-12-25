"""
win32_bridge.py - Pure ctypes Win32 API Bridge for External TC4 Research Assistant.

Features:
- Per-Monitor-V2 DPI awareness initialized on import.
- 1ms High-Precision Windows multimedia timer (winmm.timeBeginPeriod/timeEndPeriod) + precise_sleep.
- Top-level window enumeration, foreground tracking, & Minecraft window auto-detection.
- Leak-free GDI BitBlt full-client AND cropped table/subrect screen captures (OpenGL/LWJGL2-safe).
- Multi-monitor-safe SendInput instant/smooth mouse movement, stationary rapid clicking, & fast drag-and-drop.
- Instant abort controller (ESC / F9 / user mouse-jerk / window focus loss) with guaranteed mouse-up.
- Leak-free Win32 UpdateLayeredWindow (ULW_ALPHA, 32-bit premultiplied BGRA DIB) click-through overlay window.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import math
import random
import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Dict, List, Optional, Tuple

from PIL import Image, ImageGrab

# =============================================================================
# DPI Awareness (Must execute early before any GUI/coordinate calls)
# =============================================================================

_DPI_INITIALIZED = False


def init_dpi_awareness() -> None:
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED:
        return
    _DPI_INITIALIZED = True
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        u32 = ctypes.windll.user32
        u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        u32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        # PROCESS_PER_MONITOR_DPI_AWARE = 2
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


init_dpi_awareness()

# =============================================================================
# Win32 Constants & Structs
# =============================================================================

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32
kernel32 = ctypes.windll.kernel32
winmm = ctypes.windll.winmm

ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32
LONG_PTR = ctypes.c_int64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_int32
LRESULT = LONG_PTR
WPARAM = ULONG_PTR
LPARAM = LONG_PTR

# Virtual-Key codes
VK_ESCAPE = 0x1B
VK_F7 = 0x76
VK_F8 = 0x77
VK_F9 = 0x78
VK_LBUTTON = 0x01

# SendInput mouse flags
INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

# GetSystemMetrics
SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

# Window Styles & Extended Styles
GWL_EXSTYLE = -20
WS_POPUP = 0x80000000
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

# UpdateLayeredWindow / Alpha Blend
ULW_ALPHA = 0x00000002
AC_SRC_OVER = 0x00
AC_SRC_ALPHA = 0x01

# SetWindowPos / ShowWindow / GetAncestor
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SW_RESTORE = 9
HWND_TOPMOST = ctypes.c_void_p(-1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
GA_ROOT = 2

# GDI BitBlt
SRCCOPY = 0x00CC0020
BI_RGB = 0
DIB_RGB_COLORS = 0


class POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", wintypes.LONG), ("cy", wintypes.LONG)]


class RECT(ctypes.Structure):
    _fields_ = [
        ("left", wintypes.LONG),
        ("top", wintypes.LONG),
        ("right", wintypes.LONG),
        ("bottom", wintypes.LONG),
    ]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", MOUSEINPUT),
        ("ki", KEYBDINPUT),
        ("hi", HARDWAREINPUT),
    ]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [
        ("type", wintypes.DWORD),
        ("u", _INPUT_UNION),
    ]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", BITMAPINFOHEADER),
        ("bmiColors", wintypes.DWORD * 3),
    ]


WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, WPARAM, LPARAM)


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


# Configure explicit ctypes prototypes for 64-bit pointer safety
winmm.timeBeginPeriod.argtypes = [wintypes.UINT]
winmm.timeBeginPeriod.restype = wintypes.UINT
winmm.timeEndPeriod.argtypes = [wintypes.UINT]
winmm.timeEndPeriod.restype = wintypes.UINT

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE

user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT
user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
user32.SetCursorPos.argtypes = [ctypes.c_int, ctypes.c_int]
user32.SetCursorPos.restype = wintypes.BOOL
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
user32.GetAncestor.restype = wintypes.HWND
user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL
user32.IsWindowVisible.argtypes = [wintypes.HWND]
user32.IsWindowVisible.restype = wintypes.BOOL
user32.IsIconic.argtypes = [wintypes.HWND]
user32.IsIconic.restype = wintypes.BOOL
user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
user32.GetClientRect.restype = wintypes.BOOL
user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(POINT)]
user32.ClientToScreen.restype = wintypes.BOOL
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL
user32.SetWindowPos.argtypes = [
    wintypes.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
user32.SetWindowPos.restype = wintypes.BOOL
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
user32.ReleaseDC.restype = ctypes.c_int
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, WPARAM, LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p,
]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.UpdateLayeredWindow.argtypes = [
    wintypes.HWND,
    wintypes.HDC,
    ctypes.POINTER(POINT),
    ctypes.POINTER(SIZE),
    wintypes.HDC,
    ctypes.POINTER(POINT),
    wintypes.COLORREF,
    ctypes.POINTER(BLENDFUNCTION),
    wintypes.DWORD,
]
user32.UpdateLayeredWindow.restype = wintypes.BOOL

gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.CreateDIBSection.argtypes = [
    wintypes.HDC,
    ctypes.POINTER(BITMAPINFO),
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE,
    wintypes.DWORD,
]
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.BitBlt.argtypes = [
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD,
]
gdi32.BitBlt.restype = wintypes.BOOL
gdi32.GetDIBits.argtypes = [
    wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
    ctypes.c_void_p, ctypes.POINTER(BITMAPINFO), wintypes.UINT,
]
gdi32.GetDIBits.restype = ctypes.c_int
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteObject.restype = wintypes.BOOL
gdi32.DeleteDC.argtypes = [wintypes.HDC]
gdi32.DeleteDC.restype = wintypes.BOOL

if hasattr(user32, "GetWindowLongPtrW"):
    _GetWindowLongPtr = user32.GetWindowLongPtrW
    _SetWindowLongPtr = user32.SetWindowLongPtrW
else:
    _GetWindowLongPtr = user32.GetWindowLongW
    _SetWindowLongPtr = user32.SetWindowLongW
_GetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int]
_GetWindowLongPtr.restype = LONG_PTR
_SetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int, LONG_PTR]
_SetWindowLongPtr.restype = LONG_PTR


# =============================================================================
# High-Precision 1ms Windows Timer & Precise Sleep
# =============================================================================

_TIMER_LOCK = threading.Lock()
_TIMER_REFCOUNT = 0


class HighPrecisionTimer:
    """
    Re-entrant, thread-safe context manager enabling 1ms Windows scheduler resolution
    via winmm.timeBeginPeriod(1) / timeEndPeriod(1) so short sleeps are never quantized to 15.6ms.
    """

    def __init__(self, period_ms: int = 1):
        self.period_ms = max(1, int(period_ms))
        self._active = False

    def __enter__(self) -> "HighPrecisionTimer":
        global _TIMER_REFCOUNT
        with _TIMER_LOCK:
            if _TIMER_REFCOUNT == 0:
                try:
                    winmm.timeBeginPeriod(self.period_ms)
                except Exception:
                    pass
            _TIMER_REFCOUNT += 1
            self._active = True
        return self

    def __exit__(self, _exc_type, _exc_val, _exc_tb) -> None:
        global _TIMER_REFCOUNT
        if not self._active:
            return
        with _TIMER_LOCK:
            self._active = False
            _TIMER_REFCOUNT = max(0, _TIMER_REFCOUNT - 1)
            if _TIMER_REFCOUNT == 0:
                try:
                    winmm.timeEndPeriod(self.period_ms)
                except Exception:
                    pass


def precise_sleep(
    seconds: float,
    abort_ctrl: Optional["AbortController"] = None,
    check_mouse_jerk: bool = True,
) -> None:
    """
    Sub-millisecond accurate sleep with continuous abort checking:
    sleeps coarsely while >2.0ms remains, then yields/spins the final ~1.5ms via perf_counter().
    """
    if seconds <= 0.0:
        if abort_ctrl:
            abort_ctrl.check(check_mouse_jerk=check_mouse_jerk)
        return
    end = time.perf_counter() + seconds
    while True:
        if abort_ctrl:
            abort_ctrl.check(check_mouse_jerk=check_mouse_jerk)
        rem = end - time.perf_counter()
        if rem <= 0.0:
            break
        if rem > 0.0022:
            time.sleep(min(0.008, rem - 0.0015))
        else:
            time.sleep(0)


# =============================================================================
# Exceptions & Window Models
# =============================================================================

class AutomationAborted(Exception):
    """Raised immediately when user presses ESC/F9, jerks mouse, or switches window."""


@dataclass
class WindowInfo:
    hwnd: int
    title: str
    class_name: str
    left: int
    top: int
    width: int
    height: int
    is_minecraft_candidate: bool = False

    @property
    def label(self) -> str:
        prefix = "[MC] " if self.is_minecraft_candidate else ""
        short_title = self.title if len(self.title) <= 46 else self.title[:43] + "..."
        return f"{prefix}{short_title} ({self.width}x{self.height})"


# =============================================================================
# Window Enumeration & Geometry
# =============================================================================

_MC_CLASS_HINTS = ("lwjgl", "glfw")
_MC_TITLE_HINTS = (
    "minecraft",
    "thaumcraft",
    "gtnh",
    "gregtech",
    "1.7.10",
    "forge",
    "ftb",
    "mystic",
)


def is_window_valid(hwnd: int) -> bool:
    return bool(hwnd and user32.IsWindow(hwnd) and user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd))


def get_foreground_window() -> int:
    return int(user32.GetForegroundWindow() or 0)


def get_root_hwnd(hwnd: int) -> int:
    if not hwnd:
        return 0
    return int(user32.GetAncestor(hwnd, GA_ROOT) or hwnd)


def get_client_rect_screen(hwnd: int) -> Optional[Tuple[int, int, int, int]]:
    """Return (left, top, width, height) of hwnd's client area in physical screen pixels."""
    if not hwnd or not user32.IsWindow(hwnd):
        return None
    rc = RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rc)):
        return None
    w = rc.right - rc.left
    h = rc.bottom - rc.top
    if w <= 0 or h <= 0:
        return None
    pt = POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(pt)):
        return None
    return (pt.x, pt.y, w, h)


def get_window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def get_window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def list_windows(exclude_hwnds: Optional[set] = None) -> List[WindowInfo]:
    """Enumerate all visible, non-minimized top-level windows with valid client areas."""
    exclude = exclude_hwnds or set()
    found: List[WindowInfo] = []

    ENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _callback(hwnd: int, _lparam: int) -> bool:
        if hwnd in exclude:
            return True
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        title = get_window_title(hwnd).strip()
        if not title:
            return True
        if "神秘时代4" in title or "TC4 Research" in title:
            return True
        rect = get_client_rect_screen(hwnd)
        if not rect:
            return True
        left, top, w, h = rect
        if w < 255 or h < 255:
            return True
        cls = get_window_class(hwnd)
        cls_low = cls.lower()
        title_low = title.lower()
        is_mc = any(k in cls_low for k in _MC_CLASS_HINTS) or any(k in title_low for k in _MC_TITLE_HINTS)
        found.append(WindowInfo(hwnd, title, cls, left, top, w, h, is_mc))
        return True

    user32.EnumWindows(ENUMPROC(_callback), 0)
    found.sort(key=lambda wi: (not wi.is_minecraft_candidate, wi.title.lower()))
    return found


def find_minecraft_windows(exclude_hwnds: Optional[set] = None) -> List[WindowInfo]:
    return [w for w in list_windows(exclude_hwnds) if w.is_minecraft_candidate]


def is_foreground(hwnd: int) -> bool:
    return bool(hwnd and user32.GetForegroundWindow() == hwnd)


def bring_to_front(hwnd: int, wait_s: float = 0.25) -> bool:
    """Attempt to restore and focus the target window."""
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    try:
        user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    deadline = time.perf_counter() + wait_s
    while time.perf_counter() < deadline:
        if is_foreground(hwnd):
            return True
        time.sleep(0.01)
    return is_foreground(hwnd)


# =============================================================================
# Fast Client-Area & Cropped Region Screenshots (GDI BitBlt + ImageGrab Fallback)
# =============================================================================

def capture_region(left: int, top: int, width: int, height: int) -> Image.Image:
    """Capture a screen rectangle in physical pixels via GDI BitBlt (fast & OpenGL-safe)."""
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid capture size: {width}x{height}")

    hdc_screen = None
    hdc_mem = None
    hbm = None
    old_obj = None
    try:
        hdc_screen = user32.GetDC(0)
        if not hdc_screen:
            raise OSError("GetDC(0) returned NULL")
        hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
        if not hdc_mem:
            raise OSError("CreateCompatibleDC failed")
        hbm = gdi32.CreateCompatibleBitmap(hdc_screen, width, height)
        if not hbm:
            raise OSError("CreateCompatibleBitmap failed")
        old_obj = gdi32.SelectObject(hdc_mem, hbm)
        if not gdi32.BitBlt(hdc_mem, 0, 0, width, height, hdc_screen, left, top, SRCCOPY):
            raise OSError("BitBlt failed")

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # Top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB

        buf = ctypes.create_string_buffer(width * height * 4)
        rows = gdi32.GetDIBits(hdc_mem, hbm, 0, height, buf, ctypes.byref(bmi), DIB_RGB_COLORS)
        if rows != height:
            raise OSError(f"GetDIBits returned {rows} != {height}")

        return Image.frombuffer("RGB", (width, height), buf.raw, "raw", "BGRX", 0, 1).copy()
    except Exception:
        return ImageGrab.grab(bbox=(left, top, left + width, top + height), all_screens=True).convert("RGB")
    finally:
        if hdc_mem and old_obj:
            gdi32.SelectObject(hdc_mem, old_obj)
        if hbm:
            gdi32.DeleteObject(hbm)
        if hdc_mem:
            gdi32.DeleteDC(hdc_mem)
        if hdc_screen:
            user32.ReleaseDC(0, hdc_screen)


def capture_client(hwnd: int) -> Tuple[Image.Image, Tuple[int, int, int, int]]:
    """Capture exact client area of hwnd. Returns (PIL RGB Image, (left, top, width, height))."""
    rect = get_client_rect_screen(hwnd)
    if not rect:
        raise OSError("无法获取目标窗口客户区坐标（窗口可能已关闭或最小化）")
    left, top, w, h = rect
    img = capture_region(left, top, w, h)
    return img, rect


def _resolve_geom_client_rect(hwnd: int, geom: Any) -> Tuple[int, int, int, int]:
    """
    Resolve the (left, top, width, height) screen rectangle for `geom`:
    - If `geom` is a full-client geometry, refresh from GetClientRect so window drags are tracked.
    - If `geom` is already a cropped `sub_geom` returned by `capture_table_region`, keep its own
      cropped screen origin so callers NEVER double-shift back to the window's top-left corner!
    """
    rect = get_client_rect_screen(hwnd)
    if rect is not None and rect[2] == geom.client_width and rect[3] == geom.client_height:
        return rect
    return (geom.client_left, geom.client_top, geom.client_width, geom.client_height)


def capture_table_region(
    hwnd: int,
    geom: Any,
    margin_px: int = 2,
) -> Tuple[Image.Image, Any]:
    """
    Capture ONLY the physical pixel rectangle covering the 255x255 Research Table GUI
    (instead of the whole 1080p/1440p monitor).
    Returns (cropped_rgb_image, shifted_TableGeometry) so vision functions work directly on it!
    Safe for both full-client `geom` and already-cropped `sub_geom`.
    """
    c_left, c_top, c_w, c_h = _resolve_geom_client_rect(hwnd, geom)

    x0 = max(0, int(math.floor(geom.origin_x)) - margin_px)
    y0 = max(0, int(math.floor(geom.origin_y)) - margin_px)
    x1 = min(c_w, int(math.ceil(geom.origin_x + 255.0 * geom.scale_x)) + margin_px)
    y1 = min(c_h, int(math.ceil(geom.origin_y + 255.0 * geom.scale_y)) + margin_px)
    rw = max(1, x1 - x0)
    rh = max(1, y1 - y0)

    img = capture_region(c_left + x0, c_top + y0, rw, rh)
    sub_geom = replace(
        geom,
        client_left=c_left + x0,
        client_top=c_top + y0,
        client_width=rw,
        client_height=rh,
        origin_x=geom.origin_x - x0,
        origin_y=geom.origin_y - y0,
    )
    return img, sub_geom


def capture_gui_subrect(
    hwnd: int,
    geom: Any,
    ux: float,
    uy: float,
    uw: float,
    uh: float,
) -> Image.Image:
    """
    Capture ONLY a tiny GUI sub-rectangle (ux, uy, uw, uh) in physical screen pixels via BitBlt
    (e.g., 24x8 pagination arrow or 90x130 palette zone -> <1ms!).
    Safe for both full-client `geom` and already-cropped `sub_geom`.
    """
    c_left, c_top, _c_w, _c_h = _resolve_geom_client_rect(hwnd, geom)
    cx0, cy0 = geom.gui_to_client(ux, uy)
    cx1, cy1 = geom.gui_to_client(ux + uw, uy + uh)
    sx0 = c_left + int(math.floor(cx0))
    sy0 = c_top + int(math.floor(cy0))
    sx1 = c_left + int(math.ceil(cx1))
    sy1 = c_top + int(math.ceil(cy1))
    return capture_region(sx0, sy0, max(1, sx1 - sx0), max(1, sy1 - sy0))


# =============================================================================
# Keyboard / Hotkey / Abort Controller
# =============================================================================

def is_key_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def get_cursor_pos() -> Tuple[int, int]:
    pt = POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return (pt.x, pt.y)


class GlobalHotkeyPoller:
    """Non-blocking global hotkey detector catching both held rising-edges and fast taps (<45ms)."""

    def __init__(self, key_map: Dict[int, str]):
        self._key_map = dict(key_map)
        self._prev_state: Dict[int, bool] = {}
        # Clear any stale LSB toggle bits from keypresses before the poller started
        for vk in key_map:
            self._prev_state[vk] = bool(user32.GetAsyncKeyState(vk) & 0x8000)

    def poll(self) -> List[str]:
        triggered: List[str] = []
        for vk, name in self._key_map.items():
            state = user32.GetAsyncKeyState(vk)
            down = bool(state & 0x8000)
            was_tapped = bool(state & 0x0001)
            prev = self._prev_state.get(vk, False)
            if (down and not prev) or (was_tapped and not prev):
                triggered.append(name)
            self._prev_state[vk] = down
        return triggered


class AbortController:
    """
    Safety guard checked continuously during mouse automation:
    - Manual cancel event
    - ESC or F9 key press
    - Target Minecraft window loses focus
    - User manually jerks/moves mouse away from expected automation cursor position
      (debounced over 2 consecutive samples so async SendInput lag or tiny jitter never false-aborts!)
    """

    def __init__(
        self,
        cancel_event: Optional[threading.Event] = None,
        target_hwnd: Optional[int] = None,
        check_focus: bool = True,
        jerk_threshold_px: int = 96,
    ):
        self.cancel_event = cancel_event or threading.Event()
        self.target_hwnd = target_hwnd
        self.check_focus = check_focus
        self.jerk_threshold_px = jerk_threshold_px
        self._expected_pos: Optional[Tuple[int, int]] = None
        self._aborted_reason: Optional[str] = None
        self._jerk_strikes: int = 0
        self._move_grace_until: float = 0.0

    def set_expected_pos(self, x: int, y: int, grace_s: float = 0.045) -> None:
        self._expected_pos = (int(x), int(y))
        self._jerk_strikes = 0
        if grace_s > 0.0:
            self._move_grace_until = max(self._move_grace_until, time.perf_counter() + grace_s)

    def clear_expected_pos(self) -> None:
        self._expected_pos = None
        self._jerk_strikes = 0
        self._move_grace_until = 0.0

    def request_abort(self, reason: str = "用户手动停止") -> None:
        self._aborted_reason = reason
        self.cancel_event.set()

    def check(self, check_mouse_jerk: bool = True) -> None:
        if self.cancel_event.is_set():
            raise AutomationAborted(self._aborted_reason or "已停止执行")
        if is_key_down(VK_ESCAPE):
            self._aborted_reason = "检测到 ESC 按键，已紧急中断"
            self.cancel_event.set()
            raise AutomationAborted(self._aborted_reason)
        if is_key_down(VK_F9):
            self._aborted_reason = "检测到 F9 按键，已紧急中断"
            self.cancel_event.set()
            raise AutomationAborted(self._aborted_reason)
        if self.check_focus and self.target_hwnd and not is_foreground(self.target_hwnd):
            self._aborted_reason = "Minecraft 窗口失去焦点，已安全中止"
            self.cancel_event.set()
            raise AutomationAborted(self._aborted_reason)
        if check_mouse_jerk and self._expected_pos is not None:
            # Skip jerk check during brief async SendInput commit grace window
            if time.perf_counter() < self._move_grace_until:
                return
            cx, cy = get_cursor_pos()
            ex, ey = self._expected_pos
            delta = math.hypot(cx - ex, cy - ey)
            if delta > self.jerk_threshold_px:
                self._jerk_strikes += 1
                # Huge deliberate jerk (>220px) aborts immediately; moderate drift waits 2nd confirmation
                if delta > 220.0 or self._jerk_strikes >= 2:
                    self._aborted_reason = f"检测到用户手动移动鼠标（偏移 {int(round(delta))}px），已立即交还控制权"
                    self.cancel_event.set()
                    raise AutomationAborted(self._aborted_reason)
            else:
                self._jerk_strikes = 0

    def sleep(self, seconds: float, check_mouse_jerk: bool = True) -> None:
        precise_sleep(seconds, abort_ctrl=self, check_mouse_jerk=check_mouse_jerk)


# =============================================================================
# SendInput Mouse Automation (Multi-Monitor + LWJGL2 Safe + Turbo Speed)
# =============================================================================

def _screen_to_abs(x: int, y: int) -> Tuple[int, int]:
    vx = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    vy = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    vw = max(1, user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
    vh = max(1, user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
    nx = int(round((x - vx) * 65535.0 / max(1, vw - 1)))
    ny = int(round((y - vy) * 65535.0 / max(1, vh - 1)))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def _send_mouse_input(dx: int, dy: int, flags: int) -> None:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx=dx, dy=dy, mouseData=0, dwFlags=flags, time=0, dwExtraInfo=0)
    user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))


def mouse_move_instant(x: int, y: int, sync_wait_s: float = 0.010) -> None:
    tx, ty = int(round(x)), int(round(y))
    nx, ny = _screen_to_abs(tx, ty)
    _send_mouse_input(nx, ny, MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK)
    if sync_wait_s > 0.0:
        # Wait briefly for Windows async SendInput queue to actually update GetCursorPos()
        deadline = time.perf_counter() + sync_wait_s
        half = time.perf_counter() + min(0.004, sync_wait_s * 0.5)
        synced = False
        while time.perf_counter() < deadline:
            cx, cy = get_cursor_pos()
            if abs(cx - tx) <= 4 and abs(cy - ty) <= 4:
                synced = True
                break
            if time.perf_counter() >= half and not synced:
                # Fallback sync position update if raw SendInput lags behind window input loop
                try:
                    user32.SetCursorPos(tx, ty)
                except Exception:
                    pass
                half = deadline + 1.0
            time.sleep(0.0005)


def mouse_left_down() -> None:
    _send_mouse_input(0, 0, MOUSEEVENTF_LEFTDOWN)


def mouse_left_up() -> None:
    _send_mouse_input(0, 0, MOUSEEVENTF_LEFTUP)


def mouse_release_if_pressed() -> None:
    """Safety helper called on abort so left mouse button is never stuck down."""
    try:
        mouse_left_up()
    except Exception:
        pass


def move_smooth(
    target_x: int,
    target_y: int,
    duration: float = 0.0,
    abort_ctrl: Optional[AbortController] = None,
    humanize: bool = False,
) -> None:
    """Move cursor from current position to (target_x, target_y). Instant warp when duration <= 0.001."""
    tx, ty = int(round(target_x)), int(round(target_y))
    sx, sy = get_cursor_pos()
    dist = math.hypot(tx - sx, ty - sy)
    if abort_ctrl:
        abort_ctrl.check(check_mouse_jerk=False)

    if duration <= 0.001 or dist < 2.0:
        if dist >= 1.0:
            mouse_move_instant(tx, ty)
        if abort_ctrl:
            abort_ctrl.set_expected_pos(tx, ty)
            abort_ctrl.check(check_mouse_jerk=False)
        return

    if duration <= 0.024:
        # Turbo fast drag: 1-2 quick intermediate points so LWJGL2 registers clean pointer motion
        steps = 2
    else:
        steps = max(3, min(32, int(round(duration / 0.008))))

    if humanize and dist > 25.0 and steps >= 4:
        mx, my = (sx + tx) * 0.5, (sy + ty) * 0.5
        perp_x, perp_y = -(ty - sy) / dist, (tx - sx) / dist
        offset = random.uniform(-0.10, 0.10) * min(dist, 160.0)
        cx, cy = mx + perp_x * offset, my + perp_y * offset
    else:
        cx, cy = (sx + tx) * 0.5, (sy + ty) * 0.5

    step_dt = duration / steps
    for i in range(1, steps + 1):
        t = i / steps
        e = t * t * (3.0 - 2.0 * t)
        inv = 1.0 - e
        px = int(round(inv * inv * sx + 2.0 * inv * e * cx + e * e * tx))
        py = int(round(inv * inv * sy + 2.0 * inv * e * cy + e * e * ty))
        if i > 1 and abort_ctrl:
            abort_ctrl.check(check_mouse_jerk=True)
        mouse_move_instant(px, py)
        if abort_ctrl:
            abort_ctrl.set_expected_pos(px, py)
        precise_sleep(step_dt, abort_ctrl=abort_ctrl, check_mouse_jerk=True)

    mouse_move_instant(tx, ty)
    if abort_ctrl:
        abort_ctrl.set_expected_pos(tx, ty)
        abort_ctrl.check(check_mouse_jerk=False)


def click_stationary(
    hold_duration: float = 0.016,
    post_click_delay: float = 0.012,
    abort_ctrl: Optional[AbortController] = None,
) -> None:
    """Click left mouse button at the current cursor position without re-moving."""
    if abort_ctrl:
        abort_ctrl.check(check_mouse_jerk=True)
    mouse_left_down()
    try:
        precise_sleep(hold_duration, abort_ctrl=abort_ctrl)
    finally:
        mouse_left_up()
    precise_sleep(post_click_delay, abort_ctrl=abort_ctrl)


def click_at(
    x: int,
    y: int,
    move_duration: float = 0.0,
    pre_click_delay: float = 0.008,
    hold_duration: float = 0.016,
    post_click_delay: float = 0.012,
    abort_ctrl: Optional[AbortController] = None,
    humanize: bool = False,
) -> None:
    """Move to (x, y) (or stay stationary if already there) and perform an LWJGL2-safe left click."""
    sx, sy = get_cursor_pos()
    already_there = math.hypot(x - sx, y - sy) <= 2.0
    if not already_there:
        move_smooth(x, y, duration=move_duration, abort_ctrl=abort_ctrl, humanize=humanize)
        precise_sleep(pre_click_delay, abort_ctrl=abort_ctrl)
    else:
        if abort_ctrl:
            abort_ctrl.set_expected_pos(int(round(x)), int(round(y)))
            abort_ctrl.check(check_mouse_jerk=False)

    click_stationary(hold_duration=hold_duration, post_click_delay=post_click_delay, abort_ctrl=abort_ctrl)


def drag_and_drop(
    x1: int,
    y1: int,
    x2: int,
    y2: int,
    move_duration: float = 0.0,
    drag_duration: float = 0.016,
    pre_down_delay: float = 0.008,
    down_hold_delay: float = 0.042,
    pre_up_delay: float = 0.022,
    post_up_delay: float = 0.016,
    abort_ctrl: Optional[AbortController] = None,
    humanize: bool = False,
) -> None:
    """
    LWJGL2 / GuiResearchTable-verified drag-and-drop:
    GuiResearchTable.drawScreen polls Mouse.isButtonDown(0) per frame to set `draggedAspect`
    at the source slot, and executes drop on the first frame where button 0 is released at target.
    `down_hold_delay >= 42ms` (>=2.5 frames at 60fps) + `pre_up_delay >= 22ms` guarantee clean pickup & drop.
    """
    move_smooth(x1, y1, duration=move_duration, abort_ctrl=abort_ctrl, humanize=humanize)
    precise_sleep(pre_down_delay, abort_ctrl=abort_ctrl)

    mouse_left_down()
    try:
        precise_sleep(down_hold_delay, abort_ctrl=abort_ctrl)
        move_smooth(x2, y2, duration=drag_duration, abort_ctrl=abort_ctrl, humanize=humanize)
        precise_sleep(pre_up_delay, abort_ctrl=abort_ctrl)
    finally:
        mouse_left_up()

    precise_sleep(post_up_delay, abort_ctrl=abort_ctrl)


# =============================================================================
# Click-Through Layered Per-Pixel Alpha Window (UpdateLayeredWindow / ULW_ALPHA)
# =============================================================================

def make_window_clickthrough(hwnd: int) -> bool:
    """Apply WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE to an overlay hwnd."""
    if not hwnd:
        return False
    try:
        style = _GetWindowLongPtr(hwnd, GWL_EXSTYLE)
        new_style = style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
        _SetWindowLongPtr(hwnd, GWL_EXSTYLE, new_style)
        return True
    except Exception:
        return False


def rgba_image_to_premultiplied_bgra(img: Image.Image) -> bytes:
    """
    Convert a Pillow RGBA image into 32-bit premultiplied BGRA bytes suitable for Win32
    UpdateLayeredWindow (AC_SRC_ALPHA), using C-accelerated Pillow RGBa -> BGRa conversion.
    """
    rgba = img if img.mode == "RGBA" else img.convert("RGBA")
    return rgba.convert("RGBa").tobytes("raw", "BGRa")


@WNDPROC
def _layered_wndproc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
    return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


_LAYERED_CLASS_NAME = "TC4ExternalLayeredOverlayWnd"
_LAYERED_CLASS_REGISTERED = False
_LAYERED_CLASS_LOCK = threading.Lock()


def _ensure_layered_window_class() -> int:
    global _LAYERED_CLASS_REGISTERED
    hinst = kernel32.GetModuleHandleW(None)
    with _LAYERED_CLASS_LOCK:
        if not _LAYERED_CLASS_REGISTERED:
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.style = 0
            wc.lpfnWndProc = _layered_wndproc
            wc.cbClsExtra = 0
            wc.cbWndExtra = 0
            wc.hInstance = hinst
            wc.hIcon = 0
            wc.hCursor = 0
            wc.hbrBackground = 0
            wc.lpszMenuName = None
            wc.lpszClassName = _LAYERED_CLASS_NAME
            wc.hIconSm = 0
            atom = user32.RegisterClassExW(ctypes.byref(wc))
            # ERROR_CLASS_ALREADY_EXISTS (1410) is fine if re-imported
            if atom or ctypes.get_last_error() == 1410:
                _LAYERED_CLASS_REGISTERED = True
    return hinst


class LayeredOverlayWindow:
    """
    Leak-free pure-Win32 WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_NOACTIVATE
    window updated via UpdateLayeredWindow (ULW_ALPHA, per-pixel premultiplied 32-bit ARGB DIB).
    Zero chroma-key black halos, zero focus stealing, exact physical-pixel placement.
    """

    def __init__(self, title: str = "TC4 Research Overlay"):
        self.title = title
        self.hwnd: int = 0
        self._visible: bool = False
        self._pos: Tuple[int, int] = (0, 0)
        self._size: Tuple[int, int] = (0, 0)

    @property
    def is_created(self) -> bool:
        return bool(self.hwnd and user32.IsWindow(self.hwnd))

    @property
    def is_visible(self) -> bool:
        return self.is_created and self._visible

    def create(self, left: int = 0, top: int = 0, width: int = 1, height: int = 1) -> int:
        if self.is_created:
            return self.hwnd
        hinst = _ensure_layered_window_class()
        ex_style = (
            WS_EX_LAYERED
            | WS_EX_TRANSPARENT
            | WS_EX_TOPMOST
            | WS_EX_NOACTIVATE
            | WS_EX_TOOLWINDOW
        )
        hwnd = user32.CreateWindowExW(
            ex_style,
            _LAYERED_CLASS_NAME,
            self.title,
            WS_POPUP,
            int(left),
            int(top),
            max(1, int(width)),
            max(1, int(height)),
            0,
            0,
            hinst,
            None,
        )
        if not hwnd:
            raise OSError("CreateWindowExW failed for LayeredOverlayWindow")
        self.hwnd = int(hwnd)
        self._pos = (int(left), int(top))
        self._size = (max(1, int(width)), max(1, int(height)))
        self._visible = False
        return self.hwnd

    def update_image(self, rgba_img: Image.Image, left: int, top: int, show: bool = True) -> bool:
        """Render a Pillow RGBA image onto this layered window via UpdateLayeredWindow(ULW_ALPHA)."""
        w, h = rgba_img.size
        if w <= 0 or h <= 0:
            return False
        if not self.is_created:
            self.create(left, top, w, h)

        bgra_bytes = rgba_image_to_premultiplied_bgra(rgba_img)

        hdc_screen = 0
        hdc_mem = 0
        hbm = 0
        old_obj = 0
        try:
            hdc_screen = user32.GetDC(0)
            if not hdc_screen:
                return False
            hdc_mem = gdi32.CreateCompatibleDC(hdc_screen)
            if not hdc_mem:
                return False

            bmi = BITMAPINFO()
            bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
            bmi.bmiHeader.biWidth = w
            bmi.bmiHeader.biHeight = -h  # Top-down DIB
            bmi.bmiHeader.biPlanes = 1
            bmi.bmiHeader.biBitCount = 32
            bmi.bmiHeader.biCompression = BI_RGB

            bits_ptr = ctypes.c_void_p()
            hbm = gdi32.CreateDIBSection(
                hdc_mem,
                ctypes.byref(bmi),
                DIB_RGB_COLORS,
                ctypes.byref(bits_ptr),
                0,
                0,
            )
            if not hbm or not bits_ptr.value:
                return False

            ctypes.memmove(bits_ptr.value, bgra_bytes, len(bgra_bytes))
            old_obj = gdi32.SelectObject(hdc_mem, hbm)

            pt_dst = POINT(int(left), int(top))
            sz = SIZE(w, h)
            pt_src = POINT(0, 0)
            blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)

            ok = bool(
                user32.UpdateLayeredWindow(
                    self.hwnd,
                    hdc_screen,
                    ctypes.byref(pt_dst),
                    ctypes.byref(sz),
                    hdc_mem,
                    ctypes.byref(pt_src),
                    0,
                    ctypes.byref(blend),
                    ULW_ALPHA,
                )
            )
            self._pos = (int(left), int(top))
            self._size = (w, h)
            if ok and show:
                self.show()
            return ok
        finally:
            if hdc_mem and old_obj:
                gdi32.SelectObject(hdc_mem, old_obj)
            if hbm:
                gdi32.DeleteObject(hbm)
            if hdc_mem:
                gdi32.DeleteDC(hdc_mem)
            if hdc_screen:
                user32.ReleaseDC(0, hdc_screen)

    def move(self, left: int, top: int) -> None:
        if not self.is_created:
            return
        self._pos = (int(left), int(top))
        user32.SetWindowPos(
            self.hwnd,
            HWND_TOPMOST,
            int(left),
            int(top),
            0,
            0,
            SWP_NOSIZE | SWP_NOACTIVATE,
        )

    def show(self) -> None:
        if not self.is_created:
            return
        user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
        user32.SetWindowPos(
            self.hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )
        self._visible = True

    def hide(self) -> None:
        if not self.is_created:
            return
        user32.ShowWindow(self.hwnd, SW_HIDE)
        self._visible = False

    def destroy(self) -> None:
        if self.hwnd:
            try:
                if user32.IsWindow(self.hwnd):
                    user32.DestroyWindow(self.hwnd)
            except Exception:
                pass
        self.hwnd = 0
        self._visible = False
