# Feed2VR

A fast, local RSS, Atom and YouTube feed reader for Windows. Your feeds, your database, no account.

![Feed2VR](docs/screenshot.png)

Sample data shown (fictional articles).

## Features
- Folders, cards, magazine and title-only views. Scrolling marks items as read.
- **Instant search** (SQLite FTS5), **deduplication** of the same story, and **mute filters** (keyword, phrase, regex, domain, author). Hide YouTube Shorts.
- **Read Later** and boards. Save any article to a Markdown note.
- **Google News** sources (edition, search or topic).
- A background **tab queue**: middle-click to collect, open all at once.
- **Source Audit** finds feeds that went quiet. OPML and JSON backup.
- Keyboard shortcuts: J / K, M, V, R, Ctrl+F, Ctrl+Z.

## Run it
Windows, Python 3.14.
1. Double-click `Launch.bat`. The first run creates a `.venv` and installs the packages (`Setup.bat`).
2. Import your own OPML file, or use **+ Follow Sources**.
3. Optional: `Create_Shortcut.bat`. Problems? `Launch_Debug.bat`.

Built with PySide6, feedparser, requests, BeautifulSoup, Pillow and lxml.

## Data
The database, thumbnails and logs stay in the app folder and are ignored by git.

## Licence
MIT

