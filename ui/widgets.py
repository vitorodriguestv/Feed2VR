import os
import subprocess
import webbrowser
from datetime import datetime
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QEvent, QObject, QRunnable, Qt, QThreadPool, Signal
from PySide6.QtGui import QAction, QColor, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QFrame, QHBoxLayout, QLabel,
    QMenu, QPushButton, QScrollArea, QSizePolicy, QTreeWidget, QVBoxLayout, QWidget,
)

from Feed2VR.core.fetcher import download_thumbnail, get_cached_thumb_path

def find_chrome_executable(chrome_path: str = "") -> Optional[str]:
    candidates = [chrome_path] if chrome_path else []
    candidates += [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for path in candidates:
        if path and os.path.exists(path):
            return path
    return None

def open_in_chrome(url: str, chrome_path: str = ""):
    if not url:
        return
    open_urls_in_chrome([url], chrome_path)

def open_urls_in_chrome(urls: List[str], chrome_path: str = ""):
    clean_urls = [u.strip() for u in urls if u and u.strip()]
    if not clean_urls:
        return
    exe = find_chrome_executable(chrome_path)
    if exe:
        # Launch in batches of 15 to avoid Windows command-line length limits
        for i in range(0, len(clean_urls), 15):
            batch = clean_urls[i:i + 15]
            try:
                subprocess.Popen([exe] + batch)
            except Exception:
                for u in batch:
                    webbrowser.open_new_tab(u)
    else:
        for u in clean_urls:
            webbrowser.open_new_tab(u)

def format_relative_time(dt_str: str) -> str:
    try:
        dt = datetime.strptime(dt_str[:19], "%Y-%m-%d %H:%M:%S")
        diff = datetime.now() - dt
        secs = int(diff.total_seconds())
        if secs < 0:
            return "now"
        if secs < 3600:
            return f"{max(1, secs // 60)}min"
        if secs < 86400:
            return f"{secs // 3600}h"
        if secs < 86400 * 30:
            return f"{secs // 86400}d"
        return dt.strftime("%d-%m-%y")
    except Exception:
        return ""

def format_full_time(dt_str: str) -> str:
    try:
        dt = datetime.strptime(dt_str[:19], "%Y-%m-%d %H:%M:%S")
        return dt.strftime("%d-%m-%y %H:%M")
    except Exception:
        return dt_str

class NoWheelComboFilter(QObject):
    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel and isinstance(obj, QComboBox):
            event.ignore()
            return True
        return super().eventFilter(obj, event)

class SidebarTreeWidget(QTreeWidget):
    """Supports drag-and-drop reordering for folders AND feeds inside/across folders."""
    order_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

    def dropEvent(self, event):
        src = self.currentItem()
        if not src:
            event.ignore()
            return
        src_data = src.data(0, Qt.ItemDataRole.UserRole) or {}
        src_type = src_data.get("type")

        if src_type == "scope":
            event.ignore()
            return

        target = self.itemAt(event.position().toPoint())
        drop_pos = self.dropIndicatorPosition()

        if src_type == "folder":
            # Prevent dropping a folder inside another item or above fixed scope items
            if drop_pos == QAbstractItemView.DropIndicatorPosition.OnItem:
                event.ignore()
                return
            if target:
                t_data = target.data(0, Qt.ItemDataRole.UserRole) or {}
                if t_data.get("type") == "scope" or target.parent() is not None:
                    event.ignore()
                    return
            super().dropEvent(event)
            self.order_changed.emit()
            return

        if src_type == "feed":
            if not target:
                event.ignore()
                return
            t_data = target.data(0, Qt.ItemDataRole.UserRole) or {}
            t_type = t_data.get("type")
            # A feed can be dropped ON a folder, or ABOVE/BELOW another feed inside a folder
            if t_type == "folder" and drop_pos == QAbstractItemView.DropIndicatorPosition.OnItem:
                super().dropEvent(event)
                self.order_changed.emit()
                return
            if t_type == "feed" and drop_pos in (
                QAbstractItemView.DropIndicatorPosition.AboveItem,
                QAbstractItemView.DropIndicatorPosition.BelowItem,
            ):
                super().dropEvent(event)
                self.order_changed.emit()
                return
            event.ignore()
            return

        event.ignore()

class _ThumbSignals(QObject):
    loaded = Signal(str, str)

class _ThumbWorker(QRunnable):
    def __init__(self, url: str):
        super().__init__()
        self.url = url
        self.signals = _ThumbSignals()

    def run(self):
        path = download_thumbnail(self.url)
        if path:
            self.signals.loaded.emit(self.url, path)

def rounded_pixmap(pix: QPixmap, w: int, h: int, radius: int = 8, dimmed: bool = False) -> QPixmap:
    scaled = pix.scaled(w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding, Qt.TransformationMode.SmoothTransformation)
    x = max(0, (scaled.width() - w) // 2)
    y = max(0, (scaled.height() - h) // 2)
    cropped = scaled.copy(x, y, w, h)
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    path = QPainterPath()
    path.addRoundedRect(0, 0, w, h, radius, radius)
    p.setClipPath(path)
    p.drawPixmap(0, 0, cropped)
    if dimmed:
        p.fillRect(0, 0, w, h, QColor(18, 18, 18, 130))
    p.end()
    return out

class ArticleCardWidget(QFrame):
    clicked = Signal(dict)
    middle_clicked = Signal(dict)
    open_now_requested = Signal(dict)
    queue_tab_requested = Signal(dict)
    toggle_read_requested = Signal(int, bool)
    mark_above_requested = Signal(int)
    mark_below_requested = Signal(int)

    def __init__(self, article: Dict[str, Any], view_mode: str = "cards", thumb_pool: Optional[QThreadPool] = None, is_queued: bool = False, is_saved: bool = False):
        super().__init__()
        self.article = article
        self.view_mode = view_mode
        self.thumb_pool = thumb_pool
        self.is_read = bool(article.get("is_read", 0))
        self.is_queued = is_queued
        self.is_saved = is_saved     # on Read Later (0.4)
        # Main window adds Read Later, boards and Obsidian items to the right-click menu.
        self.extra_menu = None
        self.is_current = False  # keyboard selection (J / K)
        self._raw_pixmap: Optional[QPixmap] = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("ArticleCard")
        self._build_ui()
        self._apply_read_style()
        self._load_thumb()

    def _build_ui(self):
        title_txt = self.article.get("title", "Untitled")
        feed_txt = self.article.get("feed_title", "")
        rel_t = format_relative_time(self.article.get("published_at", ""))
        sim_n = self.article.get("similar_count", 0)
        self._base_meta = f"{feed_txt} / {rel_t}" if rel_t else feed_txt
        if sim_n > 0:
            self._base_meta += f"  •  +{sim_n} similar"
        summary_txt = (self.article.get("summary") or "").strip()

        self.setToolTip(title_txt)

        if self.view_mode == "title":
            lay = QHBoxLayout(self)
            lay.setContentsMargins(12, 8, 12, 8)
            lay.setSpacing(12)
            self.thumb_lbl = None
            self.title_lbl = QLabel(title_txt)
            self.title_lbl.setWordWrap(False)
            self.meta_lbl = QLabel(self._base_meta)
            self.meta_lbl.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
            self.summary_lbl = None
            lay.addWidget(self.title_lbl, 1)
            lay.addWidget(self.meta_lbl, 0)
            self.setFixedHeight(38)
        elif self.view_mode == "magazine":
            lay = QHBoxLayout(self)
            lay.setContentsMargins(10, 10, 10, 10)
            lay.setSpacing(14)
            self.thumb_lbl = QLabel()
            self.thumb_lbl.setFixedSize(160, 96)
            self.thumb_lbl.setStyleSheet("background-color: #1F1F1F; border-radius: 8px;")
            lay.addWidget(self.thumb_lbl, 0, Qt.AlignmentFlag.AlignTop)

            text_col = QVBoxLayout()
            text_col.setSpacing(4)
            self.title_lbl = QLabel(title_txt)
            self.title_lbl.setWordWrap(True)
            self.meta_lbl = QLabel(self._base_meta)
            self.summary_lbl = QLabel(summary_txt[:200] + ("..." if len(summary_txt) > 200 else ""))
            self.summary_lbl.setWordWrap(True)
            text_col.addWidget(self.title_lbl)
            text_col.addWidget(self.meta_lbl)
            if summary_txt:
                text_col.addWidget(self.summary_lbl)
            text_col.addStretch(1)
            lay.addLayout(text_col, 1)
        else:
            lay = QVBoxLayout(self)
            lay.setContentsMargins(6, 6, 6, 12)
            lay.setSpacing(6)
            self.thumb_lbl = QLabel()
            self.thumb_lbl.setFixedSize(290, 163)
            self.thumb_lbl.setStyleSheet("background-color: #1D1D1D; border-radius: 8px;")
            self.thumb_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lay.addWidget(self.thumb_lbl)

            self.title_lbl = QLabel(title_txt)
            self.title_lbl.setWordWrap(True)
            self.title_lbl.setMaximumHeight(64)
            lay.addWidget(self.title_lbl)

            self.meta_lbl = QLabel(self._base_meta)
            lay.addWidget(self.meta_lbl)

            self.summary_lbl = QLabel(summary_txt[:150] + ("..." if len(summary_txt) > 150 else ""))
            self.summary_lbl.setWordWrap(True)
            self.summary_lbl.setMaximumHeight(54)
            if summary_txt:
                lay.addWidget(self.summary_lbl)
            lay.addStretch(1)
            self.setFixedWidth(306)

    def set_current(self, current: bool):
        if self.is_current != current:
            self.is_current = current
            self._apply_read_style()

    def _apply_read_style(self):
        meta_text = f"{self._base_meta}  •  Queued" if self.is_queued else self._base_meta
        if self.is_saved:
            meta_text += "  •  Read Later"
        self.meta_lbl.setText(meta_text)

        if self.is_read:
            self.title_lbl.setStyleSheet("color: #777777; font-weight: 600; font-size: 14px; background: transparent;")
            meta_col = "#2BB24C" if self.is_queued else "#595959"
            self.meta_lbl.setStyleSheet(f"color: {meta_col}; font-size: 12px; background: transparent;")
            if self.summary_lbl:
                self.summary_lbl.setStyleSheet("color: #555555; font-size: 12px; background: transparent;")
        else:
            self.title_lbl.setStyleSheet("color: #F0F0F0; font-weight: 600; font-size: 14px; background: transparent;")
            meta_col = "#36C759" if self.is_queued else "#9A9A9A"
            self.meta_lbl.setStyleSheet(f"color: {meta_col}; font-size: 12px; background: transparent;")
            if self.summary_lbl:
                self.summary_lbl.setStyleSheet("color: #888888; font-size: 12px; background: transparent;")

        if self.is_current:
            border = "1px solid #4A9EFF;"
        else:
            border = "1px solid #2BB24C;" if self.is_queued else "1px solid transparent;"
        bg = "#1D1D1D" if self.is_current else "transparent"
        self.setStyleSheet(f"""
            QFrame#ArticleCard {{
                background-color: {bg};
                border: {border}
                border-radius: 8px;
            }}
            QFrame#ArticleCard:hover {{
                background-color: #1D1D1D;
            }}
        """)
        if self._raw_pixmap and self.thumb_lbl:
            self.thumb_lbl.setPixmap(rounded_pixmap(
                self._raw_pixmap, self.thumb_lbl.width(), self.thumb_lbl.height(), 8, dimmed=self.is_read
            ))

    def set_read_state(self, is_read: bool):
        if self.is_read == is_read:
            return
        self.is_read = is_read
        self.article["is_read"] = 1 if is_read else 0
        self._apply_read_style()

    def set_saved_state(self, saved: bool):
        if self.is_saved == saved:
            return
        self.is_saved = saved
        self._apply_read_style()

    def set_queued_state(self, queued: bool):
        if self.is_queued == queued:
            return
        self.is_queued = queued
        self._apply_read_style()

    def _load_thumb(self):
        if not self.thumb_lbl:
            return
        img_url = self.article.get("image_url", "")
        if not img_url:
            return
        cached = get_cached_thumb_path(img_url)
        if os.path.exists(cached) and os.path.getsize(cached) > 200:
            self._on_thumb_ready(img_url, cached)
        elif self.thumb_pool:
            w = _ThumbWorker(img_url)
            w.signals.loaded.connect(self._on_thumb_ready)
            self.thumb_pool.start(w)

    def _on_thumb_ready(self, url: str, path: str):
        if not self.thumb_lbl:
            return
        pix = QPixmap(path)
        if not pix.isNull():
            self._raw_pixmap = pix
            self.thumb_lbl.setPixmap(rounded_pixmap(
                pix, self.thumb_lbl.width(), self.thumb_lbl.height(), 8, dimmed=self.is_read
            ))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self.middle_clicked.emit(self.article)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.article)
            event.accept()
            return
        super().mousePressEvent(event)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        act_queue = QAction("Add to Background Tab Queue", self)
        act_queue.triggered.connect(lambda: self.queue_tab_requested.emit(self.article))
        menu.addAction(act_queue)

        act_open = QAction("Open Now in Chrome", self)
        act_open.triggered.connect(lambda: self.open_now_requested.emit(self.article))
        menu.addAction(act_open)

        act_copy = QAction("Copy URL", self)
        act_copy.triggered.connect(lambda: QApplication.clipboard().setText(self.article.get("url", "")))
        menu.addAction(act_copy)

        menu.addSeparator()
        act_read = QAction("Mark as Unread" if self.is_read else "Mark as Read", self)
        act_read.triggered.connect(lambda: self.toggle_read_requested.emit(self.article["id"], not self.is_read))
        menu.addAction(act_read)

        act_above = QAction("Mark Above as Read", self)
        act_above.triggered.connect(lambda: self.mark_above_requested.emit(self.article["id"]))
        menu.addAction(act_above)

        act_below = QAction("Mark Below as Read", self)
        act_below.triggered.connect(lambda: self.mark_below_requested.emit(self.article["id"]))
        menu.addAction(act_below)

        if self.extra_menu is not None:
            menu.addSeparator()
            self.extra_menu(menu, self.article)

        menu.exec(event.globalPos())

class EndOfFeedWidget(QWidget):
    mark_all_clicked = Signal()
    load_more_clicked = Signal()

    def __init__(self, count: int, has_more: bool = False):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 24, 16, 36)
        lay.setSpacing(12)

        if has_more:
            more = QPushButton("Load more")
            more.setObjectName("MarkAllBottomBtn")
            more.setCursor(Qt.CursorShape.PointingHandCursor)
            more.setToolTip("Show the next older articles in this view")
            more.clicked.connect(self.load_more_clicked.emit)
            lay.addWidget(more)

        lbl = QLabel("More articles below" if has_more else "End of feed")
        lbl.setStyleSheet("color: #9A9A9A; font-size: 13px;")
        lay.addWidget(lbl)

        btn = QPushButton("Mark all as read")
        btn.setObjectName("MarkAllBottomBtn")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(self.mark_all_clicked.emit)
        lay.addWidget(btn)

        rev = QLabel(f"Reviewed {count} article{'s' if count != 1 else ''}")
        rev.setAlignment(Qt.AlignmentFlag.AlignCenter)
        rev.setStyleSheet("color: #777777; font-size: 12px;")
        lay.addWidget(rev)

class AllDoneWidget(QWidget):
    view_all_clicked = Signal()

    def __init__(self, retention_days: int = 15):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.setSpacing(14)

        icon_lbl = QLabel("✓")
        icon_lbl.setFixedSize(76, 76)
        icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_lbl.setStyleSheet("""
            background-color: #1D2620;
            color: #2BB24C;
            border: 2px solid #2BB24C;
            border-radius: 38px;
            font-size: 34px;
            font-weight: 700;
        """)
        lay.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignCenter)

        title = QLabel("All done!")
        title.setStyleSheet("color: #F0F0F0; font-size: 18px; font-weight: 700;")
        lay.addWidget(title, 0, Qt.AlignmentFlag.AlignCenter)

        sub = QLabel(f"All articles have either been read by you or are\nmore than {retention_days} days old.")
        sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sub.setStyleSheet("color: #9A9A9A; font-size: 13px;")
        lay.addWidget(sub, 0, Qt.AlignmentFlag.AlignCenter)

        btn = QPushButton("View all articles")
        btn.setObjectName("GreenBtn")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedWidth(160)
        btn.clicked.connect(self.view_all_clicked.emit)
        lay.addWidget(btn, 0, Qt.AlignmentFlag.AlignCenter)

