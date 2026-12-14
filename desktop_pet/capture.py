"""屏幕活动采集：前台窗口标题 + 进程名 + 系统空闲检测。仅 Windows。"""

import ctypes

import psutil
import win32gui
import win32process


class _LASTINPUTINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def idle_seconds() -> float:
    """用户无键鼠输入的时长（秒），用于过滤'窗口开着但人在挂机'的假采样。"""
    info = _LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return 0.0
    now = ctypes.windll.kernel32.GetTickCount() & 0xFFFFFFFF
    return ((now - info.dwTime) & 0xFFFFFFFF) / 1000.0


def active_window() -> tuple[str, str]:
    """返回 (窗口标题, 进程名)。拿不到前台窗口时返回空串。"""
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return "", ""
    title = win32gui.GetWindowText(hwnd).strip()
    if not title:
        return "", ""
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    try:
        proc = psutil.Process(pid).name()
    except Exception:
        proc = ""
    return title, proc
