import base64
import os
import threading
from typing import Any, Dict, List, Optional

from PySide6.QtCore import QByteArray, Qt, QThread, QThreadPool, QTimer, Signal
from PySide6.QtGui import QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QComboBox, QGridLayout, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QMainWindow, QMenu, QMessageBox, QPushButton, QScrollArea,
    QSplitter, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from Feed2VR.core import APP_NAME
from Feed2VR.core.db import AppDatabase
from Feed2VR.core.obsidian import save_article
from Feed2VR.core.dedup import apply_mute_filters, deduplicate_articles
from Feed2VR.core.fetcher import refresh_feeds_batch
from Feed2VR.core.opml_io import import_opml
from Feed2VR.core.paths import ASSETS_DIR, DEFAULT_OPML_PATH
from Feed2VR.ui.dialogs import (
    AddFeedDialog, ManageFeedsDialog, MuteFiltersDialog, SettingsDialog, TabQueueDialog,
)
from Feed2VR.ui.styles import apply_dark_titlebar, get_stylesheet
from Feed2VR.ui.widgets import (
    AllDoneWidget, ArticleCardWidget, EndOfFeedWidget, SidebarTreeWidget,
    SlideOverReader, open_in_chrome, open_urls_in_chrome,
)
from Feed2VR.core import errlog


class RefreshWorker(QThread):
    progress = Signal(int, int, str)
    finished_scan = Signal(int, int)

    def __init__(self, db: AppDatabase, feeds: List[Dict[str, Any]], og_fallback: bool):
        super().__init__()
        self.db = db
        self.feeds = feeds
        self.og_fallback = og_fallback
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        added, errs = refresh_feeds_batch(
            self.db,
            self.feeds,
            og_fallback=self.og_fallback,
            progress_cb=lambda d, t, name: self.progress.emit(d, t, name),
            cancel_check=self._cancel.is_set,
        )
        self.finished_scan.emit(added, errs)