class SlideOverReader(QFrame):
    closed = Signal()
    open_chrome_requested = Signal(str)
    queue_tab_requested = Signal(dict)
    toggle_read_requested = Signal(int, bool)
    read_later_requested = Signal(dict)     # 0.4
    obsidian_requested = Signal(dict)       # 0.4

    def __init__(self, parent=None):
        super().__init__(parent)
        self.article: Optional[Dict[str, Any]] = None
        self.setStyleSheet("QFrame { background-color: #1A1A1A; border-left: 1px solid #2E2E2E; }")
        self._build_ui()
        self.hide()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 24)
        root.setSpacing(14)

        top = QHBoxLayout()
        self.btn_close = QPushButton("✕")
        self.btn_close.setFixedSize(32, 32)
        self.btn_close.clicked.connect(self.close_reader)
        top.addWidget(self.btn_close)
        top.addStretch(1)

        self.btn_queue = QPushButton("+ Queue Tab")
        self.btn_queue.clicked.connect(self._queue_tab)
        top.addWidget(self.btn_queue)

        self.btn_copy = QPushButton("Copy URL")
        self.btn_copy.clicked.connect(self._copy_url)
        top.addWidget(self.btn_copy)

        self.btn_toggle_read = QPushButton("Mark Unread")
        self.btn_toggle_read.clicked.connect(self._toggle_read)
        top.addWidget(self.btn_toggle_read)

        self.btn_later = QPushButton("Read Later")
        self.btn_later.setToolTip("Save to Read Later, or remove it (S)")
        self.btn_later.clicked.connect(lambda: self.article and self.read_later_requested.emit(self.article))
        top.addWidget(self.btn_later)

        self.btn_obsidian = QPushButton("Obsidian")
        self.btn_obsidian.setToolTip("Save as a Markdown note in the Obsidian folder (Settings)")
        self.btn_obsidian.clicked.connect(lambda: self.article and self.obsidian_requested.emit(self.article))
        top.addWidget(self.btn_obsidian)
        root.addLayout(top)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        self.body_lay = QVBoxLayout(inner)
        self.body_lay.setContentsMargins(0, 0, 8, 0)
        self.body_lay.setSpacing(14)

        self.title_lbl = QLabel()
        self.title_lbl.setWordWrap(True)
        self.title_lbl.setStyleSheet("color: #FFFFFF; font-size: 22px; font-weight: 700;")
        self.body_lay.addWidget(self.title_lbl)

        self.meta_lbl = QLabel()
        self.meta_lbl.setStyleSheet("color: #9A9A9A; font-size: 13px;")
        self.body_lay.addWidget(self.meta_lbl)

        self.img_lbl = QLabel()
        self.img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.img_lbl.hide()
        self.body_lay.addWidget(self.img_lbl)

        self.content_lbl = QLabel()
        self.content_lbl.setWordWrap(True)
        self.content_lbl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.content_lbl.setStyleSheet("color: #DCDCDC; font-size: 15px;")
        self.body_lay.addWidget(self.content_lbl)

        self.btn_visit = QPushButton("Visit website (Chrome)")
        self.btn_visit.setObjectName("MarkAllBottomBtn")
        self.btn_visit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_visit.clicked.connect(self._open_chrome)
        self.body_lay.addWidget(self.btn_visit)
        self.body_lay.addStretch(1)

        scroll.setWidget(inner)
        root.addWidget(scroll, 1)

    def show_article(self, article: Dict[str, Any], font_size: int = 15):
        self.article = article
        self.title_lbl.setText(article.get("title", "Untitled"))
        pub = format_full_time(article.get("published_at", ""))
        author = f" • {article['author']}" if article.get("author") else ""
        self.meta_lbl.setText(f"{article.get('feed_title', '')}{author} / {pub}")
        self.content_lbl.setStyleSheet(f"color: #DCDCDC; font-size: {font_size}px;")
        body = article.get("content") or article.get("summary") or "No preview text available. Click below to open in Chrome."
        self.content_lbl.setText(body)

        img_url = article.get("image_url", "")
        cached = get_cached_thumb_path(img_url) if img_url else ""
        if cached and os.path.exists(cached):
            pix = QPixmap(cached)
            if not pix.isNull():
                self.img_lbl.setPixmap(rounded_pixmap(pix, 580, 326, 10))
                self.img_lbl.show()
            else:
                self.img_lbl.hide()
        else:
            self.img_lbl.hide()

        self.btn_toggle_read.setText("Mark Unread" if article.get("is_read") else "Mark Read")
        # Board items are copies, not feed articles: no read state to change.
        self.btn_toggle_read.setVisible(not article.get("board_item"))
        self.show()
        self.raise_()

    def set_saved(self, saved: bool):
        self.btn_later.setText("\u2713 Read Later" if saved else "Read Later")

    def close_reader(self):
        self.hide()
        self.closed.emit()

    def _copy_url(self):
        if self.article:
            QApplication.clipboard().setText(self.article.get("url", ""))

    def _queue_tab(self):
        if self.article:
            self.queue_tab_requested.emit(self.article)

    def _open_chrome(self):
        if self.article:
            self.open_chrome_requested.emit(self.article.get("url", ""))

    def _toggle_read(self):
        if self.article:
            new_state = not bool(self.article.get("is_read"))
            self.article["is_read"] = 1 if new_state else 0
            self.btn_toggle_read.setText("Mark Unread" if new_state else "Mark Read")
            self.toggle_read_requested.emit(self.article["id"], new_state)
