"""桌宠入口：PyQt6 无边框透明窗 + GIF 立绘 + 采集/分析/报告主循环。

运行方式（在仓库根目录）：
    python -m desktop_pet.main
"""

import sys
import threading
import time
from datetime import datetime

from PyQt6.QtCore import QObject, QSize, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon, QMovie
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QSystemTrayIcon,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from . import brain, chat
from .capture import active_window, idle_seconds
from .config import settings
from .store import Store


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
        self._bubble = None

        self.label = QLabel(self)
        if settings.pet_gif.exists():
            self.movie = QMovie(str(settings.pet_gif))
            self.movie.jumpToFrame(0)
            size = self.movie.currentPixmap().size()
            factor = settings.pet_size / max(size.width(), size.height())
            self.movie.setScaledSize(
                QSize(
                    max(1, int(size.width() * factor)),
                    max(1, int(size.height() * factor)),
                )
            )
            self.label.setMovie(self.movie)
            self.movie.start()
        else:  # 素材缺失时先用 emoji 占位，程序不至于起不来
            self.label.setText("🐣")
            self.label.setStyleSheet("font-size: 96px;")
        self.resize(self.label.sizeHint())

    # ---- 拖动 / 单击 ----
    def mousePressEvent(self, event):
        self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        self._press_pos = event.globalPosition().toPoint()

    def mouseMoveEvent(self, event):
        if self._drag_offset is not None:
            self.move(event.globalPosition().toPoint() - self._drag_offset)

    def mouseReleaseEvent(self, event):
        # 松开时几乎没挪动 = 单击，触发聊天；挪动过 = 拖动
        if (
            self._press_pos is not None
            and (event.globalPosition().toPoint() - self._press_pos).manhattanLength() < 6
        ):
            self.chat_requested.emit()
        self._drag_offset = None
        self._press_pos = None

    def mouseDoubleClickEvent(self, event):
        self.controller.request_report()

    # ---- 气泡 ----
    def _ensure_bubble(self) -> QLabel:
        if self._bubble is None:
            self._bubble = QLabel()
            self._bubble.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self._bubble.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self._bubble.setStyleSheet(
                "QLabel { background: rgba(255,255,255,0.94); color: #333;"
                " border: 1px solid #ccc; border-radius: 12px;"
                " padding: 10px 14px; font-size: 13px; }"
            )
            self._bubble.setWordWrap(True)
            self._bubble.setMaximumWidth(340)
        return self._bubble

    def _place_bubble(self):
        self._bubble.adjustSize()
        screen = QApplication.primaryScreen().availableGeometry()
        x = min(
            max(self.x() + self.width() // 2 - self._bubble.width() // 2, screen.left()),
            screen.right() - self._bubble.width(),
        )
        # 默认挂在头顶；贴近屏幕顶部时改挂脚下
        y = self.y() - self._bubble.height() - 8
        if y < screen.top():
            y = self.y() + self.height() + 8
        self._bubble.move(x, y)

    def show_bubble(self, text: str, secs: int = 8):
        bubble = self._ensure_bubble()
        bubble.setText(text)
        bubble.show()
        self._place_bubble()
        QTimer.singleShot(secs * 1000, bubble.hide)

    # ---- 聊天流式回复：头顶气泡边收边显示 ----
    def stream_start(self):
        bubble = self._ensure_bubble()
        bubble.setText("…")
        bubble.show()
        self._place_bubble()

    def stream_chunk(self, text: str):
        if self._bubble is None or not self._bubble.isVisible():
            return
        self._bubble.setText(self._bubble.text() + text)
        self._place_bubble()

    def stream_done(self):
        if self._bubble is not None:
            QTimer.singleShot(8000, self._bubble.hide)


class ChatInput(QWidget):
    """单击桌宠后弹出的输入框（挂在宠物脚下，回车发送）。"""

    submitted = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.edit = QLineEdit()
        self.edit.setPlaceholderText("对小Q说点什么，回车发送…")
        self.edit.setFixedWidth(340)
        self.edit.setStyleSheet(
            "QLineEdit { background: rgba(255,255,255,0.94); color: #333;"
            " border: 1px solid #ccc; border-radius: 12px;"
            " padding: 6px 12px; font-size: 13px; }"
        )
        self.edit.returnPressed.connect(self._submit)
        layout.addWidget(self.edit)
        self.setLayout(layout)

    def _submit(self):
        text = self.edit.text().strip()
        if text:
            self.submitted.emit(text)
        self.edit.clear()

    def toggle_near(self, pet: PetWindow):
        if self.isVisible():
            self.hide()
            return
        self.edit.clear()
        self.setFixedWidth(340)
        self.setFixedHeight(self.edit.sizeHint().height())
        screen = QApplication.primaryScreen().availableGeometry()
        x = min(
            max(pet.x() + pet.width() // 2 - self.width() // 2, screen.left()),
            screen.right() - self.width(),
        )
        self.move(x, pet.y() + pet.height() + 8)
        self.show()
        self.raise_()
        self.activateWindow()
        self.edit.setFocus(Qt.FocusReason.OtherFocusReason)


class Controller(QObject):
    """采样 → 会话聚合 → 后台 LLM 分析 → 每日报告 + 对话。"""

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
        self.sampler = QTimer()
        self.sampler.timeout.connect(self._tick)

    def start(self):
        self.sampler.start(settings.sample_interval_s * 1000)
        threading.Thread(target=self._analysis_loop, daemon=True).start()

    def shutdown(self):
        self.sampler.stop()
        self._close_session()

    # ---- 采样与会话聚合 ----
    def _tick(self):
        if idle_seconds() >= settings.idle_break_s:
            self._close_session()  # 挂机超过阈值就不算“在看”
            return
        title, process = active_window()
        if not title:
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

    # ---- 后台 LLM 分析 ----
    def _analysis_loop(self):
        while True:
            time.sleep(settings.analyze_every_s)
            try:
                pending = self.store.unanalyzed()
                if not pending:
                    continue
                results = brain.analyze_sessions(pending)
                for r in results:
                    self.store.update_analysis(r["id"], r["category"], r["topic"], r["summary"])
                if results:
                    self.bubble.emit(f"我把你刚才做过的事看懂啦，记到小本本上了 ✍️（{len(results)} 条）")
            except Exception as exc:  # 网络抖动等不打断主循环
                print("[pet] analysis error:", exc)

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
                chat.chat(text, ctx, on_chunk=self.chat_chunk.emit)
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
    def __init__(self, text: str):
        super().__init__()
        self.setWindowTitle("今日成长报告 🌱")
        self.resize(420, 260)
        layout = QVBoxLayout(self)
        browser = QTextBrowser()
        browser.setPlainText(text)
        layout.addWidget(browser)


APP = None
_open_dialogs: list[ReportDialog] = []


def show_report_dialog(text: str, pet: PetWindow):
    dlg = ReportDialog(text)
    _open_dialogs.append(dlg)
    dlg.finished.connect(lambda _=0, d=dlg: _open_dialogs.remove(d) if d in _open_dialogs else None)
    dlg.show()
    pet.show_bubble(text, 12)


def main():
    global APP
    APP = QApplication(sys.argv)
    APP.setApplicationName("xiaoq-pet")
    APP.setQuitOnLastWindowClosed(False)  # 关掉宠物窗口走托盘，不退出

    store = Store(settings.db_path)
    controller = Controller(store)
    controller.start()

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
    act_report = menu.addAction("今日成长报告 🌱")
    act_report.triggered.connect(controller.request_report)
    act_quit = menu.addAction("退出")
    act_quit.triggered.connect(lambda: (controller.shutdown(), APP.quit()))
    tray.setContextMenu(menu)
    tray.show()

    pet.show()
    pet.show_bubble("我上线啦🐣 单击我聊天，双击我看成长报告，拖动可以挪窝~", 6)

    APP.exec()


if __name__ == "__main__":
    main()
