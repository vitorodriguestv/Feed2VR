"""Save an article to Obsidian as a Markdown note with YAML properties (0.4).

One file per article in the folder from Settings (default Documentos\\Desktops).
Highlights and notes come in a later release.
"""
import os
import re
from datetime import datetime
from typing import Any, Dict

from bs4 import BeautifulSoup, NavigableString, Tag

_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_BLOCK = {"p", "div", "section", "article", "blockquote", "figure", "table", "tr"}


def safe_filename(title: str, max_len: int = 120) -> str:
    name = _BAD.sub(" ", title or "Untitled")
    name = re.sub(r"\s+", " ", name).strip(" .")
    return (name[:max_len].rstrip(" .") or "Untitled")


def _yaml(value: str) -> str:
    """A YAML string in double quotes."""
    value = (value or "").replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{value}"'


def _iso_date(text: str) -> str:
    try:
        return datetime.strptime((text or "")[:19], "%Y-%m-%d %H:%M:%S").strftime("%Y-%m-%d")
    except ValueError:
        return (text or "")[:10]


def html_to_markdown(html: str) -> str:
    """Plain Markdown from feed HTML: paragraphs, headings, lists, links, bold, italics, images."""
    if not html or not html.strip():
        return ""
    if "<" not in html:
        return html.strip()
    soup = BeautifulSoup(html, "html.parser")
    for bad in soup(["script", "style", "iframe", "noscript"]):
        bad.decompose()

    def inline(node) -> str:
        if isinstance(node, NavigableString):
            return re.sub(r"\s+", " ", str(node))
        if not isinstance(node, Tag):
            return ""
        inner = "".join(inline(c) for c in node.children)
        name = node.name
        if name in ("strong", "b"):
            return f"**{inner.strip()}**" if inner.strip() else ""
        if name in ("em", "i"):
            return f"*{inner.strip()}*" if inner.strip() else ""
        if name == "code":
            return f"`{inner.strip()}`"
        if name == "a":
            href = node.get("href", "")
            text = inner.strip() or href
            return f"[{text}]({href})" if href.startswith("http") else text
        if name == "img":
            src = node.get("src", "")
            return f"![]({src})" if src.startswith("http") else ""
        if name == "br":
            return "\n"
        return inner

    out = []

    def block(node, depth=0):
        if isinstance(node, NavigableString):
            text = re.sub(r"\s+", " ", str(node)).strip()
            if text:
                out.append(text)
            return
        if not isinstance(node, Tag):
            return
        name = node.name
        if name and re.fullmatch(r"h[1-6]", name):
            level = int(name[1]) + 1 if int(name[1]) < 6 else 6
            out.append("#" * level + " " + inline(node).strip())
        elif name in ("ul", "ol"):
            for i, li in enumerate(node.find_all("li", recursive=False), start=1):
                mark = f"{i}." if name == "ol" else "-"
                out.append("    " * depth + f"{mark} " + inline(li).strip())
        elif name == "blockquote":
            text = inline(node).strip()
            if text:
                out.append("\n".join("> " + line for line in text.splitlines()))
        elif name == "pre":
            out.append("```\n" + node.get_text().rstrip() + "\n```")
        elif name in _BLOCK and any(isinstance(c, Tag) and (c.name in _BLOCK or c.name in ("ul", "ol", "pre") or re.fullmatch(r"h[1-6]", c.name or "")) for c in node.children):
            for c in node.children:
                block(c, depth)
        else:
            text = inline(node).strip()
            if text:
                out.append(text)

    root = soup.body or soup
    for child in root.children:
        block(child)
    text = "\n\n".join(p for p in out if p.strip())
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def build_note(art: Dict[str, Any]) -> str:
    title = art.get("title") or "Untitled"
    lines = [
        "---",
        f"title: {_yaml(title)}",
        f"source: {_yaml(art.get('url', ''))}",
        f"feed: {_yaml(art.get('feed_title', ''))}",
    ]
    if art.get("author"):
        lines.append(f"author: {_yaml(art['author'])}")
    if art.get("published_at"):
        lines.append(f"published: {_iso_date(art['published_at'])}")
    lines.append(f"saved: {datetime.now().strftime('%Y-%m-%d')}")
    if art.get("image_url"):
        lines.append(f"cover: {_yaml(art['image_url'])}")
    lines += ["tags: [feed2vr]", "---", "", f"# {title}", ""]
    if art.get("image_url"):
        lines += [f"![]({art['image_url']})", ""]
    body = html_to_markdown(art.get("content") or "") or html_to_markdown(art.get("summary") or "")
    if body:
        lines += [body, ""]
    lines.append(f"[Read the full article]({art.get('url', '')})")
    return "\n".join(lines) + "\n"


def save_article(art: Dict[str, Any], folder: str) -> str:
    """Write the note and return its path. A second save of the same title gets (2), (3)..."""
    if not folder:
        raise ValueError("No Obsidian folder set (Settings › General).")
    os.makedirs(folder, exist_ok=True)
    base = safe_filename(art.get("title") or "Untitled")
    path = os.path.join(folder, base + ".md")
    n = 2
    while os.path.exists(path):
        path = os.path.join(folder, f"{base} ({n}).md")
        n += 1
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(build_note(art))
    return path
