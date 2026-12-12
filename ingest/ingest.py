#!/usr/bin/env python3
"""
Build the IRC lookup index.

  python ingest.py --catalog List_of_IRC_Publications.pdf --pdfs ./pdfs --db ./data/irc.db [--ocr]

1. Parses the IRC sales list PDF into a catalog (code + title).
2. Opens every PDF in --pdfs, works out which IRC code it is FROM ITS CONTENT
   (filenames like irc.gov.in.037.2019.pdf are unreliable), and maps it to the catalog.
3. Stores per-page text in SQLite FTS5 and flags pages that hold figures/tables/images
   so the agent knows to render them instead of trusting extracted text.
"""
import argparse, collections, json, re, sqlite3, sys
from pathlib import Path

import pymupdf

# ---------- code normalisation ----------
RE_SP = re.compile(r"IRC\s*[:\-]?\s*SP\s*[:\-]\s*(\d+)\s*[-:]?\s*((?:19|20)\d{2})?", re.I)
RE_IRC = re.compile(r"IRC\s*:\s*(\d+)\s*[-:]\s*((?:19|20)\d{2})", re.I)
RE_PART = re.compile(r"\(\s*Part\s*[-\s]*([IVX\d]+)\s*\)", re.I)


def norm_key(series, num):
    return f"IRC:SP:{int(num)}" if series == "SP" else f"IRC:{int(num)}"


def parse_code(text):
    """Return (key, year, part) for the first IRC code in text, else None."""
    m = RE_SP.search(text)
    if m:
        return norm_key("SP", m.group(1)), m.group(2), None
    m = RE_IRC.search(text)
    if m:
        p = RE_PART.search(text[m.end():m.end() + 30])
        return norm_key("IRC", m.group(1)), m.group(2), (p.group(1).upper() if p else None)
    return None


# ---------- 1. catalog ----------
def parse_catalog(path):
    doc = pymupdf.open(path)
    lines = [l.strip() for p in doc for l in p.get_text().splitlines()]
    lines = [l for l in lines if l]
    entries, cur = [], None
    for l in lines:
        if re.fullmatch(r"\d{1,3}\.", l):          # serial number starts a new row
            if cur:
                entries.append(cur)
            cur = {"sno": int(l[:-1]), "raw": []}
        elif cur is not None:
            cur["raw"].append(l)
    if cur:
        entries.append(cur)

    out = []
    for e in entries:
        raw = list(e["raw"])
        while raw and re.fullmatch(r"[\d.,\-]+", raw[-1]):   # drop trailing qty/rate/postage
            raw.pop()
        lone_years = [l for l in raw if re.fullmatch(r"(?:19|20)\d{2}", l)]
        text = re.sub(r"\s+", " ", " ".join(raw)).strip()
        text = re.sub(r"(?:\b\d\s+)?\b\d+\.\d{2}\s+\d+\.\d{2}\b\s*", "", text)  # rate/postage split by page break
        text = re.sub(r"-\s+(?=\d{4})", "-", text)   # "IRC:SP:16- 2019" -> "IRC:SP:16-2019"
        parsed = parse_code(text)
        if parsed:
            key, year, part = parsed
            m = RE_SP.search(text) or RE_IRC.search(text)
            title = (text[:m.start()] + text[m.end():]).strip()
            if not year and lone_years:              # year wrapped onto a later line/page
                year = lone_years[0]
                title = re.sub(rf"\b{year}\b\s*", "", title, count=1).strip()
            title = RE_PART.sub("", title, count=1).strip(" :")
            code = f"{key}-{year}" if year else key
            if part:
                code += f" (Part {part})"
        else:                                       # MoRT&H, MoRD, HRB SR, JICA ...
            key, year, part, code, title = None, None, None, text.split(" ")[0], text
        out.append({"sno": e["sno"], "key": key, "code": code, "year": year,
                    "part": part, "title": title})
    return out


# ---------- 2. identify a PDF ----------
def identify_pdf(doc, filename):
    hits = collections.Counter()
    for i in range(min(len(doc), 15)):
        t = doc[i].get_text()
        for m in RE_SP.finditer(t):
            hits[(norm_key("SP", m.group(1)), m.group(2))] += 1
        for m in RE_IRC.finditer(t):
            hits[(norm_key("IRC", m.group(1)), m.group(2))] += 1
    if hits:
        (key, year), n = hits.most_common(1)[0]
        return key, year, f"content ({n} hits)"
    m = re.search(r"(sp\.)?0*(\d+)\.((?:19|20)\d{2})", filename, re.I)   # irc.gov.in.037.2019.pdf
    if m:
        return norm_key("SP" if m.group(1) else "IRC", m.group(2)), m.group(3), "filename"
    return None, None, "unknown"


