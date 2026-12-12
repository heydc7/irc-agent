#!/usr/bin/env python3
"""
IRC publications MCP server (stdio). Read-only.

Tools:
  find_publication(query)              -> which IRC codes match a topic / code
  search_pages(query, code?, limit?)   -> ranked page hits with snippets
  read_pages(code, start, end?)        -> page text (max 6 pages per call)
  render_page(code, page)              -> PNG of the page, for figures/tables/equations

Env:
  IRC_DB   path to irc.db built by ingest.py (default: ../data/irc.db)
"""
import os, re, sqlite3
from pathlib import Path

import pymupdf
from mcp.server.fastmcp import FastMCP, Image

DB = os.environ.get("IRC_DB", str(Path(__file__).resolve().parent.parent / "data" / "irc.db"))
MAX_PAGES = 6
mcp = FastMCP("irc")


def db():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)   # read-only
    con.row_factory = sqlite3.Row
    return con


def fts_query(q):
    """Turn free text into an FTS5 OR-query of quoted terms (safe against FTS syntax)."""
    terms = [t for t in re.findall(r"[A-Za-z0-9]+", q) if len(t) > 1]
    return " OR ".join(f'"{t}"' for t in terms) or '""'


def resolve(con, code):
    """Accept 'IRC:37', 'IRC 37-2018', 'SP:72', '37' ... and return the docs row."""
    c = code.upper().replace(" ", "")
    m = re.search(r"SP[:\-]?(\d+)", c)
    if m:
        key = f"IRC:SP:{int(m.group(1))}"
    else:
        m = re.search(r"(\d+)", c)
        key = f"IRC:{int(m.group(1))}" if m else c
    row = con.execute("SELECT * FROM docs WHERE key=? OR code=? LIMIT 1", (key, code)).fetchone()
    if not row:
        raise ValueError(f"No downloaded PDF for '{code}'. Use find_publication to check the catalog.")
    return row


@mcp.tool()
def find_publication(query: str) -> str:
    """Find IRC publications by topic or code (e.g. 'flexible pavement design', 'IRC:SP:72').
    Shows whether the PDF is available locally. Call this first for every question."""
    con = db()
    rows = con.execute(
        "SELECT c.code, c.title, d.code AS pdf_code FROM catalog c "
        "LEFT JOIN docs d ON d.doc_id = c.doc_id "
        "WHERE catalog MATCH ? ORDER BY bm25(catalog, 5.0, 1.0) LIMIT 8",
        (fts_query(query),)).fetchall()
    if not rows:
        return "No catalog match. Try different keywords or search_pages across all PDFs."

    def status(r):
        if not r["pdf_code"]:
            return "NOT downloaded"
        if r["pdf_code"] != r["code"]:
            return f"PDF available as {r['pdf_code']} (older edition than catalog; say so in the answer)"
        return "PDF available"
    return "\n".join(f"- {r['code']}: {r['title']}  [{status(r)}]" for r in rows)


@mcp.tool()
def search_pages(query: str, code: str = "", limit: int = 8) -> str:
    """Full-text search inside the downloaded PDFs. Optionally restrict to one code.
    Returns code, PDF page number, a snippet, and whether the page has figures/tables."""
    con = db()
    sql = ("SELECT d.code, p.page, p.visual, snippet(pages, 0, '[', ']', ' … ', 24) AS snip "
           "FROM pages p JOIN docs d ON d.doc_id = p.doc_id WHERE pages MATCH ?")
    args = [fts_query(query)]
    if code:
        sql += " AND p.doc_id = ?"
        args.append(resolve(con, code)["doc_id"])
    sql += " ORDER BY bm25(pages) LIMIT ?"
    args.append(max(1, min(int(limit), 20)))
    rows = con.execute(sql, args).fetchall()
    if not rows:
        return "No matches."
    return "\n".join(
        f"- {r['code']} p.{r['page']}{'  (visual: ' + r['visual'] + ')' if r['visual'] else ''}\n  {r['snip']}"
        for r in rows)


@mcp.tool()
def read_pages(code: str, start: int, end: int = 0) -> str:
    """Read the extracted text of PDF pages start..end (inclusive, max 6) of one publication.
    Page numbers are PDF page numbers as returned by search_pages."""
    con = db()
    d = resolve(con, code)
    end = end or start
    end = min(end, start + MAX_PAGES - 1, d["n_pages"])
    rows = con.execute(
        "SELECT page, visual, text FROM pages WHERE doc_id=? AND page BETWEEN ? AND ? ORDER BY page",
        (d["doc_id"], start, end)).fetchall()
    out = [f"{d['code']} — {d['title']}"]
    for r in rows:
        note = (f"\n[NOTE: page has {r['visual']}; extracted text may be incomplete — "
                f"call render_page('{d['code']}', {r['page']}) to see it]") if r["visual"] else ""
        out.append(f"\n===== PDF page {r['page']} ====={note}\n{r['text'].strip()}")
    return "\n".join(out)


@mcp.tool()
def render_page(code: str, page: int) -> Image:
    """Render one PDF page as a PNG image. Use for design catalogues, charts, tables and
    equations whose extracted text is garbled or missing. Requires a vision-capable model."""
    con = db()
    d = resolve(con, code)
    if not 1 <= page <= d["n_pages"]:
        raise ValueError(f"{d['code']} has pages 1..{d['n_pages']}")
    doc = pymupdf.open(d["file"])
    pix = doc[page - 1].get_pixmap(dpi=130)
    return Image(data=pix.tobytes("png"), format="png")


if __name__ == "__main__":
    mcp.run()   # stdio
