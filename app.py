import os, re, uuid, html
from urllib.parse import urljoin, urlparse
import requests
from bs4 import BeautifulSoup
from flask import Flask, Response, abort, request, send_file
from ebooklib import epub

SITE = "https://kolnovel.com"
APP = Flask(__name__)
UA = "Mozilla/5.0 (compatible; MolookOPDS/1.0; +personal OPDS reader)"
S = requests.Session()
S.headers.update({"User-Agent": UA})
CACHE = {}

def get_soup(url):
    if not url.startswith(SITE):
        abort(400)
    r = S.get(url, timeout=25)
    r.raise_for_status()
    return BeautifulSoup(r.text, "html.parser")

def clean(s):
    return re.sub(r"\s+", " ", s or "").strip()

def atom(title, entries, self_url, subtitle=""):
    esc = lambda x: html.escape(str(x), quote=True)
    parts = ['<?xml version="1.0" encoding="utf-8"?>',
      '<feed xmlns="http://www.w3.org/2005/Atom" xmlns:dc="http://purl.org/dc/terms/" xmlns:opds="http://opds-spec.org/2010/catalog">',
      f'<id>urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, self_url)}</id>',
      f'<title>{esc(title)}</title><updated>2026-12-23T00:00:00Z</updated>',
      f'<link rel="self" href="{esc(self_url)}" type="application/atom+xml;profile=opds-catalog;kind=navigation"/>',
      f'<link rel="start" href="{SITE}/opds" type="application/atom+xml;profile=opds-catalog"/>']
    if subtitle: parts.append(f'<subtitle>{esc(subtitle)}</subtitle>')
    for e in entries:
        parts.append('<entry>')
        parts.append(f'<title>{esc(e["title"])}</title><id>{esc(e["id"])}</id><updated>2026-12-23T00:00:00Z</updated>')
        if e.get("summary"): parts.append(f'<content type="text">{esc(e["summary"])}</content>')
        if e.get("author"): parts.append(f'<author><name>{esc(e["author"])}</name></author>')
        parts.append(f'<link rel="{esc(e.get("rel","subsection"))}" href="{esc(e["href"])}" type="{esc(e.get("type","application/atom+xml;profile=opds-catalog"))}"/>')
        parts.append('</entry>')
    parts.append('</feed>')
    return Response("".join(parts), mimetype="application/atom+xml; charset=utf-8")

def find_series_links(soup):
    found, seen = [], set()
    for a in soup.select('a[href*="/series/"]'):
        href = urljoin(SITE, a.get("href","").split("#")[0])
        title = clean(a.get_text(" ", strip=True))
        if not title or href.rstrip("/") == (SITE + "/series").rstrip("/") or href in seen:
            continue
        if not href.startswith(SITE + "/series/"): continue
        seen.add(href)
        card = a.find_parent(["article","li","div"])
        summary = clean(card.get_text(" ", strip=True))[:900] if card else ""
        found.append((title, href, summary))
    return found

def chapter_links(soup):
    out, seen = [], set()
    for a in soup.select('a[href]'):
        href = urljoin(SITE, a.get("href","").split("#")[0])
        title = clean(a.get_text(" ", strip=True))
        if not title or href in seen or not href.startswith(SITE + "/"): continue
        # Chapter pages on this site are individual paths outside /series/
        if "/series/" in href or href.rstrip("/") == SITE: continue
        if re.search(r"(الفصل|chapter|ch\\.?\\s*\\d)", title, re.I):
            seen.add(href); out.append((title, href))
    return out

@APP.get("/")
def home():
    return '<h2>ملوك الروايات — OPDS</h2><p>أضف هذا الرابط في Yomu:</p><code>/opds</code>'

@APP.get("/opds")
def catalog():
    url = SITE + "/series/"
    soup = get_soup(url)
    rows = find_series_links(soup)
    entries = [{"title":t, "id":u, "href":"/book?url="+requests.utils.quote(u,safe=""),
                "summary":d[:700]} for t,u,d in rows]
    return atom("ملوك الروايات", entries, request.url, "فهرس الروايات")

@APP.get("/book")
def book():
    url = request.args.get("url","")
    if not url.startswith(SITE + "/series/"): abort(400)
    soup = get_soup(url)
    title = clean((soup.select_one("h1") or soup.title).get_text(" ",strip=True))
    rows = chapter_links(soup)
    if not rows:
        # The novel page may link to its chapter list through a chapter/index link.
        rows = [(clean(a.get_text(" ",strip=True)), urljoin(SITE,a.get("href","")))
                for a in soup.select('a[href]') if re.search(r"(الفصل|chapter)", clean(a.get_text(" ",strip=True)), re.I)]
    entries = [{"title":t, "id":u, "href":"/download?url="+requests.utils.quote(u,safe=""),
                "rel":"http://opds-spec.org/acquisition/open-access",
                "type":"application/epub+zip"} for t,u in rows]
    return atom(title, entries, request.url, "فصول الرواية — اضغط الفصل لإضافته إلى المكتبة")

@APP.get("/download")
def download():
    url = request.args.get("url","")
    if not url.startswith(SITE + "/"): abort(400)
    soup = get_soup(url)
    title_el = soup.select_one("h1") or soup.title
    title = clean(title_el.get_text(" ",strip=True)) if title_el else "فصل"
    # Prefer article/main content containers; remove navigation, comments and scripts.
    candidates = soup.select("article, .entry-content, .chapter-content, .reading-content, .text-left, main")
    node = max(candidates, key=lambda n: len(n.get_text(" ",strip=True)), default=soup.body or soup)
    for bad in node.select("script,style,nav,header,footer,form,button,.comments,.comment,.ads,.ad"):
        bad.decompose()
    paragraphs = [clean(p.get_text(" ",strip=True)) for p in node.select("p")]
    paragraphs = [p for p in paragraphs if len(p) > 15]
    if len(paragraphs) < 3:
        paragraphs = [clean(x) for x in node.stripped_strings if len(clean(x)) > 25]
    body = "\n\n".join(paragraphs)
    if len(body) < 200:
        abort(502, "لم أستطع استخراج نص الفصل من صفحة الموقع؛ قد تكون بنية الصفحة تغيرت.")
    book = epub.EpubBook()
    book.set_identifier(url)
    book.set_title(title)
    book.set_language("ar")
    chapter = epub.EpubHtml(title=title, file_name="chapter.xhtml", lang="ar")
    safe_body = "".join(f"<p>{html.escape(p)}</p>" for p in paragraphs)
    chapter.content = f'<html><head><meta charset="utf-8"/></head><body dir="rtl"><h1>{html.escape(title)}</h1>{safe_body}<p><a href="{html.escape(url)}">المصدر: ملوك الروايات</a></p></body></html>'
    book.add_item(chapter)
    book.toc = (chapter,)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = ["nav", chapter]
    path = "/tmp/" + str(uuid.uuid4()) + ".epub"
    epub.write_epub(path, book)
    return send_file(path, as_attachment=True, download_name=re.sub(r'[\\\\/:*?"<>|]',"_",title)+".epub", mimetype="application/epub+zip")

if __name__ == "__main__":
    APP.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8080)))