# ---------- 3. pages ----------
def page_record(page, ocr):
    text = page.get_text("text")
    imgs = len(page.get_images(full=False))
    drawings = len(page.get_drawings())
    if ocr and len(text.strip()) < 50 and imgs:
        try:
            text = page.get_textpage_ocr(dpi=200, full=True).extractText()
        except Exception as ex:                    # tesseract missing etc.
            print(f"    OCR failed p{page.number + 1}: {ex}", file=sys.stderr)
    reasons = []
    if imgs:
        reasons.append("images")
    if drawings > 40:
        reasons.append("figures/tables")
    if len(text.strip()) < 300:
        reasons.append("little text")
    return text, ",".join(reasons)


SCHEMA = """
DROP TABLE IF EXISTS catalog; DROP TABLE IF EXISTS docs; DROP TABLE IF EXISTS pages;
CREATE VIRTUAL TABLE catalog USING fts5(code, title, key UNINDEXED, year UNINDEXED,
    doc_id UNINDEXED, tokenize='porter unicode61');
CREATE TABLE docs(doc_id INTEGER PRIMARY KEY, key TEXT, code TEXT, title TEXT, file TEXT,
    pdf_year TEXT, catalog_year TEXT, id_method TEXT, n_pages INTEGER);
CREATE VIRTUAL TABLE pages USING fts5(text, doc_id UNINDEXED, page UNINDEXED,
    visual UNINDEXED, tokenize='porter unicode61');
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", required=True)
    ap.add_argument("--pdfs", required=True)
    ap.add_argument("--db", required=True)
    ap.add_argument("--ocr", action="store_true", help="OCR image-only pages (needs tesseract)")
    a = ap.parse_args()

    Path(a.db).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(a.db)
    con.executescript(SCHEMA)

    cat = parse_catalog(a.catalog)
    by_key = collections.defaultdict(list)
    for c in cat:
        if c["key"]:
            by_key[c["key"]].append(c)
    print(f"catalog: {len(cat)} entries ({sum(1 for c in cat if c['key'])} with IRC codes)")

    matched = {}
    for pdf in sorted(Path(a.pdfs).glob("*.pdf")):
        doc = pymupdf.open(pdf)
        key, pdf_year, how = identify_pdf(doc, pdf.name)
        entry = by_key.get(key, [None])[0] if key else None
        title = entry["title"] if entry else (doc.metadata.get("title") or pdf.stem)
        code = entry["code"] if entry else (f"{key}-{pdf_year}" if key else pdf.stem)
        if entry and pdf_year and entry["year"] and pdf_year != entry["year"]:
            # cite the edition actually in the PDF, not the one on the sales list
            code = f"{key}-{pdf_year}" + (f" (Part {entry['part']})" if entry["part"] else "")
        cur = con.execute(
            "INSERT INTO docs(key,code,title,file,pdf_year,catalog_year,id_method,n_pages) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (key, code, title, str(pdf.resolve()), pdf_year,
             entry["year"] if entry else None, how, len(doc)))
        doc_id = cur.lastrowid
        if entry:
            matched[entry["sno"]] = doc_id
        n_vis = 0
        for page in doc:
            text, visual = page_record(page, a.ocr)
            n_vis += bool(visual)
            con.execute("INSERT INTO pages(text,doc_id,page,visual) VALUES(?,?,?,?)",
                        (text, doc_id, page.number + 1, visual))
        flag = ""
        if entry and pdf_year and entry["year"] and pdf_year != entry["year"]:
            flag = f"  !! edition {pdf_year} in PDF vs {entry['year']} in catalog"
        if not entry:
            flag = "  !! not found in catalog"
        print(f"  {pdf.name}: {code} via {how}, {len(doc)} pages, {n_vis} visual{flag}")

    for c in cat:
        con.execute("INSERT INTO catalog(code,title,key,year,doc_id) VALUES(?,?,?,?,?)",
                    (c["code"], c["title"], c["key"], c["year"], matched.get(c["sno"])))
    con.commit()
    Path(a.db).with_suffix(".catalog.json").write_text(json.dumps(cat, indent=1))
    print(f"done -> {a.db}  ({len(matched)} catalog entries have a downloaded PDF)")


if __name__ == "__main__":
    main()
