import json
import os
import shutil
import threading
from typing import Any, Dict, List, Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMessageBox,
    QPushButton, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from Feed2VR.core import APP_NAME, VERSION
from Feed2VR.core.db import AppDatabase
from Feed2VR.core.fetcher import refresh_feeds_batch
from Feed2VR.core import gnews
from Feed2VR.core.opml_io import export_opml, import_opml, normalize_feed_url
from Feed2VR.core.paths import THUMBS_DIR
from Feed2VR.core.rss_builder import scrape_css_feed
from Feed2VR.ui.styles import apply_dark_titlebar
from Feed2VR.ui.widgets import format_full_time, open_urls_in_chrome


class AuditScanWorker(QThread):
    progress = Signal(int, int, str)
    done = Signal(int, int)

    def __init__(self, db: AppDatabase, feeds: List[Dict[str, Any]]):
        super().__init__()
        self.db = db
        self.feeds = feeds
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        added, errs = refresh_feeds_batch(
            self.db,
            self.feeds,
            og_fallback=False,
            ignore_cache_headers=True,
            progress_cb=lambda d, t, n: self.progress.emit(d, t, n),
            cancel_check=self._cancel.is_set,
        )
        self.done.emit(added, errs)


class SettingsDialog(QDialog):
    def __init__(self, db: AppDatabase, parent=None, initial_tab: int = 0):
        super().__init__(parent)
        self.db = db
        self.audit_worker: Optional[AuditScanWorker] = None
        self.setWindowTitle("Settings")
        self.resize(760, 580)
        apply_dark_titlebar(self)
        self._build_ui(initial_tab)

    def closeEvent(self, event):
        if self.audit_worker and self.audit_worker.isRunning():
            self.audit_worker.cancel()
            self.audit_worker.wait(1500)
        super().closeEvent(event)

    def _build_ui(self, initial_tab: int):
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()

        # --- Tab 1: General & Refresh ---
        t_gen = QWidget()
        g_lay = QVBoxLayout(t_gen)

        ver_lbl = QLabel(f"App Version: v{VERSION} (Portable)")
        ver_lbl.setStyleSheet("color: #2BB24C; font-weight: 600; font-size: 13px;")
        g_lay.addWidget(ver_lbl)

        gb_ref = QGroupBox("Refresh && Polling")
        f_ref = QFormLayout(gb_ref)
        self.chk_startup = QCheckBox("Refresh feeds automatically on startup")
        self.chk_startup.setChecked(bool(self.db.get_setting("refresh_on_startup", True)))
        f_ref.addRow(self.chk_startup)

        self.chk_timer = QCheckBox("Refresh automatically on a timer")
        self.chk_timer.setChecked(bool(self.db.get_setting("refresh_timer_enabled", True)))
        f_ref.addRow(self.chk_timer)

        self.spn_interval = QSpinBox()
        self.spn_interval.setRange(5, 720)
        self.spn_interval.setSuffix(" min")
        self.spn_interval.setValue(int(self.db.get_setting("refresh_interval_min", 30)))
        f_ref.addRow("Timer interval:", self.spn_interval)

        self.spn_retention = QSpinBox()
        self.spn_retention.setRange(1, 3650)
        self.spn_retention.setSuffix(" days")
        self.spn_retention.setValue(int(self.db.get_setting("retention_days", 15)))
        f_ref.addRow("Keep read articles for:", self.spn_retention)
        g_lay.addWidget(gb_ref)

        gb_read = QGroupBox("Reading, Tabs && Feed Behavior")
        f_read = QFormLayout(gb_read)
        self.chk_tab_queue = QCheckBox("Middle-click adds to Background Tab Queue (open all in Chrome at the end)")
        self.chk_tab_queue.setChecked(bool(self.db.get_setting("middle_click_tab_queue", True)))
        f_read.addRow(self.chk_tab_queue)

        self.chk_scroll = QCheckBox("Mark articles as read when scrolling past them")
        self.chk_scroll.setChecked(bool(self.db.get_setting("scroll_mark_read", True)))
        f_read.addRow(self.chk_scroll)

        self.chk_shorts = QCheckBox("Hide YouTube Shorts from feed lists")
        self.chk_shorts.setChecked(bool(self.db.get_setting("hide_youtube_shorts", True)))
        f_read.addRow(self.chk_shorts)

        self.chk_dedup = QCheckBox("Collapse duplicate stories across feeds")
        self.chk_dedup.setChecked(bool(self.db.get_setting("dedup_enabled", True)))
        f_read.addRow(self.chk_dedup)

        self.chk_og = QCheckBox("Fetch missing article thumbnails via og:image fallback")
        self.chk_og.setChecked(bool(self.db.get_setting("og_image_fallback", True)))
        f_read.addRow(self.chk_og)

        self.spn_font = QSpinBox()
        self.spn_font.setRange(11, 24)
        self.spn_font.setSuffix(" px")
        self.spn_font.setValue(int(self.db.get_setting("reader_font_size", 15)))
        f_read.addRow("Reader font size:", self.spn_font)

        self.edt_chrome = QLineEdit(str(self.db.get_setting("chrome_path", "")))
        self.edt_chrome.setPlaceholderText("Auto-detect Google Chrome")
        f_read.addRow("Chrome executable:", self.edt_chrome)
        g_lay.addWidget(gb_read)

        gb_obs = QGroupBox("Save to Obsidian")
        f_obs = QFormLayout(gb_obs)
        obs_row = QHBoxLayout()
        self.edt_obsidian = QLineEdit(str(self.db.get_setting("obsidian_folder", "")))
        self.edt_obsidian.setToolTip(self.edt_obsidian.text())
        btn_obs = QPushButton("Browse")
        btn_obs.clicked.connect(self._pick_obsidian_folder)
        obs_row.addWidget(self.edt_obsidian, 1)
        obs_row.addWidget(btn_obs)
        f_obs.addRow("Notes folder:", obs_row)
        g_lay.addWidget(gb_obs)
        g_lay.addStretch(1)
        self.tabs.addTab(t_gen, "General")

        # --- Tab 2: Source Audit (Errors & Dead/Inactive Sources) ---
        t_audit = QWidget()
        au_lay = QVBoxLayout(t_audit)

        top_au = QHBoxLayout()
        top_au.addWidget(QLabel("Show:"))
        self.cmb_audit_filter = QComboBox()
        self.cmb_audit_filter.addItem("All Issues (Errors + Inactive)", "issues")
        self.cmb_audit_filter.addItem("Errors Only", "errors")
        self.cmb_audit_filter.addItem("Inactive Only", "inactive")
        self.cmb_audit_filter.addItem("All Sources", "all")
        self.cmb_audit_filter.currentIndexChanged.connect(self._load_audit_table)
        top_au.addWidget(self.cmb_audit_filter)

        top_au.addWidget(QLabel("Inactive for past:"))
        self.spn_inactive_mo = QSpinBox()
        self.spn_inactive_mo.setRange(1, 60)
        self.spn_inactive_mo.setSuffix(" months")
        self.spn_inactive_mo.setValue(int(self.db.get_setting("audit_inactive_months", 6)))
        self.spn_inactive_mo.valueChanged.connect(self._load_audit_table)
        top_au.addWidget(self.spn_inactive_mo)

        self.chk_audit_arch = QCheckBox("Include archived")
        self.chk_audit_arch.toggled.connect(self._load_audit_table)
        top_au.addWidget(self.chk_audit_arch)
        top_au.addStretch(1)

        self.btn_scan_audit = QPushButton("Audit All Sources Now")
        self.btn_scan_audit.setObjectName("GreenBtn")
        self.btn_scan_audit.clicked.connect(self._start_audit_scan)
        top_au.addWidget(self.btn_scan_audit)
        au_lay.addLayout(top_au)

        self.lbl_audit_summary = QLabel("")
        self.lbl_audit_summary.setStyleSheet("color: #AAAAAA; font-size: 12px;")
        au_lay.addWidget(self.lbl_audit_summary)

        self.tbl_audit = QTableWidget(0, 6)
        self.tbl_audit.setHorizontalHeaderLabels(["Feed", "Folder", "HTTP", "Last Post", "Last Fetch", "Issue / Status"])
        self.tbl_audit.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_audit.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.tbl_audit.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_audit.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl_audit.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        au_lay.addWidget(self.tbl_audit)

        bot_au = QHBoxLayout()
        btn_del_audit = QPushButton("Remove Selected Source(s)")
        btn_del_audit.clicked.connect(self._delete_audit_selected)
        bot_au.addWidget(btn_del_audit)
        bot_au.addStretch(1)
        au_lay.addLayout(bot_au)
        self._load_audit_table()
        self.tabs.addTab(t_audit, "Source Audit")

        # --- Tab 3: Folders & Archive ---
        t_arch = QWidget()
        a_lay = QVBoxLayout(t_arch)
        a_info = QLabel("Archive folders to hide them from the sidebar and pause refreshing without losing their feeds.")
        a_info.setWordWrap(True)
        a_info.setStyleSheet("color: #AAAAAA;")
        a_lay.addWidget(a_info)

        self.tbl_folders = QTableWidget(0, 3)
        self.tbl_folders.setHorizontalHeaderLabels(["Folder", "Feeds", "Status"])
        self.tbl_folders.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl_folders.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl_folders.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        a_lay.addWidget(self.tbl_folders)

        row_arch = QHBoxLayout()
        btn_toggle_arch = QPushButton("Archive / Unarchive Selected")
        btn_toggle_arch.clicked.connect(self._toggle_folder_archive)
        btn_sort_az = QPushButton("Sort All Folders A–Z")
        btn_sort_az.clicked.connect(self._sort_folders_az)
        btn_sort_feeds_az = QPushButton("Sort All Sources A–Z")
        btn_sort_feeds_az.clicked.connect(self._sort_all_feeds_az)
        row_arch.addWidget(btn_toggle_arch)
        row_arch.addWidget(btn_sort_az)
        row_arch.addWidget(btn_sort_feeds_az)
        row_arch.addStretch(1)
        a_lay.addLayout(row_arch)
        self._load_folders_table()
        self.tabs.addTab(t_arch, "Folders && Archive")

        # --- Tab 4: Data & Backup ---
        t_data = QWidget()
        d_lay = QVBoxLayout(t_data)

        gb_opml = QGroupBox("OPML Subscriptions")
        h_opml = QHBoxLayout(gb_opml)
        b_imp = QPushButton("Import OPML...")
        b_imp.clicked.connect(self._import_opml)
        b_exp = QPushButton("Export OPML...")
        b_exp.clicked.connect(self._export_opml)
        h_opml.addWidget(b_imp)
        h_opml.addWidget(b_exp)
        d_lay.addWidget(gb_opml)

        gb_bak = QGroupBox("Backup && Cache")
        h_bak = QHBoxLayout(gb_bak)
        b_jexp = QPushButton("Backup JSON...")
        b_jexp.clicked.connect(self._backup_json)
        b_jimp = QPushButton("Restore JSON...")
        b_jimp.clicked.connect(self._restore_json)
        b_cache = QPushButton("Clear Thumbnail Cache")
        b_cache.clicked.connect(self._clear_cache)
        h_bak.addWidget(b_jexp)
        h_bak.addWidget(b_jimp)
        h_bak.addWidget(b_cache)
        d_lay.addWidget(gb_bak)
        d_lay.addStretch(1)
        self.tabs.addTab(t_data, "Data && Backup")

        if 0 <= initial_tab < self.tabs.count():
            self.tabs.setCurrentIndex(initial_tab)
        root.addWidget(self.tabs)

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_cancel.clicked.connect(self.reject)
        b_save = QPushButton("Save Settings")
        b_save.setObjectName("GreenBtn")
        b_save.clicked.connect(self._save)
        btns.addWidget(b_cancel)
        btns.addWidget(b_save)
        root.addLayout(btns)

    # --- Source Audit logic ---
    def _pick_obsidian_folder(self):
        start = self.edt_obsidian.text().strip()
        path = QFileDialog.getExistingDirectory(self, "Folder for Obsidian notes", start)
        if path:
            self.edt_obsidian.setText(os.path.normpath(path))
            self.edt_obsidian.setToolTip(self.edt_obsidian.text())

    def _load_audit_table(self):
        mo = self.spn_inactive_mo.value()
        inc_arch = self.chk_audit_arch.isChecked()
        all_rows = self.db.get_source_audit(inactive_months=mo, include_archived=inc_arch)
        err_cnt = sum(1 for r in all_rows if r["has_error"])
        inact_cnt = sum(1 for r in all_rows if r["is_inactive"])

        mode = self.cmb_audit_filter.currentData()
        if mode == "issues":
            rows = [r for r in all_rows if r["has_error"] or r["is_inactive"]]
        elif mode == "errors":
            rows = [r for r in all_rows if r["has_error"]]
        elif mode == "inactive":
            rows = [r for r in all_rows if r["is_inactive"]]
        else:
            rows = all_rows

        rows.sort(key=lambda r: (0 if r["has_error"] else (1 if r["is_inactive"] else 2), r["title"].lower()))
        self.lbl_audit_summary.setText(
            f"Total checked: {len(all_rows)}  |  Errors: {err_cnt}  |  Inactive (>{mo} mo): {inact_cnt}  |  Showing: {len(rows)}"
        )

        self.tbl_audit.setRowCount(len(rows))
        for i, r in enumerate(rows):
            it0 = QTableWidgetItem(r["title"])
            it0.setData(Qt.ItemDataRole.UserRole, r["id"])
            it0.setToolTip(r["xml_url"])
            self.tbl_audit.setItem(i, 0, it0)
            self.tbl_audit.setItem(i, 1, QTableWidgetItem(r["folder_name"]))
            self.tbl_audit.setItem(i, 2, QTableWidgetItem(str(r["last_status"] or "—")))
            lpub = format_full_time(r["effective_last_pub"]) if r["effective_last_pub"] else "Unknown"
            self.tbl_audit.setItem(i, 3, QTableWidgetItem(lpub))
            lfetch = format_full_time(r["last_fetch_at"]) if r["last_fetch_at"] else "Never"
            self.tbl_audit.setItem(i, 4, QTableWidgetItem(lfetch))
            it5 = QTableWidgetItem(r["issue_summary"])
            it5.setToolTip(r["issue_summary"])
            self.tbl_audit.setItem(i, 5, it5)

    def _start_audit_scan(self):
        if self.audit_worker and self.audit_worker.isRunning():
            return
        feeds = self.db.get_feeds(include_archived=self.chk_audit_arch.isChecked())
        if not feeds:
            return
        self.btn_scan_audit.setEnabled(False)
        self.btn_scan_audit.setText("Auditing 0%...")
        self.audit_worker = AuditScanWorker(self.db, feeds)
        self.audit_worker.progress.connect(self._on_audit_progress)
        self.audit_worker.done.connect(self._on_audit_done)
        self.audit_worker.start()

    def _on_audit_progress(self, done: int, total: int, name: str):
        pct = int((done / max(1, total)) * 100)
        self.btn_scan_audit.setText(f"Auditing {pct}%...")
        self.lbl_audit_summary.setText(f"Checking ({done}/{total}): {name}")

    def _on_audit_done(self, added: int, errs: int):
        self.btn_scan_audit.setEnabled(True)
        self.btn_scan_audit.setText("Audit All Sources Now")
        self._load_audit_table()

    def _delete_audit_selected(self):
        rows = sorted({idx.row() for idx in self.tbl_audit.selectedIndexes()})
        if not rows:
            return
        ans = QMessageBox.question(self, APP_NAME, f"Remove {len(rows)} selected source(s) permanently?")
        if ans != QMessageBox.StandardButton.Yes:
            return
        for r in rows:
            fid = self.tbl_audit.item(r, 0).data(Qt.ItemDataRole.UserRole)
            self.db.delete_feed(fid)
        self._load_audit_table()
        self._load_folders_table()

    # --- Folders & Archive ---
    def _load_folders_table(self):
        folders = self.db.get_folders(include_archived=True)
        self.tbl_folders.setRowCount(len(folders))
        for i, fl in enumerate(folders):
            it0 = QTableWidgetItem(fl["name"])
            it0.setData(Qt.ItemDataRole.UserRole, fl["id"])
            it1 = QTableWidgetItem(str(fl["feed_count"]))
            it2 = QTableWidgetItem("Archived" if fl["is_archived"] else "Active")
            it2.setData(Qt.ItemDataRole.UserRole, bool(fl["is_archived"]))
            self.tbl_folders.setItem(i, 0, it0)
            self.tbl_folders.setItem(i, 1, it1)
            self.tbl_folders.setItem(i, 2, it2)

    def _toggle_folder_archive(self):
        row = self.tbl_folders.currentRow()
        if row < 0:
            return
        fid = self.tbl_folders.item(row, 0).data(Qt.ItemDataRole.UserRole)
        is_arch = self.tbl_folders.item(row, 2).data(Qt.ItemDataRole.UserRole)
        self.db.set_folder_archived(fid, not is_arch)
        self._load_folders_table()

    def _sort_folders_az(self):
        self.db.sort_folders_alphabetically()
        self._load_folders_table()
        QMessageBox.information(self, APP_NAME, "Folders sorted alphabetically (A–Z).")

    def _sort_all_feeds_az(self):
        self.db.sort_feeds_alphabetically(None)
        QMessageBox.information(self, APP_NAME, "Sources inside all folders sorted alphabetically (A–Z).")

    # --- Data & Backup ---
    def _import_opml(self):
        path, _ = QFileDialog.getOpenFileName(self, "Import OPML", "", "OPML Files (*.opml *.xml);;All Files (*)")
        if not path:
            return
        try:
            fl_n, fd_n = import_opml(self.db, path)
            QMessageBox.information(self, APP_NAME, f"Imported {fd_n} feeds across {fl_n} folders.")
            self._load_folders_table()
            self._load_audit_table()
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Import failed: {e}")

    def _export_opml(self):
        path, _ = QFileDialog.getSaveFileName(self, "Export OPML", "feed2vr_subscriptions.opml", "OPML Files (*.opml)")
        if not path:
            return
        try:
            export_opml(self.db, path)
            QMessageBox.information(self, APP_NAME, "OPML exported successfully.")
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Export failed: {e}")

    def _backup_json(self):
        path, _ = QFileDialog.getSaveFileName(self, "Backup Settings & Feeds", "feed2vr_backup.json", "JSON Files (*.json)")
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.db.export_backup_json(), f, indent=2, ensure_ascii=False)
            QMessageBox.information(self, APP_NAME, "Backup saved.")
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Backup failed: {e}")

    def _restore_json(self):
        path, _ = QFileDialog.getOpenFileName(self, "Restore JSON Backup", "", "JSON Files (*.json)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                self.db.import_backup_json(json.load(f))
            QMessageBox.information(self, APP_NAME, "Backup restored.")
            self._load_folders_table()
            self._load_audit_table()
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Restore failed: {e}")

    def _clear_cache(self):
        try:
            shutil.rmtree(THUMBS_DIR, ignore_errors=True)
            os.makedirs(THUMBS_DIR, exist_ok=True)
            QMessageBox.information(self, APP_NAME, "Thumbnail cache cleared.")
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, str(e))

    def _save(self):
        self.db.set_setting("refresh_on_startup", self.chk_startup.isChecked())
        self.db.set_setting("refresh_timer_enabled", self.chk_timer.isChecked())
        self.db.set_setting("refresh_interval_min", self.spn_interval.value())
        self.db.set_setting("retention_days", self.spn_retention.value())
        self.db.set_setting("middle_click_tab_queue", self.chk_tab_queue.isChecked())
        self.db.set_setting("scroll_mark_read", self.chk_scroll.isChecked())
        self.db.set_setting("hide_youtube_shorts", self.chk_shorts.isChecked())
        self.db.set_setting("dedup_enabled", self.chk_dedup.isChecked())
        self.db.set_setting("og_image_fallback", self.chk_og.isChecked())
        self.db.set_setting("audit_inactive_months", self.spn_inactive_mo.value())
        self.db.set_setting("reader_font_size", self.spn_font.value())
        self.db.set_setting("chrome_path", self.edt_chrome.text().strip())
        self.db.set_setting("obsidian_folder", self.edt_obsidian.text().strip())
        self.accept()


