"""Windows helpers for plug-in editor windows and redraws (no-ops on other systems)."""
import contextlib
import sys

if sys.platform == "win32":
    import ctypes
    import ctypes.wintypes as wt

    _u32 = ctypes.windll.user32
    _u32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    _u32.GetWindowThreadProcessId.restype = wt.DWORD
    _u32.IsWindowVisible.argtypes = [wt.HWND]
    _u32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    _u32.SetWindowPos.argtypes = [wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    _u32.SetWindowTextW.argtypes = [wt.HWND, wt.LPCWSTR]
    _u32.SetWindowLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_void_p]
    _u32.SetWindowLongPtrW.restype = ctypes.c_void_p
    _u32.SetForegroundWindow.argtypes = [wt.HWND]
    _u32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
    _u32.MonitorFromWindow.restype = wt.HANDLE

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]

    _u32.GetMonitorInfoW.argtypes = [wt.HANDLE, ctypes.POINTER(_MONITORINFO)]
    _ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    _u32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    _u32.RedrawWindow.argtypes = [wt.HWND, ctypes.c_void_p, ctypes.c_void_p, wt.UINT]

    _u32.GetClassLongPtrW.restype = ctypes.c_size_t
    _u32.GetClassLongPtrW.argtypes = [wt.HWND, ctypes.c_int]
    _u32.SetClassLongPtrW.restype = ctypes.c_size_t
    _u32.SetClassLongPtrW.argtypes = [wt.HWND, ctypes.c_int, ctypes.c_size_t]

    def fast_resize(*hwnds):
        """Tk registers its window classes with CS_HREDRAW | CS_VREDRAW: every time a window
        changes size, Windows repaints it and everything in it from scratch. With hundreds of
        child windows that makes each step of a window resize cost ~150 ms. Tk's own widgets
        redraw themselves when their size changes anyway, so the flags are dropped from the
        classes of these windows (Tk's toplevel and Tk-drawn child classes). Process-wide."""
        GCL_STYLE, REDRAW = -26, 0x0001 | 0x0002
        for h in hwnds:
            style = _u32.GetClassLongPtrW(h, GCL_STYLE)
            if style & REDRAW:
                _u32.SetClassLongPtrW(h, GCL_STYLE, style & ~REDRAW)

    @contextlib.contextmanager
    def no_redraw(hwnd):
        """Nothing in the window is painted until the block ends, then all of it at once:
        a big re-layout shows up in one step instead of piece by piece."""
        WM_SETREDRAW = 0x000B
        _u32.SendMessageW(hwnd, WM_SETREDRAW, 0, 0)
        try:
            yield
        finally:
            _u32.SendMessageW(hwnd, WM_SETREDRAW, 1, 0)
            # RDW_INVALIDATE | RDW_ERASE | RDW_FRAME | RDW_ALLCHILDREN | RDW_UPDATENOW
            _u32.RedrawWindow(hwnd, None, None, 0x0001 | 0x0004 | 0x0400 | 0x0080 | 0x0100)

    def thread_windows(thread_id):
        """Visible top-level windows created by the given (native) thread."""
        found = []

        def cb(h, _l):
            pid = wt.DWORD()
            if _u32.GetWindowThreadProcessId(h, ctypes.byref(pid)) == thread_id and _u32.IsWindowVisible(h):
                found.append(h)
            return True

        _u32.EnumWindows(_ENUM(cb), 0)
        return found

    def _rect(h):
        r = wt.RECT()
        _u32.GetWindowRect(h, ctypes.byref(r))
        return r.left, r.top, r.right, r.bottom

    _u32.GetForegroundWindow.restype = wt.HWND
    _u32.IsWindow.argtypes = [wt.HWND]

    def is_window(hwnd):
        return bool(hwnd) and bool(_u32.IsWindow(hwnd))

    def foreground_is_ours():
        """True when the active window belongs to this process (16Nøni or a plug-in)."""
        import os
        h = _u32.GetForegroundWindow()
        if not h:
            return False
        pid = wt.DWORD()
        _u32.GetWindowThreadProcessId(h, ctypes.byref(pid))
        return pid.value == os.getpid()

    def set_topmost(hwnd, on):
        # HWND_TOPMOST / HWND_NOTOPMOST, without moving, resizing or activating it
        _u32.SetWindowPos(hwnd, wt.HWND(-1 if on else -2), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0010)

    def boost_process():
        """Audio app settings: opt out of Windows power throttling (EcoQoS slows timers and
        threads of background apps), use 1 ms timer resolution and above-normal priority."""
        k32 = ctypes.windll.kernel32

        class _PPTS(ctypes.Structure):
            _fields_ = [("Version", wt.ULONG), ("ControlMask", wt.ULONG), ("StateMask", wt.ULONG)]

        try:
            st = _PPTS(1, 0x1 | 0x4, 0)  # EXECUTION_SPEED | IGNORE_TIMER_RESOLUTION -> not throttled
            k32.SetProcessInformation(k32.GetCurrentProcess(), 4, ctypes.byref(st), ctypes.sizeof(st))
        except Exception:
            pass
        try:
            ctypes.windll.winmm.timeBeginPeriod(1)
        except Exception:
            pass
        try:
            k32.SetPriorityClass(k32.GetCurrentProcess(), 0x8000)  # ABOVE_NORMAL_PRIORITY_CLASS
        except Exception:
            pass

    def place_over(hwnd, owner_hwnd, title=None):
        """Centres hwnd over owner_hwnd inside the monitor's work area (title bar always
        reachable), keeps it on top and brings it to the front. The window is not made
        'owned': plug-in windows live on another thread and an owner link between threads
        can freeze both."""
        if title:
            _u32.SetWindowTextW(hwnd, title)
        l, t, r, b = _rect(hwnd)
        ol, ot, or_, ob = _rect(owner_hwnd)
        w, h = r - l, b - t
        x = ol + (or_ - ol - w) // 2
        y = ot + (ob - ot - h) // 2
        mi = _MONITORINFO()
        mi.cbSize = ctypes.sizeof(_MONITORINFO)
        if _u32.GetMonitorInfoW(_u32.MonitorFromWindow(owner_hwnd, 2), ctypes.byref(mi)):
            wa = mi.rcWork
            x = max(wa.left, min(x, wa.right - w))
            y = max(wa.top, min(y, wa.bottom - h))  # the title bar always stays reachable
        _u32.SetWindowPos(hwnd, wt.HWND(-1), x, y, 0, 0, 0x0001 | 0x0040)  # TOPMOST, NOSIZE|SHOWWINDOW
        _u32.SetForegroundWindow(hwnd)
else:
    def fast_resize(*hwnds):
        pass

    @contextlib.contextmanager
    def no_redraw(hwnd):
        yield

    def thread_windows(thread_id):
        return []

    def place_over(hwnd, owner_hwnd, title=None):
        pass

    def is_window(hwnd):
        return False

    def boost_process():
        pass

    def foreground_is_ours():
        return True

    def set_topmost(hwnd, on):
        pass