class MainWindow(QMainWindow):
    def __init__(self, db: AppDatabase, standalone: bool = True):
        super().__init__()
        self.db = db
        # standalone=False: shown as a page inside Hub2VR, which owns the window.
        self.standalone = standalone
        # On this window, not the application, so other apps keep their own look.
        self.setStyleSheet(get_stylesheet())
        # The shortcuts work only while focus is on this page, so it must take focus.
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setWindowTitle(APP_NAME)
        icon_path = os.path.join(ASSETS_DIR, "app_icon.png")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self.thumb_pool = QThreadPool.globalInstance()
        self.thumb_pool.setMaxThreadCount(6)

        self.current_scope = "all"
        self.current_folder_id: Optional[int] = None
        self.current_feed_id: Optional[int] = None
        self.current_board_id: Optional[int] = None    # Read Later or a board (0.4)
        self._saved_urls: set = set()                    # URLs on Read Later
        self.current_title = "All"
        self.unread_only = True
        self.current_view_mode = self.db.get_setting("default_view_mode", "cards")
        self.card_widgets: List[ArticleCardWidget] = []
        self._cur_card = -1          # keyboard selection for J / K / M / V
        self._page_size = 240        # articles per page; "Load more" adds another page
        self._view_limit = self._page_size
        self._view_key = None
        self.undo_stack: List[List[int]] = []
        self.refresh_worker: Optional[RefreshWorker] = None

        if len(self.db.get_feeds(include_archived=True)) == 0 and os.path.exists(DEFAULT_OPML_PATH):
            try:
                import_opml(self.db, DEFAULT_OPML_PATH, auto_archive_z=False)
            except Exception as _e:
                errlog.log("ui/main_window.py:MainWindow.__init__", _e)

        self._build_ui()
        self._setup_shortcuts()
        if self.standalone:
            self._restore_geometry()
            apply_dark_titlebar(self)

        self._reload_sidebar()
        self._update_tab_queue_button()
        self._reload_articles()

        self.refresh_timer = QTimer(self)
        self.refresh_timer.timeout.connect(self.start_refresh)
        self._configure_timer()

        if self.db.get_setting("refresh_on_startup", True):
            QTimer.singleShot(600, self.start_refresh)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_lay = QHBoxLayout(central)
        main_lay.setContentsMargins(0, 0, 0, 0)
        main_lay.setSpacing(0)

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        main_lay.addWidget(self.splitter)

        # --- LEFT SIDEBAR ---
        sidebar = QWidget()
        sidebar.setStyleSheet("background-color: #181818;")
        s_lay = QVBoxLayout(sidebar)
        s_lay.setContentsMargins(10, 12, 10, 10)
        s_lay.setSpacing(8)

        brand_row = QHBoxLayout()
        logo_lbl = QLabel()
        icon_path = os.path.join(ASSETS_DIR, "app_icon.png")
        if os.path.exists(icon_path):
            logo_lbl.setPixmap(QPixmap(icon_path).scaled(24, 24, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        name_lbl = QLabel(APP_NAME)
        name_lbl.setStyleSheet("font-size: 16px; font-weight: 700; color: #FFFFFF;")
        brand_row.addWidget(logo_lbl)
        brand_row.addWidget(name_lbl)
        brand_row.addStretch(1)

        btn_az = QPushButton("A–Z")
        btn_az.setFixedWidth(44)
        btn_az.setToolTip("Sort folders & sources alphabetically")
        btn_az.clicked.connect(self._show_sort_menu)
        brand_row.addWidget(btn_az)
        s_lay.addLayout(brand_row)

        self.tree = SidebarTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(16)
        self.tree.itemClicked.connect(self._on_sidebar_clicked)
        self.tree.order_changed.connect(self._persist_sidebar_drag_order)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_sidebar_context_menu)
        s_lay.addWidget(self.tree, 1)

        btn_add = QPushButton("+ Follow Sources")
        btn_add.clicked.connect(self._open_add_feed)
        s_lay.addWidget(btn_add)

        row_util = QHBoxLayout()
        btn_mute = QPushButton("Mute")
        btn_mute.clicked.connect(self._open_mute_filters)
        btn_audit = QPushButton("Audit")
        btn_audit.setToolTip("Review source errors & inactive feeds")
        btn_audit.clicked.connect(lambda: self._open_settings(initial_tab=1))
        btn_set = QPushButton("⚙")
        btn_set.setFixedWidth(34)
        btn_set.setToolTip("Settings")
        btn_set.clicked.connect(lambda: self._open_settings(initial_tab=0))
        row_util.addWidget(btn_mute)
        row_util.addWidget(btn_audit)
        row_util.addWidget(btn_set)
        s_lay.addLayout(row_util)

        self.splitter.addWidget(sidebar)

        # --- RIGHT CONTENT AREA ---
        right = QWidget()
        r_lay = QVBoxLayout(right)
        r_lay.setContentsMargins(20, 14, 20, 0)
        r_lay.setSpacing(10)

        top_bar = QHBoxLayout()
        self.hdr_title = QLabel("All")
        self.hdr_title.setStyleSheet("font-size: 24px; font-weight: 700; color: #FFFFFF;")
        top_bar.addWidget(self.hdr_title)
        self.flash_lbl = QLabel("")
        self.flash_lbl.setStyleSheet("color: #36C759; font-size: 12px; padding-left: 12px;")
        top_bar.addWidget(self.flash_lbl)
        top_bar.addStretch(1)

        self.btn_briefing = QPushButton("Briefing")
        self.btn_briefing.setToolTip("Best stories first: same news merged, scored by your interests, summarised by the local AI")
        self.btn_briefing.clicked.connect(self._open_briefing)
        top_bar.addWidget(self.btn_briefing)
        self.briefing_win = None
        self._briefing_timer = QTimer(self); self._briefing_timer.timeout.connect(self._update_briefing_btn)
        self._briefing_timer.start(120_000); QTimer.singleShot(1500, self._update_briefing_btn)

        # Global Background Tab Queue Button + Manage Button
        self.btn_open_tabs = QPushButton("Open Tabs (0)")
        self.btn_open_tabs.setToolTip("Open all middle-clicked articles in Chrome at once (Right-click to manage)")
        self.btn_open_tabs.clicked.connect(self._open_queued_tabs)
        self.btn_open_tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.btn_open_tabs.customContextMenuRequested.connect(self._tab_queue_context_menu)
        top_bar.addWidget(self.btn_open_tabs)

        self.btn_manage_tabs = QPushButton("▾")
        self.btn_manage_tabs.setFixedWidth(28)
        self.btn_manage_tabs.setToolTip("Review or clear queued tabs")
        self.btn_manage_tabs.clicked.connect(self._open_tab_queue_dialog)
        top_bar.addWidget(self.btn_manage_tabs)

        self.search_box = QLineEdit()
        self.search_box.setPlaceholderText("Search (Ctrl+F)...")
        self.search_box.setFixedWidth(185)
        self.search_box.returnPressed.connect(self._reload_articles)
        self.search_box.textChanged.connect(self._on_search_changed)
        top_bar.addWidget(self.search_box)

        self.cmb_view = QComboBox()
        self.cmb_view.addItem("Cards", "cards")
        self.cmb_view.addItem("Magazine", "magazine")
        self.cmb_view.addItem("Title-Only", "title")
        self.cmb_view.currentIndexChanged.connect(self._on_view_mode_changed)
        top_bar.addWidget(self.cmb_view)

        self.btn_unread_toggle = QPushButton("Unread Only")
        self.btn_unread_toggle.setCheckable(True)
        self.btn_unread_toggle.setChecked(True)
        self.btn_unread_toggle.clicked.connect(self._toggle_unread_only)
        top_bar.addWidget(self.btn_unread_toggle)

        self.btn_mark_all = QPushButton("✓")
        self.btn_mark_all.setToolTip("Mark all as read")
        self.btn_mark_all.setFixedWidth(36)
        self.btn_mark_all.clicked.connect(self._mark_all_current_read)
        top_bar.addWidget(self.btn_mark_all)

        self.btn_refresh = QPushButton("↻")
        self.btn_refresh.setToolTip("Refresh feeds (R)")
        self.btn_refresh.setFixedWidth(36)
        self.btn_refresh.clicked.connect(self.start_refresh)
        top_bar.addWidget(self.btn_refresh)

        r_lay.addLayout(top_bar)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.verticalScrollBar().valueChanged.connect(self._on_feed_scrolled)
        self.feed_container = QWidget()
        self.feed_layout = QVBoxLayout(self.feed_container)
        self.feed_layout.setContentsMargins(0, 6, 8, 24)
        self.feed_layout.setSpacing(12)
        self.scroll.setWidget(self.feed_container)
        r_lay.addWidget(self.scroll, 1)

        self.splitter.addWidget(right)
        self.splitter.setSizes([240, 1040])

        self.reader = SlideOverReader(self)
        self.reader.open_chrome_requested.connect(self._open_url_in_chrome)
        self.reader.queue_tab_requested.connect(self._queue_article_tab)
        self.reader.toggle_read_requested.connect(self._on_toggle_article_read)
        self.reader.read_later_requested.connect(self._toggle_read_later)
        self.reader.obsidian_requested.connect(self._save_to_obsidian)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.reader.isVisible():
            self._position_reader()

    def _position_reader(self):
        w = min(760, int(self.width() * 0.62))
        self.reader.setGeometry(self.width() - w, 0, w, self.height())

    def _setup_shortcuts(self):
        def add(keys, slot):
            QShortcut(QKeySequence(keys), self, slot,
                      context=Qt.ShortcutContext.WidgetWithChildrenShortcut)

        add("Escape", self._on_escape)
        add("Ctrl+F", lambda: self.search_box.setFocus())
        add("R", self.start_refresh)
        add("Ctrl+Z", self._undo_mark_read)
        add("J", lambda: self._step_article(1))
        add("K", lambda: self._step_article(-1))
        add("M", self._toggle_current_read)
        add("V", self._open_current_in_chrome)
        add("S", self._toggle_current_read_later)

    # --- Keyboard triage (Feedly style) ---
    def _current_card(self):
        if 0 <= self._cur_card < len(self.card_widgets):
            return self.card_widgets[self._cur_card]
        return None

    def _step_article(self, step: int):
        """J = next article, K = previous: selects it, opens it in the reader, marks it read."""
        if not self.card_widgets:
            return
        old = self._current_card()
        if old is None:
            new_idx = 0 if step > 0 else len(self.card_widgets) - 1
        else:
            new_idx = max(0, min(len(self.card_widgets) - 1, self._cur_card + step))
        if old is not None:
            old.set_current(False)
        self._cur_card = new_idx
        card = self.card_widgets[new_idx]
        card.set_current(True)
        self.scroll.ensureWidgetVisible(card, 0, 60)
        self._on_article_clicked(card.article)

    def _toggle_current_read(self):
        """M = mark the selected article read / unread."""
        card = self._current_card()
        if card is not None:
            self._on_toggle_article_read(card.article["id"], not card.is_read)

    def _open_current_in_chrome(self):
        """V = open the selected article in Chrome."""
        card = self._current_card()
        if card is not None:
            self._on_article_open_now(card.article)

    def _load_more(self):
        """Show the next page of older articles, keeping the scroll position."""
        pos = self.scroll.verticalScrollBar().value()
        self._view_limit += self._page_size
        self._reload_articles(keep_limit=True)
        QTimer.singleShot(0, lambda: self.scroll.verticalScrollBar().setValue(pos))

    def _on_escape(self):
        if self.reader.isVisible():
            self.reader.close_reader()
        elif self.search_box.hasFocus():
            self.search_box.clear()
            self.setFocus()  # not clearFocus(): shortcuts need focus on this page

    def _configure_timer(self):
        if self.db.get_setting("refresh_timer_enabled", True):
            mins = max(5, int(self.db.get_setting("refresh_interval_min", 30)))
            self.refresh_timer.start(mins * 60 * 1000)
        else:
            self.refresh_timer.stop()

    def _restore_geometry(self):
        geo_b64 = self.db.get_setting("window_geometry", "")
        if geo_b64:
            try:
                self.restoreGeometry(QByteArray(base64.b64decode(geo_b64)))
            except Exception:
                self.resize(1300, 820)
        else:
            self.resize(1300, 820)
        screen = QApplication.primaryScreen()
        if screen:
            avail = screen.availableGeometry()
            g = self.geometry()
            if g.height() > avail.height():
                g.setHeight(avail.height() - 40)
            if g.width() > avail.width():
                g.setWidth(avail.width() - 40)
            if not avail.contains(g.topLeft()):
                g.moveTopLeft(avail.topLeft())
            self.setGeometry(g)
        if self.db.get_setting("window_maximized", False):
            self.showMaximized()

    def showEvent(self, event):
        super().showEvent(event)
        focus = QApplication.focusWidget()
        if focus is None or not (focus is self or self.isAncestorOf(focus)):
            self.setFocus()

    def show_settings(self):
        self._open_settings(initial_tab=0)

    def is_busy(self) -> bool:
        return False  # a refresh can be stopped at any time without asking

    def shutdown(self, confirm: bool = True) -> bool:
        """Stop work and save. Feed2VR never needs to ask, so this returns True."""
        self.refresh_timer.stop()
        if self.refresh_worker and self.refresh_worker.isRunning():
            self.refresh_worker.cancel()
            self.refresh_worker.wait(1500)
        if self.standalone:
            self.db.set_setting("window_maximized", self.isMaximized())
            if not self.isMaximized():
                geo_b64 = base64.b64encode(bytes(self.saveGeometry())).decode("ascii")
                self.db.set_setting("window_geometry", geo_b64)
        return True

    def closeEvent(self, event):
        self.shutdown()
        super().closeEvent(event)

    # --- Global Background Tab Queue ---
    def _update_tab_queue_button(self):
        items = self.db.get_tab_queue()
        n = len(items)
        self.btn_open_tabs.setText(f"Open Tabs ({n})")
        self.btn_open_tabs.setEnabled(n > 0)
        self.btn_manage_tabs.setEnabled(n > 0)
        self.btn_open_tabs.setObjectName("QueueActiveBtn" if n > 0 else "")
        self.btn_open_tabs.style().unpolish(self.btn_open_tabs)
        self.btn_open_tabs.style().polish(self.btn_open_tabs)

    def _queue_article_tab(self, art: Dict[str, Any]):
        self.db.add_to_tab_queue(art)
        if not art.get("is_read"):
            self.db.mark_articles_read([art["id"]], True)
            self._set_card_read_ui(art["id"], True)
            self._reload_sidebar()
        for c in self.card_widgets:
            if c.article["id"] == art["id"]:
                c.set_queued_state(True)
                break
        self._update_tab_queue_button()

    def _open_queued_tabs(self):
        items = self.db.get_tab_queue()
        if not items:
            return
        chrome_path = str(self.db.get_setting("chrome_path", ""))
        open_urls_in_chrome([it["url"] for it in items], chrome_path)
        self.db.clear_tab_queue()
        self._update_tab_queue_button()
        for c in self.card_widgets:
            c.set_queued_state(False)

    def _open_tab_queue_dialog(self):
        dlg = TabQueueDialog(self.db, self)
        dlg.exec()
        self._update_tab_queue_button()
        q_urls = self.db.get_queued_urls()
        for c in self.card_widgets:
            c.set_queued_state(c.article.get("url", "") in q_urls)

    def _tab_queue_context_menu(self, pos):
        menu = QMenu(self)
        menu.addAction("Open All in Chrome").triggered.connect(self._open_queued_tabs)
        menu.addAction("Review / Edit Queue...").triggered.connect(self._open_tab_queue_dialog)
        menu.addSeparator()
        menu.addAction("Clear Queue").triggered.connect(self._clear_tab_queue)
        menu.exec(self.btn_open_tabs.mapToGlobal(pos))

    def _clear_tab_queue(self):
        self.db.clear_tab_queue()
        self._update_tab_queue_button()
        for c in self.card_widgets:
            c.set_queued_state(False)

    # --- Sidebar & Drag/Drop Ordering ---
    def _show_sort_menu(self):
        menu = QMenu(self)
        menu.addAction("Sort Folders Alphabetically (A–Z)").triggered.connect(
            lambda: (self.db.sort_folders_alphabetically(), self._reload_sidebar())
        )
        menu.addAction("Sort Sources Inside All Folders (A–Z)").triggered.connect(
            lambda: (self.db.sort_feeds_alphabetically(None), self._reload_sidebar())
        )
        menu.addAction("Sort Both Folders && Sources (A–Z)").triggered.connect(
            lambda: (self.db.sort_folders_alphabetically(), self.db.sort_feeds_alphabetically(None), self._reload_sidebar())
        )
        menu.exec(self.sender().mapToGlobal(self.sender().rect().bottomLeft()))

    def _reload_sidebar(self):
        expanded_folders = set()
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            d = it.data(0, Qt.ItemDataRole.UserRole) or {}
            if d.get("type") == "folder" and it.isExpanded():
                expanded_folders.add(d["folder_id"])

        self.tree.clear()
        total_unread = self.db.get_total_unread()

        def add_nav(label: str, data: dict):
            it = QTreeWidgetItem([label])
            it.setData(0, Qt.ItemDataRole.UserRole, data)
            it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsDragEnabled & ~Qt.ItemFlag.ItemIsDropEnabled)
            self.tree.addTopLevelItem(it)
            return it

        add_nav("Today", {"type": "scope", "scope": "today", "title": "Today"})
        add_nav("Recently Read", {"type": "scope", "scope": "recently_read", "title": "Recently Read"})
        all_txt = f"All   ({total_unread})" if total_unread > 0 else "All"
        add_nav(all_txt, {"type": "scope", "scope": "all", "title": "All"})

        # Read Later and boards (0.4): copies kept past the clean-up.
        for b in self.db.get_boards():
            cnt = f"   ({b['item_count']})" if b["item_count"] else ""
            label = f"{b['name']}{cnt}" if b["is_system"] else f"\u25b8 {b['name']}{cnt}"
            add_nav(label, {"type": "board", "board_id": b["id"], "title": b["name"],
                            "is_system": bool(b["is_system"])})
        self._saved_urls = self.db.get_board_urls(self.db.read_later_board_id())

        folders = self.db.get_folders(include_archived=False)
        for fl in folders:
            star = "★ " if fl["is_favorite"] else ""
            cnt = f"   ({fl['unread_count']})" if fl["unread_count"] > 0 else ""
            f_item = QTreeWidgetItem([f"{star}{fl['name']}{cnt}"])
            f_item.setData(0, Qt.ItemDataRole.UserRole, {
                "type": "folder",
                "folder_id": fl["id"],
                "title": fl["name"],
                "view_mode": fl.get("view_mode", "cards"),
                "is_favorite": bool(fl["is_favorite"]),
            })
            f_item.setFlags(f_item.flags() | Qt.ItemFlag.ItemIsDragEnabled | Qt.ItemFlag.ItemIsDropEnabled)
            feeds = self.db.get_feeds(folder_id=fl["id"], include_archived=False)
            for fd in feeds:
                fc = f" ({fd['unread_count']})" if fd["unread_count"] > 0 else ""
                c_item = QTreeWidgetItem([f"{fd['title']}{fc}"])
                c_item.setData(0, Qt.ItemDataRole.UserRole, {
                    "type": "feed",
                    "feed_id": fd["id"],
                    "folder_id": fl["id"],
                    "title": fd["title"],
                })
                c_item.setFlags((c_item.flags() | Qt.ItemFlag.ItemIsDragEnabled) & ~Qt.ItemFlag.ItemIsDropEnabled)
                f_item.addChild(c_item)
            self.tree.addTopLevelItem(f_item)
            if fl["id"] in expanded_folders:
                f_item.setExpanded(True)

    def _persist_sidebar_drag_order(self):
        folder_ids = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            d = top.data(0, Qt.ItemDataRole.UserRole) or {}
            if d.get("type") == "folder":
                fid = d["folder_id"]
                folder_ids.append(fid)
                child_feed_ids = []
                for j in range(top.childCount()):
                    ch = top.child(j)
                    cd = ch.data(0, Qt.ItemDataRole.UserRole) or {}
                    if cd.get("type") == "feed":
                        child_feed_ids.append(cd["feed_id"])
                if child_feed_ids:
                    self.db.save_feed_order(fid, child_feed_ids)
        if folder_ids:
            self.db.save_folder_order(folder_ids)
        self._reload_sidebar()

    def _on_sidebar_clicked(self, item: QTreeWidgetItem, col: int):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data:
            return
        t = data["type"]
        self.current_title = data["title"]
        self.current_board_id = None
        if t == "scope":
            self.current_scope = data["scope"]
            self.current_folder_id = None
            self.current_feed_id = None
        elif t == "board":
            self.current_scope = "board"
            self.current_board_id = data["board_id"]
            self.current_folder_id = None
            self.current_feed_id = None
        elif t == "folder":
            self.current_scope = "folder"
            self.current_folder_id = data["folder_id"]
            self.current_feed_id = None
            vm = data.get("view_mode", "cards")
            idx = self.cmb_view.findData(vm)
            if idx >= 0:
                self.cmb_view.blockSignals(True)
                self.cmb_view.setCurrentIndex(idx)
                self.cmb_view.blockSignals(False)
                self.current_view_mode = vm
        elif t == "feed":
            self.current_scope = "feed"
            self.current_folder_id = data["folder_id"]
            self.current_feed_id = data["feed_id"]

        self.hdr_title.setText(self.current_title)
        self._reload_articles()

    def _on_sidebar_context_menu(self, pos):
        item = self.tree.itemAt(pos)
        if not item:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole) or {}
        itype = data.get("type")

        if itype == "board":
            bid = data["board_id"]
            menu = QMenu(self)
            menu.addAction("New Board...").triggered.connect(self._new_board)
            if not data.get("is_system"):
                menu.addAction("Rename").triggered.connect(lambda: self._rename_board(bid, data["title"]))
                menu.addSeparator()
                menu.addAction("Delete Board").triggered.connect(lambda: self._delete_board(bid, data["title"]))
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return

        if itype == "folder":
            fid = data["folder_id"]
            fname = data["title"]
            is_fav = data.get("is_favorite", False)

            menu = QMenu(self)
            menu.addAction("Mark as Read").triggered.connect(lambda: self._mark_folder_read(fid))
            menu.addAction("Rename").triggered.connect(lambda: self._rename_folder(fid, fname))
            menu.addAction("Remove from Favorites" if is_fav else "Add to Favorites").triggered.connect(
                lambda: (self.db.set_folder_favorite(fid, not is_fav), self._reload_sidebar())
            )
            menu.addAction("Manage Feeds").triggered.connect(lambda: self._manage_folder_feeds(fid, fname))
            menu.addAction("Archive Folder").triggered.connect(
                lambda: (self.db.set_folder_archived(fid, True), self._reload_sidebar(), self._reload_articles())
            )

            sub_re = menu.addMenu("Reorder")
            sub_re.addAction("Move Up").triggered.connect(lambda: (self.db.reorder_folder(fid, "up"), self._reload_sidebar()))
            sub_re.addAction("Move Down").triggered.connect(lambda: (self.db.reorder_folder(fid, "down"), self._reload_sidebar()))
            sub_re.addAction("Move to Top").triggered.connect(lambda: (self.db.reorder_folder(fid, "top"), self._reload_sidebar()))
            sub_re.addAction("Move to Bottom").triggered.connect(lambda: (self.db.reorder_folder(fid, "bottom"), self._reload_sidebar()))
            sub_re.addSeparator()
            sub_re.addAction("Sort Sources in Folder A–Z").triggered.connect(
                lambda: (self.db.sort_feeds_alphabetically(fid), self._reload_sidebar())
            )
            sub_re.addAction("Sort All Folders A–Z").triggered.connect(
                lambda: (self.db.sort_folders_alphabetically(), self._reload_sidebar())
            )

            menu.addSeparator()
            menu.addAction("Delete").triggered.connect(lambda: self._delete_folder(fid, fname))
            menu.exec(self.tree.viewport().mapToGlobal(pos))

        elif itype == "feed":
            feed_id = data["feed_id"]
            folder_id = data["folder_id"]
            ftitle = data["title"]

            menu = QMenu(self)
            menu.addAction("Mark as Read").triggered.connect(lambda: self._mark_feed_read(feed_id))
            menu.addSeparator()
            menu.addAction("Move Up").triggered.connect(lambda: (self.db.reorder_feed(folder_id, feed_id, "up"), self._reload_sidebar()))
            menu.addAction("Move Down").triggered.connect(lambda: (self.db.reorder_feed(folder_id, feed_id, "down"), self._reload_sidebar()))
            menu.addAction("Sort Folder Sources A–Z").triggered.connect(lambda: (self.db.sort_feeds_alphabetically(folder_id), self._reload_sidebar()))
            menu.addSeparator()
            menu.addAction("Unsubscribe").triggered.connect(lambda: self._delete_feed(feed_id, ftitle))
            menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _mark_folder_read(self, fid: int):
        ids = self.db.mark_scope_read(scope="folder", folder_id=fid)
        if ids:
            self.undo_stack.append(ids)
        self._reload_sidebar()
        self._reload_articles()

    def _mark_feed_read(self, feed_id: int):
        ids = self.db.mark_scope_read(scope="feed", feed_id=feed_id)
        if ids:
            self.undo_stack.append(ids)
        self._reload_sidebar()
        self._reload_articles()

    def _rename_folder(self, fid: int, old_name: str):
        new_name, ok = QInputDialog.getText(self, "Rename Folder", "New folder name:", text=old_name)
        if ok and new_name.strip():
            self.db.rename_folder(fid, new_name.strip())
            self._reload_sidebar()

    def _manage_folder_feeds(self, fid: int, fname: str):
        dlg = ManageFeedsDialog(self.db, fid, fname, self)
        dlg.exec()
        self._reload_sidebar()
        self._reload_articles()

    def _delete_folder(self, fid: int, fname: str):
        ans = QMessageBox.question(self, APP_NAME, f"Delete folder '{fname}' and all its feeds?")
        if ans == QMessageBox.StandardButton.Yes:
            self.db.delete_folder(fid)
            self._reload_sidebar()
            self._reload_articles()

    def _delete_feed(self, feed_id: int, ftitle: str):
        ans = QMessageBox.question(self, APP_NAME, f"Unsubscribe from '{ftitle}'?")
        if ans == QMessageBox.StandardButton.Yes:
            self.db.delete_feed(feed_id)
            self._reload_sidebar()
            self._reload_articles()

    # --- Articles ---
    def _clear_feed_layout(self):
        self.card_widgets.clear()
        while self.feed_layout.count():
            child = self.feed_layout.takeAt(0)
            if child.widget():
                child.widget().deleteLater()
            elif child.layout():
                self._clear_sublayout(child.layout())

    def _clear_sublayout(self, lay):
        while lay.count():
            c = lay.takeAt(0)
            if c.widget():
                c.widget().deleteLater()

    def _reload_articles(self, keep_limit: bool = False):
        self._clear_feed_layout()
        self._cur_card = -1
        search = self.search_box.text().strip()
        key = (self.current_scope, self.current_folder_id, self.current_feed_id,
               self.current_board_id, self.unread_only, search)
        if key != self._view_key and not keep_limit:
            self._view_limit = self._page_size  # new view: start again at one page
        self._view_key = key
        if self.current_scope == "board" and self.current_board_id is not None:
            self._show_board(search)
            return
        hide_shorts = bool(self.db.get_setting("hide_youtube_shorts", True))
        articles = self.db.get_articles(
            scope=self.current_scope,
            folder_id=self.current_folder_id,
            feed_id=self.current_feed_id,
            unread_only=self.unread_only,
            hide_shorts=hide_shorts,
            search_query=search,
            limit=self._view_limit,
        )
        has_more = len(articles) >= self._view_limit
        filters = self.db.get_mute_filters(enabled_only=True)
        articles = apply_mute_filters(articles, filters)

        if self.db.get_setting("dedup_enabled", True):
            thresh = float(self.db.get_setting("dedup_threshold", 0.72))
            articles = deduplicate_articles(articles, threshold=thresh)

        if not articles and not has_more:
            ret_days = int(self.db.get_setting("retention_days", 15))
            empty = AllDoneWidget(retention_days=ret_days)
            empty.view_all_clicked.connect(self._show_all_articles)
            self.feed_layout.addWidget(empty, 1)
            return

        queued_urls = self.db.get_queued_urls()

        if self.current_view_mode == "cards":
            grid_w = QWidget()
            grid = QGridLayout(grid_w)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(14)
            cols = max(1, (self.scroll.viewport().width() - 20) // 320)
            for idx, art in enumerate(articles):
                card = self._make_card(art, "cards", art.get("url", "") in queued_urls)
                grid.addWidget(card, idx // cols, idx % cols, Qt.AlignmentFlag.AlignTop)
            self.feed_layout.addWidget(grid_w)
        else:
            for art in articles:
                card = self._make_card(art, self.current_view_mode, art.get("url", "") in queued_urls)
                self.feed_layout.addWidget(card)

        end_w = EndOfFeedWidget(len(articles), has_more=has_more)
        end_w.mark_all_clicked.connect(self._mark_all_current_read)
        end_w.load_more_clicked.connect(self._load_more)
        self.feed_layout.addWidget(end_w)
        self.feed_layout.addStretch(1)
        if not keep_limit:
            self.scroll.verticalScrollBar().setValue(0)

    def _show_board(self, search: str):
        """Read Later or a board: saved copies, newest first. No read state, no clean-up."""
        items = self.db.get_board_items(self.current_board_id, search)
        if not items:
            lbl = QLabel("Nothing saved here yet.\nRight-click an article › Read Later or Save to Board, or press S.")
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet("color: #9A9A9A; font-size: 14px; padding: 60px;")
            self.feed_layout.addWidget(lbl)
            self.feed_layout.addStretch(1)
            return
        arts = []
        for it in items:
            art = dict(it)
            art["id"] = -it["id"]          # never matches a feed article: read marks change nothing
            art["board_item"] = True
            art["board_id"] = self.current_board_id
            art["is_read"] = 0
            arts.append(art)
        queued_urls = self.db.get_queued_urls()
        if self.current_view_mode == "cards":
            grid_w = QWidget()
            grid = QGridLayout(grid_w)
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setSpacing(14)
            cols = max(1, (self.scroll.viewport().width() - 20) // 320)
            for idx, art in enumerate(arts):
                card = self._make_card(art, "cards", art.get("url", "") in queued_urls)
                grid.addWidget(card, idx // cols, idx % cols, Qt.AlignmentFlag.AlignTop)
            self.feed_layout.addWidget(grid_w)
        else:
            for art in arts:
                self.feed_layout.addWidget(self._make_card(art, self.current_view_mode, art.get("url", "") in queued_urls))
        self.feed_layout.addStretch(1)
        self.scroll.verticalScrollBar().setValue(0)

    # --- Read Later, boards, Obsidian (0.4) ---
    def _card_menu(self, menu: QMenu, art: Dict[str, Any]):
        url = art.get("url", "")
        saved = url in self._saved_urls
        menu.addAction("Remove from Read Later" if saved else "Read Later (S)").triggered.connect(
            lambda: self._toggle_read_later(art))
        sub = menu.addMenu("Save to Board")
        for b in self.db.get_boards():
            if b["is_system"]:
                continue
            act = sub.addAction(b["name"])
            act.triggered.connect(lambda _c=False, bid=b["id"], name=b["name"]: self._add_to_board(bid, name, art))
        if any(not b["is_system"] for b in self.db.get_boards()):
            sub.addSeparator()
        sub.addAction("New Board...").triggered.connect(lambda: self._new_board(art))
        if art.get("board_item") and art.get("board_id") is not None:
            menu.addAction("Remove from this Board").triggered.connect(
                lambda: self._remove_from_board(art["board_id"], url))
        menu.addSeparator()
        menu.addAction("Save to Obsidian").triggered.connect(lambda: self._save_to_obsidian(art))

    def _toggle_current_read_later(self):
        card = self._current_card()
        if card is not None:
            self._toggle_read_later(card.article)

    def _toggle_read_later(self, art: Dict[str, Any]):
        url = art.get("url", "")
        if not url:
            return
        rl = self.db.read_later_board_id()
        if url in self._saved_urls:
            self.db.remove_from_board(rl, url)
            self._saved_urls.discard(url)
            self._flash("Removed from Read Later")
        else:
            self.db.add_to_board(rl, art)
            self._saved_urls.add(url)
            self._flash("Saved to Read Later")
        saved = url in self._saved_urls
        for c in self.card_widgets:
            if c.article.get("url") == url:
                c.set_saved_state(saved)
        if self.reader.isVisible() and self.reader.article and self.reader.article.get("url") == url:
            self.reader.set_saved(saved)
        self._reload_sidebar()
        if self.current_scope == "board" and self.current_board_id == rl and not saved:
            self._reload_articles(keep_limit=True)

    def _add_to_board(self, board_id: int, name: str, art: Dict[str, Any]):
        added = self.db.add_to_board(board_id, art)
        self._flash(f"Saved to {name}" if added else f"Already on {name}")
        self._reload_sidebar()

    def _remove_from_board(self, board_id: int, url: str):
        self.db.remove_from_board(board_id, url)
        if board_id == self.db.read_later_board_id():
            self._saved_urls.discard(url)
        self._reload_sidebar()
        self._reload_articles(keep_limit=True)

    def _new_board(self, art: Optional[Dict[str, Any]] = None):
        name, ok = QInputDialog.getText(self, "New Board", "Board name:")
        name = (name or "").strip()
        if not ok or not name:
            return
        bid = self.db.add_board(name)
        if art:
            self._add_to_board(bid, name, art)
        else:
            self._reload_sidebar()

    def _rename_board(self, board_id: int, old_name: str):
        name, ok = QInputDialog.getText(self, "Rename Board", "New board name:", text=old_name)
        if ok and name.strip():
            self.db.rename_board(board_id, name.strip())
            if self.current_board_id == board_id:
                self.current_title = name.strip()
                self.hdr_title.setText(self.current_title)
            self._reload_sidebar()

    def _delete_board(self, board_id: int, name: str):
        ans = QMessageBox.question(self, APP_NAME, f"Delete board '{name}' and the articles saved on it?")
        if ans == QMessageBox.StandardButton.Yes:
            self.db.delete_board(board_id)
            if self.current_board_id == board_id:
                self.current_scope, self.current_board_id, self.current_title = "all", None, "All"
                self.hdr_title.setText("All")
            self._reload_sidebar()
            self._reload_articles()

    def _save_to_obsidian(self, art: Dict[str, Any]):
        folder = str(self.db.get_setting("obsidian_folder", "")).strip()
        try:
            path = save_article(art, folder)
        except Exception as e:
            errlog.log("ui/main_window.py:_save_to_obsidian", e)
            QMessageBox.warning(self, APP_NAME, f"Could not save the note:\n{e}")
            return
        self._flash(f"Saved to Obsidian: {os.path.basename(path)}")

    def _open_briefing(self):
        from Feed2VR.ui.briefing import BriefingWindow
        if self.briefing_win is None:
            self.briefing_win = BriefingWindow(self.db, self)
        self.briefing_win.reload(); self.briefing_win.show(); self.briefing_win.raise_(); self.briefing_win.activateWindow()

    def _update_briefing_btn(self):
        try:
            from Feed2VR.ui.briefing import count_new
            n = count_new()
            self.btn_briefing.setText(f"Briefing ({n})" if n else "Briefing")
        except Exception as e:
            errlog.log("ui/main_window.py:_update_briefing_btn", e)

    def _flash(self, text: str):
        self.flash_lbl.setText(text)
        self.flash_lbl.setToolTip(text)
        QTimer.singleShot(3500, lambda: self.flash_lbl.text() == text and self.flash_lbl.setText(""))

    def _make_card(self, art: Dict[str, Any], mode: str, is_queued: bool) -> ArticleCardWidget:
        card = ArticleCardWidget(art, view_mode=mode, thumb_pool=self.thumb_pool, is_queued=is_queued,
                                 is_saved=art.get("url", "") in self._saved_urls)
        card.extra_menu = self._card_menu
        card.clicked.connect(self._on_article_clicked)
        card.middle_clicked.connect(self._on_article_middle_clicked)
        card.open_now_requested.connect(self._on_article_open_now)
        card.queue_tab_requested.connect(self._queue_article_tab)
        card.toggle_read_requested.connect(self._on_toggle_article_read)
        card.mark_above_requested.connect(self._mark_above_read)
        card.mark_below_requested.connect(self._mark_below_read)
        self.card_widgets.append(card)
        return card

    def _on_article_clicked(self, art: Dict[str, Any]):
        if not art.get("is_read") and not art.get("board_item"):
            self.db.mark_articles_read([art["id"]], True)
            self._set_card_read_ui(art["id"], True)
            self._reload_sidebar()
        font_sz = int(self.db.get_setting("reader_font_size", 15))
        self._position_reader()
        self.reader.show_article(art, font_size=font_sz)
        self.reader.set_saved(art.get("url", "") in self._saved_urls)

    def _on_article_middle_clicked(self, art: Dict[str, Any]):
        if self.db.get_setting("middle_click_tab_queue", True):
            self._queue_article_tab(art)
        else:
            self._on_article_open_now(art)

    def _on_article_open_now(self, art: Dict[str, Any]):
        self._open_url_in_chrome(art.get("url", ""))
        if not art.get("is_read"):
            self.db.mark_articles_read([art["id"]], True)
            self._set_card_read_ui(art["id"], True)
            self._reload_sidebar()

    def _open_url_in_chrome(self, url: str):
        chrome_path = str(self.db.get_setting("chrome_path", ""))
        open_in_chrome(url, chrome_path)

    def _set_card_read_ui(self, article_id: int, is_read: bool):
        for c in self.card_widgets:
            if c.article["id"] == article_id:
                c.set_read_state(is_read)
                break

    def _on_toggle_article_read(self, article_id: int, is_read: bool):
        self.db.mark_articles_read([article_id], is_read)
        self._set_card_read_ui(article_id, is_read)
        self._reload_sidebar()

    def _mark_above_read(self, article_id: int):
        ids = []
        for c in self.card_widgets:
            ids.append(c.article["id"])
            c.set_read_state(True)
            if c.article["id"] == article_id:
                break
        if ids:
            self.db.mark_articles_read(ids, True)
            self.undo_stack.append(ids)
            self._reload_sidebar()

    def _mark_below_read(self, article_id: int):
        ids = []
        found = False
        for c in self.card_widgets:
            if c.article["id"] == article_id:
                found = True
            if found:
                ids.append(c.article["id"])
                c.set_read_state(True)
        if ids:
            self.db.mark_articles_read(ids, True)
            self.undo_stack.append(ids)
            self._reload_sidebar()

    def _on_feed_scrolled(self, val: int):
        if not self.db.get_setting("scroll_mark_read", True):
            return
        if self.current_scope in ("recently_read", "board"):
            return
        newly_read = []
        vp = self.scroll.viewport()
        for card in self.card_widgets:
            if card.is_read:
                continue
            bottom_in_vp = card.mapTo(vp, card.rect().bottomLeft()).y()
            if bottom_in_vp < 0:
                card.set_read_state(True)
                newly_read.append(card.article["id"])
        if newly_read:
            self.db.mark_articles_read(newly_read, True)
            self.undo_stack.append(newly_read)

    def _mark_all_current_read(self):
        if self.current_scope == "board":
            return  # saved copies have no read state; never mark every article read
        ids = self.db.mark_scope_read(
            scope=self.current_scope,
            folder_id=self.current_folder_id,
            feed_id=self.current_feed_id,
        )
        if ids:
            self.undo_stack.append(ids)
        self._reload_sidebar()
        self._reload_articles()

    def _undo_mark_read(self):
        if not self.undo_stack:
            return
        ids = self.undo_stack.pop()
        self.db.mark_articles_read(ids, False)
        self._reload_sidebar()
        self._reload_articles()

    def _show_all_articles(self):
        self.unread_only = False
        self.btn_unread_toggle.setChecked(False)
        self.btn_unread_toggle.setText("Showing All")
        self._reload_articles()

    def _toggle_unread_only(self, checked: bool):
        self.unread_only = checked
        self.btn_unread_toggle.setText("Unread Only" if checked else "Showing All")
        self._reload_articles()

    def _on_view_mode_changed(self, idx: int):
        mode = self.cmb_view.currentData()
        self.current_view_mode = mode
        if self.current_folder_id is not None:
            self.db.set_folder_view_mode(self.current_folder_id, mode)
        else:
            self.db.set_setting("default_view_mode", mode)
        self._reload_articles()

    def _on_search_changed(self, text: str):
        if not text.strip():
            self._reload_articles()

    # --- Refresh ---
    def start_refresh(self):
        if self.refresh_worker and self.refresh_worker.isRunning():
            return
        feeds = self.db.get_feeds(include_archived=False)
        if not feeds:
            return
        og_fb = bool(self.db.get_setting("og_image_fallback", True))
        self.btn_refresh.setEnabled(False)
        self.setWindowTitle(f"{APP_NAME} - 0% Refreshing")
        self.refresh_worker = RefreshWorker(self.db, feeds, og_fb)
        self.refresh_worker.progress.connect(self._on_refresh_progress)
        self.refresh_worker.finished_scan.connect(self._on_refresh_done)
        self.refresh_worker.start()

    def _on_refresh_progress(self, done: int, total: int, name: str):
        pct = int((done / max(1, total)) * 100)
        self.setWindowTitle(f"{APP_NAME} - {pct}% Refreshing")

    def _on_refresh_done(self, added: int, errs: int):
        self.setWindowTitle(APP_NAME)
        self.btn_refresh.setEnabled(True)
        self._reload_sidebar()
        self._reload_articles()

    # --- Dialogs ---
    def _open_settings(self, initial_tab: int = 0):
        dlg = SettingsDialog(self.db, self, initial_tab=initial_tab)
        if dlg.exec():
            self._configure_timer()
            self._reload_sidebar()
            self._reload_articles()
        else:
            self._reload_sidebar()

    def _open_add_feed(self):
        dlg = AddFeedDialog(self.db, self)
        if dlg.exec():
            self._reload_sidebar()
            self.start_refresh()

    def _open_mute_filters(self):
        dlg = MuteFiltersDialog(self.db, self)
        dlg.exec()
        self._reload_articles()
