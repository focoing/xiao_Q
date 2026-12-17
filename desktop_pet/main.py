"""桌宠入口：PyQt6 无边框透明窗 + GIF 立绘 + 采集/分析/报告主循环。

运行方式（在仓库根目录）：
    python -m desktop_pet.main
"""

import sys
import threading
import time
from datetime import datetime, timedelta

from PyQt6.QtCore import (
    QEasingCurve,
    QObject,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QIcon,
    QMovie,
    QPainter,
    QPalette,
    QPen,
    QPolygonF,
)
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QSystemTrayIcon,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import agent, brain, chat, mcp
from .capture import FileWatcher, active_window, idle_seconds
from .config import settings
from .store import Store


BUBBLE_PAD_X = 12
BUBBLE_PAD_Y = 10
BUBBLE_TAIL = 8
BUBBLE_RADIUS = 14


def _bubble_content_rect(widget: QWidget, tail: str) -> QRect:
    top = BUBBLE_PAD_Y + (BUBBLE_TAIL if tail == "top" else 0)
    bottom = BUBBLE_PAD_Y + (BUBBLE_TAIL if tail == "bottom" else 0)
    return QRect(
        BUBBLE_PAD_X,
        top,
        max(0, widget.width() - BUBBLE_PAD_X * 2),
        max(0, widget.height() - top - bottom),
    )


def _bubble_extra_height(tail: str) -> int:
    return BUBBLE_PAD_Y * 2 + (0 if tail == "none" else BUBBLE_TAIL) + 2


def _paint_bubble(widget: QWidget, tail: str):
    """统一的气泡底：白色圆角卡片 + 朝向桌宠的小尾巴。"""
    painter = QPainter(widget)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    rect = widget.rect().adjusted(1, 1, -1, -1)
    tail_h = 0 if tail == "none" else BUBBLE_TAIL
    if tail == "bottom":
        body = rect.adjusted(0, 0, 0, -tail_h)
    elif tail == "top":
        body = rect.adjusted(0, tail_h, 0, 0)
    else:
        body = rect
    pen = QPen(QColor(198, 198, 198))
    pen.setWidth(1)
    painter.setPen(pen)
    painter.setBrush(QColor(255, 255, 255, 246))
    painter.drawRoundedRect(body, BUBBLE_RADIUS, BUBBLE_RADIUS)
    if tail != "none":
        cx = widget.width() // 2
        if tail == "bottom":
            tri = QPolygonF(
                [
                    QPointF(cx - 7, body.bottom()),
                    QPointF(cx + 7, body.bottom()),
                    QPointF(cx, body.bottom() + tail_h),
                ]
            )
        else:
            tri = QPolygonF(
                [
                    QPointF(cx - 7, body.top()),
                    QPointF(cx + 7, body.top()),
                    QPointF(cx, body.top() - tail_h),
                ]
            )
        # 先填充盖住接缝，再描两条斜边，气泡和尾巴融为一体
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawPolygon(tri)
        painter.setPen(pen)
        painter.drawLine(tri[0], tri[2])
        painter.drawLine(tri[1], tri[2])
    painter.end()


class _BubbleText(QTextBrowser):
    clicked = pyqtSignal()

    def mouseReleaseEvent(self, event):
        if not self.textCursor().hasSelection():
            self.clicked.emit()
        super().mouseReleaseEvent(event)


def _setup_transparent_text(widget: QTextBrowser):
    widget.setReadOnly(True)
    widget.setOpenExternalLinks(False)
    widget.setFrameShape(QFrame.Shape.NoFrame)
    widget.setAutoFillBackground(False)
    widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    widget.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    widget.setStyleSheet(
        "QTextBrowser { background: transparent; border: none;"
        " color: #333; font-size: 13px; }"
    )
    widget.viewport().setAutoFillBackground(False)
    widget.viewport().setStyleSheet("background: transparent;")
    widget.document().setDocumentMargin(0)


