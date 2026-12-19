import re
import xml.etree.ElementTree as ET
from typing import Tuple
from Feed2VR.core.db import AppDatabase

YT_PLAYLIST_RE = re.compile(r"https?://(?:www\.)?youtube\.com/playlist\?list=([A-Za-z0-9_-]+)")

def normalize_feed_url(url: str) -> str:
    url = (url or "").strip()
    m = YT_PLAYLIST_RE.match(url)
    if m:
        return f"https://www.youtube.com/feeds/videos.xml?playlist_id={m.group(1)}"
    return url

def import_opml(db: AppDatabase, opml_path: str, auto_archive_z: bool = False) -> Tuple[int, int]:
    tree = ET.parse(opml_path)
    root = tree.getroot()
    body = root.find("body")
    if body is None:
        return 0, 0

    folders_added = 0
    feeds_added = 0
    default_folder_id = None

    for outline in body.findall("outline"):
        xml_url = outline.attrib.get("xmlUrl", "").strip()
        if xml_url:
            if default_folder_id is None:
                default_folder_id = db.add_folder("Uncategorized")
                folders_added += 1
            title = outline.attrib.get("title") or outline.attrib.get("text") or xml_url
            html_url = outline.attrib.get("htmlUrl", "")
            db.add_feed(default_folder_id, title, normalize_feed_url(xml_url), html_url)
            feeds_added += 1
        else:
            fname = (outline.attrib.get("title") or outline.attrib.get("text") or "Folder").strip()
            is_arch = 1 if (auto_archive_z and fname.lower().startswith("z.")) else 0
            fid = db.add_folder(fname, is_archived=is_arch)
            folders_added += 1
            for child in outline.findall("outline"):
                curl = child.attrib.get("xmlUrl", "").strip()
                if not curl:
                    continue
                ctitle = child.attrib.get("title") or child.attrib.get("text") or curl
                chtml = child.attrib.get("htmlUrl", "")
                db.add_feed(fid, ctitle, normalize_feed_url(curl), chtml)
                feeds_added += 1

    return folders_added, feeds_added

def export_opml(db: AppDatabase, out_path: str):
    opml = ET.Element("opml", version="1.0")
    head = ET.SubElement(opml, "head")
    t = ET.SubElement(head, "title")
    t.text = "Feed2VR Subscriptions"
    body = ET.SubElement(opml, "body")

    folders = db.get_folders(include_archived=True)
    for fl in folders:
        f_el = ET.SubElement(body, "outline", text=fl["name"], title=fl["name"])
        feeds = db.get_feeds(folder_id=fl["id"], include_archived=True)
        for fd in feeds:
            attrs = {
                "type": "rss",
                "text": fd["title"],
                "title": fd["title"],
                "xmlUrl": fd["xml_url"],
            }
            if fd.get("html_url"):
                attrs["htmlUrl"] = fd["html_url"]
            ET.SubElement(f_el, "outline", **attrs)

    tree = ET.ElementTree(opml)
    ET.indent(tree, space="    ")
    tree.write(out_path, encoding="utf-8", xml_declaration=True)