class TabQueueDialog(QDialog):
    def __init__(self, db: AppDatabase, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Background Tab Queue")
        self.resize(700, 420)
        apply_dark_titlebar(self)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        info = QLabel("Articles queued across all folders. Click 'Open All in Chrome' when you're ready to read them.")
        info.setStyleSheet("color: #AAAAAA;")
        root.addWidget(info)

        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["Article Title", "Source", "Folder"])
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        root.addWidget(self.tbl)

        foot = QHBoxLayout()
        btn_rem = QPushButton("Remove Selected")
        btn_rem.clicked.connect(self._remove_selected)
        btn_clr = QPushButton("Clear All")
        btn_clr.clicked.connect(self._clear_all)
        foot.addWidget(btn_rem)
        foot.addWidget(btn_clr)
        foot.addStretch(1)
        btn_open = QPushButton("Open All in Chrome")
        btn_open.setObjectName("GreenBtn")
        btn_open.clicked.connect(self._open_all)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_open)
        foot.addWidget(btn_close)
        root.addLayout(foot)
        self._reload()

    def _reload(self):
        items = self.db.get_tab_queue()
        self.tbl.setRowCount(len(items))
        for i, it in enumerate(items):
            t0 = QTableWidgetItem(it["title"])
            t0.setData(Qt.ItemDataRole.UserRole, it["id"])
            t0.setToolTip(it["url"])
            self.tbl.setItem(i, 0, t0)
            self.tbl.setItem(i, 1, QTableWidgetItem(it["feed_title"]))
            self.tbl.setItem(i, 2, QTableWidgetItem(it["folder_name"]))

    def _remove_selected(self):
        rows = sorted({idx.row() for idx in self.tbl.selectedIndexes()})
        for r in rows:
            qid = self.tbl.item(r, 0).data(Qt.ItemDataRole.UserRole)
            self.db.remove_from_tab_queue(qid)
        self._reload()

    def _clear_all(self):
        self.db.clear_tab_queue()
        self._reload()

    def _open_all(self):
        items = self.db.get_tab_queue()
        if not items:
            return
        chrome_path = str(self.db.get_setting("chrome_path", ""))
        open_urls_in_chrome([it["url"] for it in items], chrome_path)
        self.db.clear_tab_queue()
        self.accept()