class ChatBubble(QWidget):
    """圆角对话气泡：容器自绘气泡底和尾巴，内嵌透明文本框负责文本、选中与滚动。"""

    clicked = pyqtSignal()
    PAD_X = BUBBLE_PAD_X
    PAD_Y = BUBBLE_PAD_Y
    TAIL = BUBBLE_TAIL

    def __init__(self):
        super().__init__()
        self._tail = "bottom"
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.text = _BubbleText(self)
        _setup_transparent_text(self.text)
        self.text.clicked.connect(self.clicked)
        self.setFixedWidth(340)
        self._place_text()

    # 对外代理文本相关方法，保持和普通文本框一样的调用方式
    def setPlainText(self, text: str):
        self.text.setPlainText(text)

    def document(self):
        return self.text.document()

    def verticalScrollBar(self):
        return self.text.verticalScrollBar()

    def set_tail(self, side: str):
        if side != self._tail:
            self._tail = side
            self._place_text()
            self.update()

    def extra_height(self) -> int:
        return _bubble_extra_height(self._tail)

    def _place_text(self):
        self.text.setGeometry(_bubble_content_rect(self, self._tail))

    def resizeEvent(self, event):
        self._place_text()
        super().resizeEvent(event)

    def paintEvent(self, event):
        _paint_bubble(self, self._tail)


