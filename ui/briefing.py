"""Briefing window: one list of stories (same news from several sources merged), best first.
Filled in the background by MyFactory (fetch, group, score, local-AI summary). Buttons: Read full, Sources,
Save to vault, Send to Claude, Mute topic, More like this, Follow source, Mark read."""
import os
import re
from datetime import datetime
from html import unescape

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

from Feed2VR.core import briefing as B
from Feed2VR.core import errlog
from Feed2VR.core.obsidian import html_to_markdown, safe_filename
from Feed2VR.core.paths import APP_DIR, DB_PATH
from Feed2VR.ui.styles import apply_dark_titlebar
from Feed2VR.ui.widgets import open_urls_in_chrome


def vault_dir(db):
    v = str(db.get_setting("vault_dir", "")).strip()
    if v and os.path.isdir(v):
        return v
    guess = os.path.join(os.path.dirname(os.path.dirname(APP_DIR)), "Ozymandias")
    if not os.path.isdir(guess):
        guess = os.path.join(os.path.dirname(APP_DIR), "Ozymandias")
    return guess if os.path.isdir(guess) else ""


def interests_path(db):
    v = vault_dir(db)
    return os.path.join(v, "Z. System", "Agents", "Shared", "Interests.md") if v else ""


def count_new():
    try:
        conn = B.connect(DB_PATH)
        n = conn.execute("SELECT COUNT(*) FROM briefing_story WHERE state='new'").fetchone()[0]
        conn.close()
        return n
    except Exception:
        return 0


class StoryRow(QWidget):
    def __init__(self, st, items):
        super().__init__()
        self.setStyleSheet("QLabel{background:transparent;}")
        lay = QVBoxLayout(self); lay.setContentsMargins(12, 10, 12, 10); lay.setSpacing(4)
        head = QHBoxLayout()
        badge = QLabel(f"{st['score']:.0f}")
        badge.setStyleSheet("background:#2A6F3B;color:#fff;border-radius:9px;padding:1px 8px;font-weight:700;")
        badge.setToolTip("Interest score")
        head.addWidget(badge)
        title = QLabel(st["title"]); title.setWordWrap(True)
        title.setStyleSheet("font-size:15px;font-weight:700;color:#FFFFFF;")
        head.addWidget(title, 1)
        lay.addLayout(head)
        sources = []
        for i in items:
            if i["source"] not in sources:
                sources.append(i["source"])
        when = (st["updated_at"] or "")[:16]
        meta = QLabel(f"{len(sources)} source{'s' if len(sources) != 1 else ''}: {', '.join(sources[:4])}{'…' if len(sources) > 4 else ''}"
                      f"{'  ·  newsletter' if st['kind'] == 'newsletter' else ''}{'  ·  saved' if st['state'] == 'saved' else ''}"
                      f"{'  ·  sent to Claude' if st['state'] == 'sent' else ''}  ·  {when}")
        meta.setStyleSheet("color:#8A8F98;font-size:11px;")
        lay.addWidget(meta)
        text = st["summary"] or st["snippet"]
        if text:
            body = QLabel(text); body.setWordWrap(True)
            body.setStyleSheet("color:#D0D3D9;font-size:13px;" + ("" if st["summary"] else "font-style:italic;"))
            if not st["summary"]:
                body.setToolTip("RSS snippet. The local AI summary arrives when the PC is free.")
            lay.addWidget(body)