class AddFeedDialog(QDialog):
    def __init__(self, db: AppDatabase, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Follow Sources / RSS Builder / Google News")
        self.resize(600, 460)
        apply_dark_titlebar(self)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        self.tabs = QTabWidget()
        folders = self.db.get_folders(include_archived=True)

        t_rss = QWidget()
        f1 = QFormLayout(t_rss)
        self.edt_title = QLineEdit()
        self.edt_title.setPlaceholderText("e.g. Ars Technica")
        self.edt_url = QLineEdit()
        self.edt_url.setPlaceholderText("RSS/Atom URL or YouTube Playlist URL")
        self.cmb_folder1 = QComboBox()
        for fl in folders:
            self.cmb_folder1.addItem(fl["name"], fl["id"])
        f1.addRow("Feed Name:", self.edt_title)
        f1.addRow("Feed URL:", self.edt_url)
        f1.addRow("Folder:", self.cmb_folder1)
        self.tabs.addTab(t_rss, "RSS / YouTube Feed")

        t_css = QWidget()
        f2 = QFormLayout(t_css)
        self.css_title = QLineEdit()
        self.css_url = QLineEdit()
        self.css_url.setPlaceholderText("https://example.com/news")
        self.css_item = QLineEdit()
        self.css_item.setPlaceholderText("e.g. article.post")
        self.css_title_sel = QLineEdit()
        self.css_title_sel.setPlaceholderText("e.g. h2 a")
        self.css_link_sel = QLineEdit()
        self.css_link_sel.setPlaceholderText("Optional (defaults to title link)")
        self.css_img_sel = QLineEdit()
        self.css_img_sel.setPlaceholderText("Optional (e.g. img.thumb)")
        self.cmb_folder2 = QComboBox()
        for fl in folders:
            self.cmb_folder2.addItem(fl["name"], fl["id"])
        f2.addRow("Feed Name:", self.css_title)
        f2.addRow("Page URL:", self.css_url)
        f2.addRow("Item CSS Selector:", self.css_item)
        f2.addRow("Title Selector:", self.css_title_sel)
        f2.addRow("Link Selector:", self.css_link_sel)
        f2.addRow("Image Selector:", self.css_img_sel)
        f2.addRow("Folder:", self.cmb_folder2)

        btn_test = QPushButton("Test CSS Selectors")
        btn_test.clicked.connect(self._test_css)
        f2.addRow(btn_test)
        self.tabs.addTab(t_css, "RSS Builder (CSS Scraper)")

        # --- Google News (0.4) ---
        t_gn = QWidget()
        f3 = QFormLayout(t_gn)
        self.gn_edition = QComboBox()
        for ed in gnews.EDITIONS:
            self.gn_edition.addItem(ed[0], ed)
        self.gn_kind = QComboBox()
        self.gn_kind.addItem("Search", "search")
        self.gn_kind.addItem("Topic", "topic")
        self.gn_kind.addItem("Top stories", "top")
        self.gn_query = QLineEdit()
        self.gn_query.setPlaceholderText('e.g. "Porto Business School" or inteligência artificial')
        self.gn_period = QComboBox()
        for name, code in gnews.PERIODS:
            self.gn_period.addItem(name, code)
        self.gn_topic = QComboBox()
        for name, code in gnews.TOPICS:
            self.gn_topic.addItem(name, code)
        self.gn_title = QLineEdit()
        self.gn_title.setPlaceholderText("Filled in for you; change it if you like")
        self.cmb_folder3 = QComboBox()
        self.cmb_folder3.addItem("Google News (new folder)", None)
        for fl in folders:
            self.cmb_folder3.addItem(fl["name"], fl["id"])
        gn_idx = self.cmb_folder3.findText("Google News")
        if gn_idx > 0:
            self.cmb_folder3.removeItem(0)
            self.cmb_folder3.setCurrentIndex(gn_idx - 1)
        self.gn_url = QLabel()
        self.gn_url.setWordWrap(True)
        self.gn_url.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.gn_url.setStyleSheet("color: #9A9A9A; font-size: 11px;")
        f3.addRow("Edition:", self.gn_edition)
        f3.addRow("Type:", self.gn_kind)
        f3.addRow("Search for:", self.gn_query)
        f3.addRow("Period:", self.gn_period)
        f3.addRow("Topic:", self.gn_topic)
        f3.addRow("Feed Name:", self.gn_title)
        f3.addRow("Folder:", self.cmb_folder3)
        f3.addRow("Feed URL:", self.gn_url)
        self._gn_form = f3
        self._gn_auto_title = ""
        for w in (self.gn_edition, self.gn_kind, self.gn_period, self.gn_topic):
            w.currentIndexChanged.connect(self._gn_update)
        self.gn_query.textChanged.connect(self._gn_update)
        self.tabs.addTab(t_gn, "Google News")
        self._gn_update()

        root.addWidget(self.tabs)

        btns = QHBoxLayout()
        btns.addStretch(1)
        b_cancel = QPushButton("Cancel")
        b_cancel.clicked.connect(self.reject)
        b_add = QPushButton("Add Feed")
        b_add.setObjectName("GreenBtn")
        b_add.clicked.connect(self._add)
        btns.addWidget(b_cancel)
        btns.addWidget(b_add)
        root.addLayout(btns)

    def _gn_values(self):
        ed = self.gn_edition.currentData()
        kind = self.gn_kind.currentData()
        short = ed[1]
        if kind == "search":
            q = self.gn_query.text().strip()
            url = gnews.search_url(ed, q, self.gn_period.currentData()) if q else ""
            title = f"Google News: {q} ({short})" if q else ""
        elif kind == "topic":
            url = gnews.topic_url(ed, self.gn_topic.currentData())
            title = f"Google News: {self.gn_topic.currentText()} ({short})"
        else:
            url = gnews.top_stories_url(ed)
            title = f"Google News: Top stories ({short})"
        return url, title

    def _gn_update(self, *_args):
        kind = self.gn_kind.currentData()
        for w, show in ((self.gn_query, kind == "search"), (self.gn_period, kind == "search"),
                        (self.gn_topic, kind == "topic")):
            self._gn_form.setRowVisible(w, show)
        url, title = self._gn_values()
        self.gn_url.setText(url or "Type what to search for.")
        # Keep the name in step until the user types their own.
        if not self.gn_title.text().strip() or self.gn_title.text() == self._gn_auto_title:
            self.gn_title.setText(title)
        self._gn_auto_title = title

    def _test_css(self):
        url = self.css_url.text().strip()
        cfg = {
            "item_selector": self.css_item.text().strip(),
            "title_selector": self.css_title_sel.text().strip(),
            "link_selector": self.css_link_sel.text().strip(),
            "image_selector": self.css_img_sel.text().strip(),
        }
        try:
            items = scrape_css_feed(url, cfg)
            sample = "\n".join(f"- {it['title']}" for it in items[:5])
            QMessageBox.information(self, "CSS Preview", f"Found {len(items)} items:\n\n{sample or '(none)'}")
        except Exception as e:
            QMessageBox.warning(self, "CSS Preview Error", str(e))

    def _add(self):
        if self.tabs.currentIndex() == 2:
            url, auto = self._gn_values()
            if not url:
                QMessageBox.warning(self, APP_NAME, "Please type what to search for.")
                return
            fid = self.cmb_folder3.currentData()
            if fid is None:
                fid = self.db.add_folder("Google News")
            self.db.add_feed(fid, self.gn_title.text().strip() or auto, url, "https://news.google.com")
            self.accept()
            return
        if self.tabs.currentIndex() == 0:
            url = normalize_feed_url(self.edt_url.text().strip())
            title = self.edt_title.text().strip() or url
            fid = self.cmb_folder1.currentData()
            if not url or not fid:
                QMessageBox.warning(self, APP_NAME, "Please enter a feed URL and select a folder.")
                return
            self.db.add_feed(fid, title, url)
        else:
            url = self.css_url.text().strip()
            title = self.css_title.text().strip() or url
            fid = self.cmb_folder2.currentData()
            cfg = json.dumps({
                "item_selector": self.css_item.text().strip(),
                "title_selector": self.css_title_sel.text().strip(),
                "link_selector": self.css_link_sel.text().strip(),
                "image_selector": self.css_img_sel.text().strip(),
            })
            if not url or not self.css_item.text().strip() or not fid:
                QMessageBox.warning(self, APP_NAME, "Please provide Page URL, Item Selector, and Folder.")
                return
            self.db.add_feed(fid, title, url, url, feed_type="css", css_config=cfg)
        self.accept()


class MuteFiltersDialog(QDialog):
    def __init__(self, db: AppDatabase, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Mute Filters && Spoiler Shield")
        self.resize(620, 440)
        apply_dark_titlebar(self)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)

        row = QHBoxLayout()
        self.edt_pat = QLineEdit()
        self.edt_pat.setPlaceholderText("Keyword, regex, domain, or author...")
        self.cmb_type = QComboBox()
        self.cmb_type.addItems(["keyword", "regex", "domain", "author"])
        self.cmb_scope = QComboBox()
        self.cmb_scope.addItem("All Folders", None)
        for fl in self.db.get_folders(include_archived=True):
            self.cmb_scope.addItem(fl["name"], fl["id"])
        btn_add = QPushButton("Add Rule")
        btn_add.setObjectName("GreenBtn")
        btn_add.clicked.connect(self._add)
        row.addWidget(self.edt_pat, 1)
        row.addWidget(self.cmb_type)
        row.addWidget(self.cmb_scope)
        row.addWidget(btn_add)
        root.addLayout(row)

        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["Pattern", "Type", "Scope", "Status"])
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        root.addWidget(self.tbl)

        foot = QHBoxLayout()
        btn_del = QPushButton("Delete Selected")
        btn_del.clicked.connect(self._delete)
        foot.addWidget(btn_del)
        foot.addStretch(1)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)
        self._reload()

    def _reload(self):
        rules = self.db.get_mute_filters(enabled_only=False)
        self.tbl.setRowCount(len(rules))
        for i, r in enumerate(rules):
            it0 = QTableWidgetItem(r["pattern"])
            it0.setData(Qt.ItemDataRole.UserRole, r["id"])
            self.tbl.setItem(i, 0, it0)
            self.tbl.setItem(i, 1, QTableWidgetItem(r["match_type"]))
            self.tbl.setItem(i, 2, QTableWidgetItem(r["folder_name"] or "All Folders"))
            self.tbl.setItem(i, 3, QTableWidgetItem("Active" if r["enabled"] else "Paused"))

    def _add(self):
        pat = self.edt_pat.text().strip()
        if not pat:
            return
        self.db.add_mute_filter(pat, self.cmb_type.currentText(), self.cmb_scope.currentData())
        self.edt_pat.clear()
        self._reload()

    def _delete(self):
        row = self.tbl.currentRow()
        if row < 0:
            return
        rid = self.tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        self.db.delete_mute_filter(rid)
        self._reload()


