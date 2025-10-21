#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Stažení a přejmenování fotografií z 'vstup.csv' (ve stejné složce jako script).

Funkce:
- Sloučení více řádků se stejným 'Cislo'; fotky čísluje foto1, foto2, ...
- Deduplikace stejných URL pro stejné 'Cislo'.
- Názvy souborů: {Cislo}_{Vyrobce}_fotoX.ext (Vyrobce je volitelný; max 10 znaků, ASCII).
- Žádné '_v2' soubory – při kolizi najde další volné fotoX.
- Výstupy:
  - složka 'Vystup' s uloženými fotkami,
  - 'prejmenovani_log.csv' (log),
  - 'vystup_bez_duplikatu.csv' se sloupci Cislo;Vyrobce;Fotografie1;Fotografie2;...,
    kde hodnoty FotografieX jsou lokální názvy souborů (ne URL).

Povinné sloupce v CSV: Cislo, alespoň jeden z URL/URL2/URL3...
Volitelný sloupec: Vyrobce.
"""

import csv
import unicodedata
import mimetypes
from pathlib import Path
from urllib.parse import urlparse
from collections import defaultdict

# volitelně requests; jinak urllib
try:
    import requests  # type: ignore
except Exception:
    requests = None
import urllib.request, urllib.error, ssl

# ------------ Nastavení ------------
VSTUP_SOUBOR = "vstup.csv"
VYSTUP_DIR = "Vystup"
LOG_FILE = "prejmenovani_log.csv"
TAB_BEZ_DUP = "vystup_bez_duplikatu.csv"
REQ_TIMEOUT = 20
DETECT_DELIMS = ";,|\t"
ENCODING_CANDIDATES = ("utf-8-sig", "utf-8", "cp1250", "iso-8859-2", "latin-1")
# -----------------------------------

def strip_bom(s: str) -> str:
    return s.replace("\ufeff", "").strip() if isinstance(s, str) else s

def sanitize_manufacturer(manu: str, max_len: int = 10) -> str:
    if not manu:
        return ""
    manu = manu.strip()
    nfkd = unicodedata.normalize('NFKD', manu)
    ascii_str = nfkd.encode('ASCII', 'ignore').decode('ASCII')
    out = []
    for ch in ascii_str:
        if ch.isalnum():
            out.append(ch.upper())
        elif ch in [' ', '-', '.', '/', '\\', '+', '_']:
            out.append('_')
    # sloučení vícenásobných podtržítek
    cleaned = []
    prev_us = False
    for ch in out:
        if ch == '_':
            if not prev_us:
                cleaned.append(ch)
            prev_us = True
        else:
            cleaned.append(ch)
            prev_us = False
    res = ''.join(cleaned).strip('_')
    return res[:max_len]

def detect_encoding(p: Path) -> str:
    raw = p.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        return "utf-8-sig"
    for enc in ENCODING_CANDIDATES:
        try:
            raw.decode(enc)
            return enc
        except Exception:
            pass
    return "utf-8"

def detect_delimiter_from_text(text: str, default=';'):
    try:
        sample = text[:4096]
        dialect = csv.Sniffer().sniff(sample, delimiters=DETECT_DELIMS)
        return dialect.delimiter
    except Exception:
        first = text.splitlines()[0] if text else ""
        counts = {d: first.count(d) for d in [';', ',', '|', '\t']}
        best = max(counts, key=counts.get)
        return best if counts[best] > 0 else default

def read_rows(csv_path: Path):
    enc = detect_encoding(csv_path)
    text = csv_path.read_text(encoding=enc, errors='strict')
    delimiter = detect_delimiter_from_text(text)
    with csv_path.open('r', encoding=enc, newline='') as f:
        reader = csv.reader(f, delimiter=delimiter)
        headers = next(reader, [])
    if not headers:
        return [], [], enc, delimiter
    norm_headers = [strip_bom(h) for h in headers]
    rows = []
    with csv_path.open('r', encoding=enc, newline='') as f:
        reader = csv.DictReader(f, fieldnames=norm_headers, delimiter=delimiter)
        next(reader, None)
        for r in reader:
            clean = {strip_bom(k): strip_bom(r.get(k, "") or "") for k in norm_headers}
            rows.append(clean)
    return norm_headers, rows, enc, delimiter

def find_indexed_columns(headers, base_name):
    cols = []
    base_l = base_name.lower()
    for h in headers:
        hc = strip_bom(h); hl = hc.lower()
        if hl == base_l:
            cols.append((hc, 1))
        elif hl.startswith(base_l):
            suffix = hl[len(base_l):]
            if suffix.isdigit():
                cols.append((hc, int(suffix)))
    cols.sort(key=lambda x: x[1])
    return cols

def guess_ext_from_url_or_headers(url: str, headers) -> str:
    try:
        path = urlparse(url).path
    except Exception:
        path = ""
    ext = Path(path).suffix.lower()
    if ext in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tif", ".tiff"}:
        return ".jpg" if ext == ".jpeg" else ext
    ctype = ""
    if headers:
        try:
            ctype = (headers.get('Content-Type') or "").split(";")[0].strip().lower()
        except AttributeError:
            ctype = (headers.get_content_type() if hasattr(headers, "get_content_type") else "") or ""
    mapping = {
        "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/png": ".png",
        "image/gif": ".gif", "image/webp": ".webp", "image/bmp": ".bmp",
        "image/tiff": ".tif", "image/x-icon": ".ico", "image/vnd.microsoft.icon": ".ico",
        "application/octet-stream": ""
    }
    if ctype in mapping:
        return mapping[ctype]
    ext2 = mimetypes.guess_extension(ctype) or ""
    return ".jpg" if ext2 in (".jpeg", "", None) else ext2

def download_image(url: str):
    ua = "Mozilla/5.0 (compatible; ImageFetcher/1.1)"
    if requests is not None:
        r = requests.get(url, headers={"User-Agent": ua}, stream=True, timeout=REQ_TIMEOUT)
        r.raise_for_status()
        return r.content, r.headers
    req = urllib.request.Request(url, headers={"User-Agent": ua})
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=REQ_TIMEOUT, context=ctx) as resp:
        return resp.read(), resp.info()

def existing_name_taken(out_dir: Path, prefix: str, foto_label: str) -> bool:
    """Zkontroluje, zda existuje jakákoliv verze {prefix}{foto_label}.ext"""
    for ext in (".jpg", ".png", ".webp", ".gif", ".bmp", ".tif", ".jpeg"):
        if (out_dir / f"{prefix}{foto_label}{ext}").exists():
            return True
    return False

def main():
    work_dir = Path(__file__).resolve().parent
    csv_path = work_dir / VSTUP_SOUBOR
    out_dir = work_dir / VYSTUP_DIR
    out_dir.mkdir(exist_ok=True)

    headers, rows, used_enc, used_delim = read_rows(csv_path)
    if not rows:
        print("CSV neobsahuje žádná data nebo chybí hlavička."); return
    print(f"Načteno: {csv_path.name} (kódování: {used_enc}, oddělovač: '{used_delim}')")

    def find_col(name):
        for h in headers:
            if strip_bom(h).lower() == name.lower():
                return h
        return None

    col_cislo = find_col("Cislo")
    col_vyrobce = find_col("Vyrobce")
    url_cols = find_indexed_columns(headers, "URL")

    if not col_cislo:
        print("Chybí povinný sloupec 'Cislo'."); return
    if not url_cols:
        print("Nenalezen žádný sloupec 'URL', 'URL2', ..."); return

    # stav pro číslování a deduplikaci
    next_foto_index = defaultdict(lambda: 1)   # pro každé Cislo další fotoX
    seen_urls_per_cislo = defaultdict(set)     # deduplikace URL
    manu_by_cislo_clean = {}
    manu_by_cislo_raw = {}

    # pro výstupní tabulku: názvy souborů
    filenames_by_cislo = defaultdict(list)

    # log
    log_rows = []
    log_header = [
        "row_index","cislo","vyrobce_raw","vyrobce_clean",
        "photo_column","url","new_filename","status","message"
    ]

    for idx, row in enumerate(rows, start=2):
        cislo = (row.get(col_cislo) or "").strip()
        vyrobce_raw = (row.get(col_vyrobce) or "").strip() if col_vyrobce else ""

        if cislo and cislo not in manu_by_cislo_raw and vyrobce_raw:
            manu_by_cislo_raw[cislo] = vyrobce_raw
            manu_by_cislo_clean[cislo] = sanitize_manufacturer(vyrobce_raw, max_len=10)

        for col_name, _i in url_cols:
            url = (row.get(col_name) or "").strip()
            if not cislo or not url:
                if url:
                    log_rows.append([idx, cislo, vyrobce_raw, "", col_name, url, "", "skipped", "Chybí Cislo."])
                continue

            # deduplikace stejné URL pro stejné Cislo
            if url in seen_urls_per_cislo[cislo]:
                log_rows.append([idx, cislo, vyrobce_raw, "", col_name, url, "", "skipped_duplicate_url", "URL již použita pro stejné 'Cislo'."])
                continue

            manu_clean = manu_by_cislo_clean.get(cislo) or sanitize_manufacturer(vyrobce_raw, 10)
            prefix = f"{cislo}_{manu_clean}_" if manu_clean else f"{cislo}_"

            # najdi volné fotoX (aby nikdy nevzniklo _v2)
            foto_idx = next_foto_index[cislo]
            while existing_name_taken(out_dir, prefix, f"foto{foto_idx}"):
                foto_idx += 1
            next_foto_index[cislo] = foto_idx + 1
            foto_label = f"foto{foto_idx}"

            try:
                data, resp_headers = download_image(url)
                ext = guess_ext_from_url_or_headers(url, resp_headers)
                if ext == ".jpeg":
                    ext = ".jpg"
                new_name = f"{prefix}{foto_label}{ext}"
                (out_dir / new_name).write_bytes(data)

                # ulož stav
                seen_urls_per_cislo[cislo].add(url)
                filenames_by_cislo[cislo].append(new_name)

                log_rows.append([idx, cislo, vyrobce_raw, manu_clean, col_name, url, new_name, "saved", ""])
            except Exception as e:
                import urllib.error as _ue
                status = "download_error" if isinstance(e, (_ue.URLError, _ue.HTTPError)) else "error"
                log_rows.append([idx, cislo, vyrobce_raw, manu_clean, col_name, url, "", status, str(e)])

    # log
    with (work_dir / LOG_FILE).open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f, delimiter=';')
        w.writerow(log_header)
        w.writerows(log_rows)

    # výstupní tabulka: názvy souborů
    max_fotos = max((len(v) for v in filenames_by_cislo.values()), default=0)
    head = ["Cislo", "Vyrobce"] + [f"Fotografie{i}" for i in range(1, max_fotos + 1)]
    with (work_dir / TAB_BEZ_DUP).open('w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f, delimiter=';')
        w.writerow(head)
        for cislo in sorted(filenames_by_cislo.keys()):
            vyrobce = manu_by_cislo_raw.get(cislo, "")
            row = [cislo, vyrobce]
            row += filenames_by_cislo[cislo] + [""] * (max_fotos - len(filenames_by_cislo[cislo]))
            w.writerow(row)

    print(f"Hotovo. Složka s fotkami: {VYSTUP_DIR}")
    print(f"Log: {LOG_FILE}")
    print(f"Tabulka bez duplicit: {TAB_BEZ_DUP}")

if __name__ == "__main__":
    main()
