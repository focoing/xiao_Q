"""屏幕活动采集：前台窗口标题 + 进程名 + 系统空闲检测。仅 Windows。

文件观测：watchdog 监听指定目录，只产出"目录别名 + 扩展名 + 次数"的聚合桶。
隐私边界：
- 不落库真实文件名、完整路径和文件内容；
- 噪声过滤：隐藏目录、依赖目录、临时文件、编辑器交换文件直接忽略；
- 3 秒内同一文件的连续写入合并为一次（保存动作常触发多次事件）。
"""

import ctypes
import threading
import time
from datetime import date
from pathlib import Path

import psutil
import win32gui
import win32process

try:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer
except ImportError:  # 未装 watchdog 时桌宠照常运行，只是没有文件观测
    FileSystemEventHandler = object
    Observer = None


# 依赖/缓存/版本库目录：里面的事件没有行为意义，纯噪声
IGNORE_DIRS = {
    ".git", ".svn", ".hg", "node_modules", "__pycache__", ".venv", "venv",
    ".idea", ".vscode", "dist", "build", ".cache", ".next", ".mypy_cache",
    "$RECYCLE.BIN", "System Volume Information",
}
# 临时/交换/下载中转文件
TEMP_EXTS = {".tmp", ".temp", ".swp", ".swo", ".part", ".crdownload", ".lock", ".bak"}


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


def _is_noise(path: Path) -> bool:
    """噪声判定：临时文件、隐藏文件、依赖目录里的写入都不算"人在做事"。"""
    if any(part in IGNORE_DIRS for part in path.parts):
        return True
    name = path.name
    if not name or name.startswith(("~$", ".~", ".")):
        return True
    return path.suffix.lower() in TEMP_EXTS


def _alias(path: Path, root: Path) -> str:
    """只保留相对目录的第一层名字，避免完整路径外泄。"""
    try:
        rel = path.relative_to(root)
    except ValueError:
        return root.name or "根目录"
    return rel.parts[0] if len(rel.parts) > 1 else "根目录"


class FileWatcher:
    """目录文件监听 + 降噪聚合。on_flush 收到 (day, alias, ext, files, events) 列表。"""

    def __init__(self, roots, on_flush, flush_every: int = 60):
        self._roots = [Path(r) for r in roots]
        self._on_flush = on_flush
        self._flush_every = max(10, int(flush_every))
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str, str], dict] = {}
        self._recent: dict[str, float] = {}
        self._observer = None
        self._thread = None
        self._running = False

    def start(self) -> bool:
        if Observer is None:
            return False
        roots = [r for r in self._roots if r.exists()]
        if not roots:
            return False
        handler = _Handler(self)
        observer = Observer()
        for root in roots:
            observer.schedule(handler, str(root), recursive=True)
        observer.start()
        self._observer = observer
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True

    def stop(self):
        self._running = False
        if self._observer is not None:
            self._observer.stop()
            self._observer.join(timeout=2)
            self._observer = None
        self.flush()

    def record(self, raw_path: str):
        path = Path(raw_path)
        if _is_noise(path):
            return
        root = next((r for r in self._roots if path.is_relative_to(r)), None)
        if root is None or not path.suffix:
            return
        key_path = str(path)
        now = time.monotonic()
        with self._lock:
            if now - self._recent.get(key_path, 0.0) < 3:
                return  # 同一次保存的连发事件只算一次
            if len(self._recent) > 2000:
                self._recent.clear()
            self._recent[key_path] = now
            key = (date.today().isoformat(), _alias(path, root), path.suffix.lower())
            bucket = self._buckets.setdefault(key, {"files": set(), "events": 0})
            bucket["files"].add(key_path)
            bucket["events"] += 1

    def flush(self):
        with self._lock:
            if not self._buckets:
                return
            rows = [
                (day, alias, ext, len(bucket["files"]), bucket["events"])
                for (day, alias, ext), bucket in self._buckets.items()
            ]
            self._buckets.clear()
        try:
            self._on_flush(rows)
        except Exception as exc:  # 落库失败不打断监听
            print("[pet] file flush error:", exc)

    def _loop(self):
        while self._running:
            time.sleep(self._flush_every)
            self.flush()


class _Handler(FileSystemEventHandler):
    def __init__(self, watcher: FileWatcher):
        self._watcher = watcher

    def on_any_event(self, event):
        if event.is_directory:
            return
        self._watcher.record(getattr(event, "src_path", ""))