class PetWindow(QWidget):
    """桌宠本体：透明置顶、可拖动、单击聊天、双击看报告。"""

    chat_requested = pyqtSignal()

    def __init__(self, controller: "Controller"):
        super().__init__()
        self.controller = controller
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._drag_offset = None
        self._press_pos = None
        self._bubble: ChatBubble | None = None
        self._bubble_persistent = False  # 持续显示模式（对话回复，不自动隐藏）
        self._hide_token = 0
        self._stream_text = ""
        self._last_reply = ""
        # 贴边隐藏状态
        self._docked = False
        self._dock_side = "right"
        self._dragging = False
        self._chatting = False
        self._last_active = time.monotonic()
        self._anim: QPropertyAnimation | None = None
        self._hover_timer = QTimer(self)
        self._hover_timer.timeout.connect(self._on_hover_tick)
        if settings.dock_enabled:
            self._hover_timer.start(250)

        self.label = QLabel(self)
        self.movie: QMovie | None = None
        self._anim_timer = QTimer(self)
        self._anim_timer.setSingleShot(True)
        self._anim_timer.timeout.connect(self._check_movie)
        if settings.pet_gif.exists():
            self.movie = QMovie(str(settings.pet_gif))
            self.movie.jumpToFrame(0)  # 平时停在第一帧，不空转动画
            size = self.movie.currentPixmap().size()
            factor = settings.pet_size / max(size.width(), size.height())
            self.movie.setScaledSize(
                QSize(
                    max(1, int(size.width() * factor)),
                    max(1, int(size.height() * factor)),
                )
            )
            self.label.setMovie(self.movie)
        else:  # 素材缺失时先用 emoji 占位，程序不至于起不来
            self.label.setText("🐣")
            self.label.setStyleSheet("font-size: 96px;")
        self.resize(self.label.sizeHint())

    def _wake_movie(self, secs: float = 4.0):
        """交互时临时播放 GIF 动画，超时或闲置后停回第一帧。"""
        if self.movie is None:
            return
        if self.movie.state() != QMovie.MovieState.Running:
            self.movie.start()
        self._anim_timer.start(int(secs * 1000))

    def _stop_movie(self):
        if self.movie is None:
            return
        self._anim_timer.stop()
        if self.movie.state() == QMovie.MovieState.Running:
            self.movie.stop()
        self.movie.jumpToFrame(0)

    def _check_movie(self):
        if self._dragging or self._chatting:
            self._anim_timer.start(1000)
            return
        self._stop_movie()

    # ---- 拖动 / 单击 ----
    def _stop_anim(self):
        if self._anim is not None:
            self._anim.stop()
            self._anim = None

    def touch(self):
        """刷新活跃时间，延迟自动贴边。"""
        self._last_active = time.monotonic()

    def _screen_geo(self):
        screen = self.screen() or QApplication.primaryScreen()
        return screen.availableGeometry()

    def _animate_to(self, x: int, y: int):
        self._stop_anim()
        anim = QPropertyAnimation(self, b"pos", self)
        anim.setDuration(180)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(self.pos())
        anim.setEndValue(QPoint(int(x), int(y)))
        anim.start()
        self._anim = anim

    def _dock(self):
        """贴到最近的左右屏幕边缘，只露一半。"""
        geo = self._screen_geo()
        cx = self.x() + self.width() // 2
        self._dock_side = "left" if cx < geo.center().x() else "right"
        y = min(max(self.y(), geo.top()), geo.bottom() - self.height() + 1)
        if self._dock_side == "left":
            x = geo.left() - self.width() // 2
        else:
            x = geo.right() - self.width() // 2 + 1
        self._docked = True
        self._stop_movie()
        if self._bubble is not None:
            self._bubble.hide()
        self._animate_to(x, y)

    def reveal(self, animate: bool = True):
        """从贴边状态滑出完整显示。"""
        self.touch()
        if not self._docked:
            return
        self._docked = False
        geo = self._screen_geo()
        y = min(max(self.y(), geo.top()), geo.bottom() - self.height() + 1)
        x = geo.left() if self._dock_side == "left" else geo.right() - self.width() + 1
        if animate:
            self._animate_to(x, y)
        else:
            self._stop_anim()
            self.move(int(x), int(y))

    def _on_hover_tick(self):
        if self._dragging:
            self.touch()
            return
        hovered = self.frameGeometry().contains(QCursor.pos())
        if hovered:
            self.touch()
            if self._docked:
                self.reveal()
            return
        if self._docked:
            return
        # 气泡（系统提示或对话回复）只要还显示着就不能贴边，否则会连气泡一起藏掉
        bubble_visible = self._bubble is not None and self._bubble.isVisible()
        if (
            not self._chatting
            and not bubble_visible
            and time.monotonic() - self._last_active >= settings.dock_idle_s
        ):
            self._dock()

    def mousePressEvent(self, event):
        self.touch()
        self._wake_movie()
        if self._docked:
            self.reveal(animate=False)
        self._stop_anim()
        self._dragging = True
        self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        self._press_pos = event.globalPosition().toPoint()

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None:
            self.touch()
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            if self._bubble is not None and self._bubble.isVisible():
                self._place_bubble()

    def mouseReleaseEvent(self, event):
        # 松开时几乎没挪动 = 单击，触发聊天；挪动过 = 拖动
        if (
            self._press_pos is not None
            and (event.globalPosition().toPoint() - self._press_pos).manhattanLength() < 6
        ):
            self.chat_requested.emit()
        self._drag_offset = None
        self._press_pos = None
        self._dragging = False
        self.touch()
        if self._bubble is not None and self._bubble.isVisible():
            self._place_bubble()

    def mouseDoubleClickEvent(self, event):
        self._wake_movie()
        self.controller.request_report()

    # ---- 气泡 ----
    def _ensure_bubble(self) -> ChatBubble:
        if self._bubble is None:
            bubble = ChatBubble()
            bubble.clicked.connect(self._dismiss_reply)
            self._bubble = bubble
        return self._bubble

    def _resize_bubble(self):
        bubble = self._bubble
        if bubble is None:
            return
        doc = bubble.document()
        doc.setTextWidth(bubble.width() - bubble.PAD_X * 2)
        height = int(doc.size().height()) + bubble.extra_height()
        bubble.setFixedHeight(min(max(height, 42), 250))

    def _place_bubble(self):
        bubble = self._bubble
        if bubble is None:
            return
        geo = self.geometry()
        screen = QApplication.primaryScreen().availableGeometry()
        x = min(
            max(geo.x() + geo.width() // 2 - bubble.width() // 2, screen.left()),
            screen.right() - bubble.width(),
        )
        # 默认挂在头顶（尾巴朝下）；贴近屏幕顶部时改挂脚下（尾巴朝上）
        y = geo.y() - bubble.height() - 2
        if y < screen.top():
            bubble.set_tail("top")
            y = geo.y() + geo.height() + 2
        else:
            bubble.set_tail("bottom")
        bubble.move(x, y)

    def _set_bubble_content(self, text: str):
        bubble = self._ensure_bubble()
        bubble.setPlainText(text)
        self._resize_bubble()
        self._place_bubble()
        bar = bubble.verticalScrollBar()
        bar.setValue(bar.maximum())  # 流式输出时始终滚到最新

    def _hide_bubble(self, token: int):
        if token == self._hide_token and self._bubble is not None:
            self._bubble.hide()
            self._bubble_persistent = False
            self.touch()

    def _schedule_hide(self, secs: float):
        self._hide_token += 1
        token = self._hide_token
        QTimer.singleShot(int(secs * 1000), lambda: self._hide_bubble(token))

    def _dismiss_reply(self):
        if self._bubble is not None and self._bubble_persistent:
            self._hide_token += 1
            self._bubble.hide()
            self._bubble_persistent = False
            self.touch()

    def show_bubble(self, text: str, secs: int = 8):
        """系统提示气泡：短暂展示后自动消失。"""
        self.touch()
        self._bubble_persistent = False
        self._set_bubble_content(text)
        self._bubble.show()
        self._place_bubble()
        self._schedule_hide(secs)

    def show_last_reply(self):
        """重新展示最近一条对话回复（持久显示，点气泡关闭）。"""
        if not self._last_reply:
            return
        self.touch()
        self._hide_token += 1
        self._bubble_persistent = True
        self._set_bubble_content(self._last_reply)
        self._bubble.show()
        self._place_bubble()

    # ---- 聊天流式回复：头顶气泡边收边显示 ----
    def stream_start(self):
        self._chatting = True
        self.touch()
        self._wake_movie()
        if self._docked:
            self.reveal()
        self._hide_token += 1  # 取消尚未触发的系统气泡隐藏定时器
        self._stream_text = ""
        self._bubble_persistent = True
        self._set_bubble_content("…")
        self._bubble.show()
        self._place_bubble()

    def stream_chunk(self, text: str):
        self.touch()
        self._wake_movie()
        self._stream_text += text
        self._last_reply = self._stream_text
        if self._bubble is None or not self._bubble.isVisible():
            return
        self._set_bubble_content(self._stream_text)

    def stream_done(self):
        """回复结束：气泡保持显示，由用户点击气泡关闭。"""
        self._chatting = False
        self.touch()


class ChatInput(QWidget):
    """单击桌宠后弹出的输入框：与对话气泡同款圆角样式，尾巴朝上指向桌宠。"""

    submitted = pyqtSignal(str)
    WIDTH = 340

    def __init__(self):
        super().__init__()
        self._tail = "top"
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.edit = QLineEdit(self)
        self.edit.setPlaceholderText("对小Q说点什么，回车发送…")
        self.edit.setFrame(False)
        self.edit.setStyleSheet(
            "QLineEdit { background: transparent; border: none; color: #333;"
            " font-size: 13px; selection-background-color: #b7d7ff; }"
        )
        palette = self.edit.palette()
        palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(150, 150, 150))
        self.edit.setPalette(palette)
        self.edit.returnPressed.connect(self._submit)
        self.setFixedWidth(self.WIDTH)
        self._fit_size()

    def _fit_size(self):
        line_h = max(22, self.edit.sizeHint().height())
        self.setFixedHeight(line_h + _bubble_extra_height(self._tail))
        self.edit.setGeometry(_bubble_content_rect(self, self._tail))

    def resizeEvent(self, event):
        self.edit.setGeometry(_bubble_content_rect(self, self._tail))
        super().resizeEvent(event)

    def paintEvent(self, event):
        _paint_bubble(self, self._tail)

    def _submit(self):
        text = self.edit.text().strip()
        self.edit.clear()
        if text:
            self.hide()  # 发送后收起输入框，避免和回复气泡重叠
            self.submitted.emit(text)

    def toggle_near(self, pet: PetWindow):
        if self.isVisible():
            self.hide()
            return
        pet.reveal()
        self.edit.clear()
        self._fit_size()
        screen = QApplication.primaryScreen().availableGeometry()
        x = min(
            max(pet.x() + pet.width() // 2 - self.width() // 2, screen.left()),
            screen.right() - self.width(),
        )
        self.move(x, pet.y() + pet.height() + 2)
        self.show()
        self.raise_()
        self.activateWindow()
        self.edit.setFocus(Qt.FocusReason.OtherFocusReason)


class Controller(QObject):
    """状态机调度：采样 → 文件观测 → Agent 复盘 → 气泡提醒 + 对话。"""

    bubble = pyqtSignal(str)
    report = pyqtSignal(str)
    chat_started = pyqtSignal()
    chat_chunk = pyqtSignal(str)
    chat_done = pyqtSignal()

    def __init__(self, store: Store):
        super().__init__()
        self.store = store
        self.current: dict | None = None
        self._chatting = False
        self._capture = settings.capture_enabled
        self.watcher: FileWatcher | None = None
        self._wake = threading.Event()  # 事件驱动：有新数据就提前叫醒状态机
        self._last_run = 0.0
        self._focus_until: datetime | None = None
        self._last_distract = 0.0
        self.sampler = QTimer()
        self.sampler.timeout.connect(self._tick)
        # 提醒/番茄钟走主线程定时器，弹气泡线程安全
        self.reminder_timer = QTimer()
        self.reminder_timer.timeout.connect(self._tick_reminders)

    def start(self):
        self._apply_capture()
        self.reminder_timer.start(30_000)
        threading.Thread(target=self._agent_loop, daemon=True).start()
        threading.Thread(target=agent.index_notes, daemon=True).start()
        threading.Thread(target=mcp.warmup, daemon=True).start()

    def shutdown(self):
        self.sampler.stop()
        self.reminder_timer.stop()
        self._close_session()
        self._stop_watcher()

    # ---- 采集总开关 ----
    def set_capture(self, enabled: bool):
        if enabled == self._capture:
            return
        self._capture = enabled
        self._apply_capture()
        self.bubble.emit(
            "开始观测啦，我会留意你在忙什么 👀" if enabled else "观测已关闭，我只陪你聊天 🐣"
        )

    def _apply_capture(self):
        if self._capture:
            if not self.sampler.isActive():
                self.sampler.start(settings.sample_interval_s * 1000)
            self._start_watcher()
        else:
            self.sampler.stop()
            self._stop_watcher()

    def _start_watcher(self):
        if self.watcher is not None or not settings.watch_dirs:
            return
        watcher = FileWatcher(
            settings.watch_dirs, self._on_file_flush, settings.watch_flush_s
        )
        if watcher.start():
            self.watcher = watcher
        else:
            print("[pet] 文件观测未启动：目录不存在或缺少 watchdog（pip install watchdog）")

    def _on_file_flush(self, rows):
        self.store.add_file_events(rows)
        self._wake.set()  # 文件有动静 → 状态机提前跑一轮

    def _stop_watcher(self):
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher = None

    # ---- 采样与会话聚合 ----
    @staticmethod
    def _process_allowed(process: str) -> bool:
        # 白名单为空 = 不限制；配置后只记录名单内进程（大小写不敏感）
        whitelist = settings.process_whitelist
        return not whitelist or process.lower() in whitelist

    def _focus_active(self) -> bool:
        return self._focus_until is not None and datetime.now() < self._focus_until

    def _is_distraction(self, process: str) -> bool:
        apps = settings.distract_apps
        return bool(apps) and process.lower() in apps

    def _tick(self):
        if not self._capture:
            return
        if idle_seconds() >= settings.idle_break_s:
            self._close_session()  # 挂机超过阈值就不算“在看”
            return
        title, process = active_window()
        if not title:
            return
        if self._focus_active() and self._is_distraction(process):
            self._close_session()  # 专注期间的摸鱼不计入活动
            self._maybe_nudge_distraction()
            return
        if not self._process_allowed(process):
            self._close_session()  # 白名单外的进程直接掐断当前会话，不记录
            return
        key = (title, process)
        if self.current and (self.current["title"], self.current["process"]) != key:
            self._close_session()
        if self.current is None:
            self.current = {
                "title": title,
                "process": process,
                "started_at": datetime.now().isoformat(timespec="seconds"),
                "seconds": 0,
            }
        self.current["seconds"] += settings.sample_interval_s

    def _close_session(self):
        if self.current is None:
            return
        ended = datetime.now().isoformat(timespec="seconds")
        s = self.current
        self.current = None
        if s["seconds"] >= settings.min_session_s:
            self.store.insert_session(
                s["started_at"], ended, s["seconds"], s["title"], s["process"]
            )
            self._wake.set()  # 攒够一段活动 → 事件驱动复盘

    # ---- 提醒 / 专注模式 ----
    def start_focus(self, minutes: int | None = None):
        minutes = minutes or settings.focus_minutes
        self._focus_until = datetime.now() + timedelta(minutes=minutes)
        self.bubble.emit(f"番茄钟开始，专注 {minutes} 分钟 🍅 我帮你盯着")

    def _maybe_nudge_distraction(self):
        if time.monotonic() - self._last_distract < settings.distract_cooldown_s:
            return  # 冷却中，不唠叨
        self._last_distract = time.monotonic()
        left = max(1, int((self._focus_until - datetime.now()).total_seconds() // 60) + 1)
        self.bubble.emit(f"还在专注呢，还剩 {left} 分钟，先把那个放一放？🍅")

    def _tick_reminders(self):
        now = datetime.now()
        if self._focus_until is not None and now >= self._focus_until:
            self._focus_until = None
            self.bubble.emit("专注结束啦，站起来活动一下、喝口水吧 🌿")
        for row in self.store.due_reminders(now.strftime("%Y-%m-%d %H:%M")):
            self.bubble.emit(f"⏰ {row['text']}")
            self.store.mark_reminder_done(row["id"])

    # ---- 后台状态机：采集 → 摘要 → 反思 → 提醒/笔记 ----
    def _agent_loop(self):
        while True:
            self._wake.wait(timeout=settings.agent_every_s)
            self._wake.clear()
            if not self._capture:
                continue
            gap = time.monotonic() - self._last_run
            if gap < settings.min_run_gap_s:
                time.sleep(settings.min_run_gap_s - gap)  # 冷却，避免频繁保存把气泡刷爆
            self._last_run = time.monotonic()
            try:
                result = agent.run_once(self.store, emit=self.bubble.emit)
                if result["error"]:
                    print("[pet] agent error:", result["error"])
            except Exception as exc:  # 网络抖动等不打断主循环
                print("[pet] agent error:", exc)

    def request_reflection(self):
        """托盘/即时触发一轮复盘，不必等下一个轮询周期。"""

        def run():
            result = agent.run_once(self.store, emit=self.bubble.emit)
            if result["error"]:
                self.bubble.emit(f"复盘没跑通：{result['error']}")
            elif result["trace"][-1] == "IDLE":
                self.bubble.emit("还没有新的活动可以复盘，先去忙一会儿吧 🐣")

        threading.Thread(target=run, daemon=True).start()

    # ---- 对话（单击桌宠触发）----
    def send_chat(self, text: str):
        if self._chatting:
            return
        self._chatting = True
        # 把今天看过的活动作为上下文喂给小Q，让它"知道"你在忙什么
        stats = self.store.today_stats()
        ctx = "；".join(
            f"{i['category']}·{i['topic']} {i['minutes']}分钟"
            for i in stats["items"][:6]
        )
        self.chat_started.emit()

        def run():
            try:
                chat.chat(
                    text, ctx, on_chunk=self.chat_chunk.emit, store=self.store
                )
            finally:
                self._chatting = False
                self.chat_done.emit()

        threading.Thread(target=run, daemon=True).start()

    # ---- 每日报告（双击桌宠或托盘菜单触发）----
    def request_report(self):
        def run():
            stats = self.store.today_stats()
            if not stats["items"]:
                self.bubble.emit("今天还没记录到什么，先去做点有趣的事吧 🐣")
                return
            cached = self.store.get_report(stats["day"])
            if cached:
                self.report.emit(cached)
                return
            try:
                text = brain.daily_report(stats)
                self.store.save_report(stats["day"], text)
                self.report.emit(text)
            except Exception as exc:
                self.bubble.emit(f"报告生成失败了：{exc}")

        threading.Thread(target=run, daemon=True).start()


class ReportDialog(QDialog):
    """今日成长报告：与对话气泡同款的圆角卡片，Esc 或右上角关闭。"""

    WIDTH = 360

    def __init__(self, text: str, tail: str = "bottom"):
        super().__init__()
        self._tail = tail
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._layout = QVBoxLayout(self)
        self._layout.setSpacing(6)
        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        title = QLabel("今日成长报告 🌱")
        title.setStyleSheet(
            "color: #333; font-size: 14px; font-weight: 600; background: transparent;"
        )
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(22, 22)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(
            "QPushButton { border: none; background: transparent; color: #999;"
            " font-size: 13px; } QPushButton:hover { color: #333; }"
        )
        close_btn.clicked.connect(self.close)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(close_btn)
        self._layout.addLayout(header)
        self.text = _BubbleText(self)
        _setup_transparent_text(self.text)
        self.text.setPlainText(text)
        self._layout.addWidget(self.text)
        self._apply_layout()
        self._fit_size()

    def _apply_layout(self):
        top = BUBBLE_PAD_Y + (BUBBLE_TAIL if self._tail == "top" else 0)
        bottom = BUBBLE_PAD_Y + (BUBBLE_TAIL if self._tail == "bottom" else 0)
        self._layout.setContentsMargins(BUBBLE_PAD_X, top, BUBBLE_PAD_X, bottom)

    def set_tail(self, side: str):
        if side != self._tail:
            self._tail = side
            self._apply_layout()
            self.update()

    def _fit_size(self):
        doc = self.text.document()
        doc.setTextWidth(self.WIDTH - BUBBLE_PAD_X * 2)
        total = _bubble_extra_height(self._tail) + 24 + 6 + int(doc.size().height())
        self.setFixedSize(self.WIDTH, int(min(max(total, 140), 380)))

    def paintEvent(self, event):
        _paint_bubble(self, self._tail)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        super().keyPressEvent(event)


APP = None
_open_dialogs: list[ReportDialog] = []


def show_report_dialog(text: str, pet: PetWindow):
    dlg = ReportDialog(text)
    _open_dialogs.append(dlg)
    dlg.finished.connect(lambda _=0, d=dlg: _open_dialogs.remove(d) if d in _open_dialogs else None)
    geo = pet.geometry()
    screen = QApplication.primaryScreen().availableGeometry()
    x = min(
        max(geo.x() + geo.width() // 2 - dlg.width() // 2, screen.left()),
        screen.right() - dlg.width(),
    )
    y = geo.y() - dlg.height() - 2
    if y < screen.top():
        dlg.set_tail("top")
        y = geo.y() + geo.height() + 2
    else:
        dlg.set_tail("bottom")
    dlg.move(x, y)
    dlg.show()


def main():
    global APP
    APP = QApplication(sys.argv)
    APP.setApplicationName("xiaoq-pet")
    APP.setQuitOnLastWindowClosed(False)  # 关掉宠物窗口走托盘，不退出

    store = Store(settings.db_path)
    controller = Controller(store)
    controller.start()
    if settings.capture_enabled and not settings.watch_dirs:
        print("[pet] 未配置 XIAOQ_WATCH_DIRS，文件观测关闭（窗口采集照常）")

    pet = PetWindow(controller)
    controller.bubble.connect(pet.show_bubble)
    controller.report.connect(lambda text: show_report_dialog(text, pet))
    controller.chat_started.connect(pet.stream_start)
    controller.chat_chunk.connect(pet.stream_chunk)
    controller.chat_done.connect(pet.stream_done)

    # 单击桌宠 → 脚下弹出输入框，回车发送，回复在头顶气泡流式吐字
    chat_input = ChatInput()
    pet.chat_requested.connect(lambda: chat_input.toggle_near(pet))
    chat_input.submitted.connect(controller.send_chat)

    # 托盘：立绘第一帧当图标
    icon = QIcon()
    if settings.pet_gif.exists():
        movie = QMovie(str(settings.pet_gif))
        movie.jumpToFrame(0)
        icon = QIcon(movie.currentPixmap().scaled(64, 64))
    tray = QSystemTrayIcon(icon, APP)
    menu = QMenu()
    act_chat = menu.addAction("和小Q聊天 💬")
    act_chat.triggered.connect(lambda: chat_input.toggle_near(pet))
    menu.addAction(act_chat)
    act_last = menu.addAction("查看上次回复 💬")
    act_last.triggered.connect(pet.show_last_reply)
    menu.addAction(act_last)
    act_reflect = menu.addAction("马上复盘一次 🔍")
    act_reflect.triggered.connect(controller.request_reflection)
    act_focus = menu.addAction(f"专注 {settings.focus_minutes} 分钟 🍅")
    act_focus.triggered.connect(controller.start_focus)
    act_report = menu.addAction("今日成长报告 🌱")
    act_report.triggered.connect(controller.request_report)
    act_capture = menu.addAction("观测采集")
    act_capture.setCheckable(True)
    act_capture.setChecked(settings.capture_enabled)  # 先设状态再连信号，避免启动即触发
    act_capture.toggled.connect(controller.set_capture)
    act_quit = menu.addAction("退出")
    act_quit.triggered.connect(lambda: (controller.shutdown(), APP.quit()))
    tray.setContextMenu(menu)
    tray.show()

    pet.show()
    pet.show_bubble("我上线啦🐣 单击我聊天，双击我看成长报告，拖动可以挪窝~", 6)

    APP.exec()


if __name__ == "__main__":
    main()