class BriefingWindow(QDialog):
    def __init__(self, db, parent=None):
        super().__init__(parent)
        self.db = db
        self.setWindowTitle("Feed2VR - Briefing")
        self.resize(980, 760)
        self.setModal(False)
        apply_dark_titlebar(self)
        self.conn = B.connect(DB_PATH)
        self.stories = {}
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        self.hdr = QLabel("Briefing"); self.hdr.setStyleSheet("font-size:22px;font-weight:700;color:#fff;")
        top.addWidget(self.hdr); top.addStretch(1)
        self.chk_read = QCheckBox("Show read and handled"); self.chk_read.toggled.connect(self.reload)
        top.addWidget(self.chk_read)
        b = QPushButton("↻"); b.setFixedWidth(36); b.setToolTip("Reload the list"); b.clicked.connect(self.reload); top.addWidget(b)
        lay.addLayout(top)
        self.flash = QLabel(""); self.flash.setStyleSheet("color:#36C759;font-size:12px;"); lay.addWidget(self.flash)
        self.list = QListWidget(); self.list.setSpacing(4); self.list.setUniformItemSizes(False)
        self.list.setStyleSheet("QListWidget::item{background:transparent;} QListWidget::item:selected{background:#1F3A2A;border:1px solid #2A6F3B;border-radius:6px;} QListWidget::item:hover{background:#1A1A1A;}")
        self.list.currentItemChanged.connect(self._select)
        lay.addWidget(self.list, 1)
        bar = QHBoxLayout()
        self.buttons = []
        for text, tip, fn in [
            ("Read full", "Open the text of the story here", self.act_read),
            ("Sources", "Open every source of this story in Chrome", self.act_sources),
            ("Save to vault", "Save a note to 00 Inbox\\Briefing", self.act_save),
            ("To Claude", "Save a note with your question for Claude to 00 Inbox\\Briefing", self.act_claude),
            ("Mute topic", "Hide stories with a word from this one, now and later", self.act_mute),
            ("More like this", "Raise this topic in Interests", self.act_more),
            ("Follow source", "Prefer a source of this story in Interests", self.act_follow),
            ("✓ Read", "Mark the story and its articles as read", self.act_read_mark),
        ]:
            btn = QPushButton(text); btn.setToolTip(tip); btn.clicked.connect(fn); btn.setEnabled(False)
            bar.addWidget(btn); self.buttons.append(btn)
        lay.addLayout(bar)
        self.timer = QTimer(self); self.timer.timeout.connect(self._auto_reload); self.timer.start(90_000)
        self.reload()

    # --- data ---
    def reload(self):
        cur = self._current_id()
        self.list.clear(); self.stories = {}
        rows = B.list_stories(self.conn, include_read=self.chk_read.isChecked(), limit=120)
        for st in rows:
            items = B.story_items(self.conn, st["id"])
            self.stories[st["id"]] = (st, items)
            it = QListWidgetItem(); it.setData(Qt.ItemDataRole.UserRole, st["id"])
            w = StoryRow(st, items)
            it.setSizeHint(w.sizeHint().expandedTo(w.minimumSizeHint()))
            self.list.addItem(it); self.list.setItemWidget(it, w)
            if st["id"] == cur:
                self.list.setCurrentItem(it)
        new = sum(1 for s, _ in self.stories.values() if s["state"] == "new")
        self.hdr.setText(f"Briefing  ·  {new} to read")
        self._select()

    def _auto_reload(self):
        if self.isVisible() and not self.list.hasFocus():
            self.reload()

    def _current_id(self):
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else None

    def _current(self):
        sid = self._current_id()
        return self.stories.get(sid) if sid is not None else None

    def _select(self, *_):
        for b in self.buttons:
            b.setEnabled(self._current() is not None)

    def _flash(self, text):
        self.flash.setText(text); QTimer.singleShot(4000, lambda: self.flash.text() == text and self.flash.setText(""))

    def _article(self, item_row):
        r = self.db._execute_retry(lambda c: c.execute("SELECT * FROM articles WHERE id=?", (item_row["article_id"],)).fetchone())
        return dict(r) if r else {}

    # --- actions ---
    def act_read(self):
        cur = self._current()
        if not cur: return
        st, items = cur
        dlg = QDialog(self); dlg.setWindowTitle(st["title"]); dlg.resize(820, 700); apply_dark_titlebar(dlg)
        v = QVBoxLayout(dlg); tb = QTextBrowser(); tb.setOpenExternalLinks(True)
        html = f"<h2>{st['title']}</h2>"
        if st["summary"]: html += f"<p><i>{st['summary']}</i></p>"
        for it in items:
            a = self._article(it)
            html += f"<hr><h3>{it['source']}</h3><p><a href='{it['url']}'>{it['title']}</a></p>" + (a.get("content") or a.get("summary") or "")
        tb.setHtml(html); v.addWidget(tb)
        dlg.exec()
        self._mark(st, "read", articles=False)

    def act_sources(self):
        cur = self._current()
        if not cur: return
        open_urls_in_chrome([i["url"] for i in cur[1]], str(self.db.get_setting("chrome_path", "")))

    def _note(self, st, items, tag, extra=""):
        v = vault_dir(self.db)
        if not v:
            QMessageBox.warning(self, "Feed2VR", "Vault folder not found. Set 'vault_dir' in Feed2VR settings."); return ""
        folder = os.path.join(v, "00 Inbox", "Briefing"); os.makedirs(folder, exist_ok=True)
        lines = ["---", f"title: \"{st['title'].replace(chr(34), chr(39))}\"", "source: feed2vr-briefing", f"saved: {datetime.now():%Y-%m-%d}",
                 f"tags: [briefing, {tag}]", "---", "", f"# {st['title']}", ""]
        if extra: lines += [f"> [!question] For Claude\n> {extra}", ""]
        if st["summary"]: lines += [st["summary"], ""]
        lines += ["## Sources"] + [f"- [{i['source']}: {i['title']}]({i['url']})" for i in items] + [""]
        a = self._article(items[0]) if items else {}
        body = html_to_markdown(a.get("content") or "") or html_to_markdown(a.get("summary") or "")
        if body: lines += ["## Text (first source)", body, ""]
        path = os.path.join(folder, safe_filename(st["title"]) + ".md"); n = 2
        while os.path.exists(path):
            path = os.path.join(folder, f"{safe_filename(st['title'])} ({n}).md"); n += 1
        open(path, "w", encoding="utf-8", newline="\n").write("\n".join(lines))
        return path

    def act_save(self):
        cur = self._current()
        if not cur: return
        try:
            p = self._note(*cur, "saved")
        except Exception as e:
            errlog.log("ui/briefing.py:act_save", e); QMessageBox.warning(self, "Feed2VR", str(e)); return
        if p: self._mark(cur[0], "saved", articles=False); self._flash(f"Saved: {os.path.basename(p)}")

    def act_claude(self):
        cur = self._current()
        if not cur: return
        q, ok = QInputDialog.getMultiLineText(self, "To Claude", "What should Claude do with this story?", "Summarise why it matters to me and file it.")
        if not ok: return
        try:
            p = self._note(*cur, "for-claude", extra=q.strip())
        except Exception as e:
            errlog.log("ui/briefing.py:act_claude", e); QMessageBox.warning(self, "Feed2VR", str(e)); return
        if p: self._mark(cur[0], "sent", articles=True); self._flash(f"In 00 Inbox\\Briefing: {os.path.basename(p)}")

    def act_mute(self):
        cur = self._current()
        if not cur: return
        terms = B.key_terms(cur[0]["title"], 4)
        term, ok = QInputDialog.getItem(self, "Mute topic", "Hide every story whose title has:", terms, 0, True)
        if not ok or not term.strip(): return
        self.db.add_mute_filter(term.strip(), "keyword", None)
        B.add_signal(self.conn, term, -3)
        self._mark(cur[0], "muted", articles=True); self._flash(f"Muted: {term}")

    def act_more(self):
        cur = self._current()
        if not cur: return
        terms = B.key_terms(cur[0]["title"], 4)
        term, ok = QInputDialog.getItem(self, "More like this", "Topic to follow:", terms, 0, True)
        if not ok or not term.strip(): return
        B.add_signal(self.conn, term, 1); self._flash(f"More of: {term} (scores update at the next refresh)")

    def act_follow(self):
        cur = self._current()
        if not cur: return
        srcs = list(dict.fromkeys(i["source"] for i in cur[1]))
        src, ok = QInputDialog.getItem(self, "Follow source", "Prefer stories from:", srcs, 0, False)
        if not ok: return
        B.add_signal(self.conn, src, 1, kind="source"); self._flash(f"Following: {src}")

    def act_read_mark(self):
        cur = self._current()
        if cur: self._mark(cur[0], "read", articles=True)

    def _mark(self, st, state, articles):
        B.set_state(self.conn, st["id"], state)
        if articles:
            ids = [i["article_id"] for i in self.stories[st["id"]][1]]
            try: self.db.mark_articles_read(ids, True)
            except Exception as e: errlog.log("ui/briefing.py:_mark", e)
        self.reload()