class ManageFeedsDialog(QDialog):
    def __init__(self, db: AppDatabase, folder_id: int, folder_name: str, parent=None):
        super().__init__(parent)
        self.db = db
        self.folder_id = folder_id
        self.setWindowTitle(f"Manage Feeds — {folder_name}")
        self.resize(680, 420)
        apply_dark_titlebar(self)
        root = QVBoxLayout(self)

        self.tbl = QTableWidget(0, 2)
        self.tbl.setHorizontalHeaderLabels(["Feed Title", "URL"])
        self.tbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.tbl.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.tbl.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        root.addWidget(self.tbl)

        foot = QHBoxLayout()
        btn_sort = QPushButton("Sort Sources A–Z")
        btn_sort.clicked.connect(self._sort_az)
        btn_del = QPushButton("Unsubscribe Selected")
        btn_del.clicked.connect(self._delete)
        foot.addWidget(btn_sort)
        foot.addWidget(btn_del)
        foot.addStretch(1)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        foot.addWidget(btn_close)
        root.addLayout(foot)
        self._reload()

    def _reload(self):
        feeds = self.db.get_feeds(folder_id=self.folder_id, include_archived=True)
        self.tbl.setRowCount(len(feeds))
        for i, fd in enumerate(feeds):
            it0 = QTableWidgetItem(fd["title"])
            it0.setData(Qt.ItemDataRole.UserRole, fd["id"])
            self.tbl.setItem(i, 0, it0)
            self.tbl.setItem(i, 1, QTableWidgetItem(fd["xml_url"]))

    def _sort_az(self):
        self.db.sort_feeds_alphabetically(self.folder_id)
        self._reload()

    def _delete(self):
        row = self.tbl.currentRow()
        if row < 0:
            return
        fid = self.tbl.item(row, 0).data(Qt.ItemDataRole.UserRole)
        self.db.delete_feed(fid)
        self._reload()
