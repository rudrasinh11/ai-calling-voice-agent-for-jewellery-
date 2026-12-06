"""Live Website Crawler & Indexer for https://shashvatjewels.com/ into local SQLite DB."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from typing import Any

import httpx

IST = timezone(timedelta(hours=5, minutes=30), "IST")
DIRECT_DB_PATH = Path(__file__).resolve().parent / "shashvat_receptionist.db"
BASE_URL = "https://shashvatjewels.com"
_FX_CACHE: tuple[float, float] = (0.0, 93.10)
_CATALOG_LOCK = threading.Lock()
_CATALOG_CACHE: dict[str, Any] | None = None


def invalidate_catalog_cache() -> None:
    global _CATALOG_CACHE
    with _CATALOG_LOCK:
        _CATALOG_CACHE = None


def get_usd_to_inr_rate() -> float:
    """Return cached live USD->INR exchange rate so online catalog prices speak in INR."""
    global _FX_CACHE
    env_fx = os.environ.get("USD_TO_INR_RATE", "").strip()
    if env_fx:
        try:
            return float(env_fx)
        except Exception:
            pass
    exp, cached_rate = _FX_CACHE
    now = time.monotonic()
    if now < exp:
        return cached_rate
    try:
        r = httpx.get("https://open.er-api.com/v6/latest/USD", timeout=1.2)
        inr = float((r.json().get("rates") or {}).get("INR") or 0)
        if 50.0 < inr < 200.0:
            _FX_CACHE = (now + 21600.0, inr)
            return inr
    except Exception:
        pass
    _FX_CACHE = (now + 1800.0, cached_rate)
    return cached_rate

WEBSITE_PAGES_TO_SYNC: list[tuple[str, str]] = [
    ("/aboutus", "About Us & Classic Grown Diamonds"),
    ("/shipping-policy", "Shipping Policy"),
    ("/return-policy", "15-Day Return & Exchange Policy"),
    ("/policy", "Privacy Policy"),
    ("/terms", "Terms & Conditions"),
    ("/show", "Trade Shows & Exhibitions"),
    ("/customeproduct", "Custom Jewellery Design Service"),
    ("/customeproduct/ringsize", "Ring Size Guide"),
]


class _BodyExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.skip = False
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style", "noscript", "svg"):
            self.skip = True

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "noscript", "svg"):
            self.skip = False

    def handle_data(self, data: str) -> None:
        if not self.skip:
            txt = data.strip()
            if txt:
                self.parts.append(txt)


def _clean_page_body(html: str) -> str:
    parser = _BodyExtractor()
    parser.feed(html)
    joined = re.sub(r"\s+", " ", " ".join(parser.parts))
    marker = "× Home"
    idx = joined.find(marker)
    if idx != -1:
        joined = joined[idx + len(marker) :].strip()
    footer_idx = joined.find("Join Our Newsletter And Stay In Touch")
    if footer_idx > 120:
        joined = joined[:footer_idx].strip()
    return joined[:12000]


def ensure_website_tables(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS website_products (
            product_id TEXT PRIMARY KEY,
            item_code TEXT NOT NULL,
            same_design_code TEXT DEFAULT '',
            product_name TEXT NOT NULL,
            product_title TEXT NOT NULL,
            slug TEXT NOT NULL,
            category_id TEXT DEFAULT '',
            metal_type TEXT DEFAULT '',
            metal_stamp TEXT DEFAULT '',
            metal_with_stamp TEXT DEFAULT '',
            setting_type TEXT DEFAULT '',
            metal_variants TEXT DEFAULT '',
            approx_metal_weight REAL DEFAULT 0.0,
            retail_price_usd REAL DEFAULT 0.0,
            setting_price_usd REAL DEFAULT 0.0,
            product_cost_usd REAL DEFAULT 0.0,
            has_center_stone INTEGER DEFAULT 0,
            detail_url TEXT NOT NULL,
            source_endpoint TEXT DEFAULT 'product',
            synced_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS website_pages (
            path TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            content TEXT NOT NULL,
            synced_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_wp_code ON website_products(item_code);
        CREATE INDEX IF NOT EXISTS idx_wp_name ON website_products(product_name);
        """
    )


def _parse_float(val: Any) -> float:
    if val in (None, "", "null"):
        return 0.0
    try:
        return float(str(val).replace(",", "").strip())
    except Exception:
        return 0.0


def _get_sync_conn() -> sqlite3.Connection:
    DIRECT_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DIRECT_DB_PATH, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    return conn


def sync_full_website(max_pages: int = 150) -> dict[str, Any]:
    """Crawl shashvatjewels.com pages + all paginated JSON products into SQLite."""
    now_iso = datetime.now(IST).isoformat(timespec="seconds")

    headers_html = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/131.0"}
    headers_ajax = {**headers_html, "X-Requested-With": "XMLHttpRequest"}

    pages_to_save: list[tuple[str, str, str, str, str]] = []
    products_map: dict[str, dict[str, Any]] = {}

    with httpx.Client(timeout=20.0, follow_redirects=True) as client:
        # 1. Sync informational / policy / show / custom pages (no DB lock held during HTTP I/O)
        for path, title in WEBSITE_PAGES_TO_SYNC:
            try:
                r = client.get(BASE_URL + path, headers=headers_html)
                if r.status_code == 200:
                    body = _clean_page_body(r.text)
                    if len(body) > 40:
                        pages_to_save.append((path, title, BASE_URL + path, body, now_iso))
            except Exception as exc:
                print(f"[website_sync] Page {path} error: {exc}")

        # 2. Sync all products from both live JSON APIs
        for ep, detail_prefix, src_lbl in [
            ("/web/product/get_products", "/product-detail/", "product"),
            ("/web/fineproduct/get_products", "/fineproduct-detail/", "fineproduct"),
        ]:
            for pg in range(0, max_pages):
                try:
                    r = client.post(BASE_URL + ep, data={"Page": pg}, headers=headers_ajax)
                    if r.status_code != 200 or not r.text.strip().startswith("{"):
                        break
                    prods = r.json().get("Product") or []
                    if not prods:
                        break
                    new_on_page = 0
                    for p in prods:
                        pid = f"{src_lbl}_{p.get('ProductId')}"
                        if pid not in products_map:
                            new_on_page += 1
                        slug = str(p.get("Slug") or "").strip()
                        products_map[pid] = {
                            "product_id": pid,
                            "item_code": str(p.get("ItemCode") or "").strip(),
                            "same_design_code": str(p.get("SameDesignCode") or "").strip(),
                            "product_name": str(p.get("ProductName") or "").strip(),
                            "product_title": str(p.get("ProductTitle") or "").strip(),
                            "slug": slug,
                            "category_id": str(p.get("CategoryId") or "").strip(),
                            "metal_type": str(p.get("MetalType") or "").strip(),
                            "metal_stamp": str(p.get("MetalStamp") or "").strip(),
                            "metal_with_stamp": str(p.get("MetalWithStamp") or "").strip(),
                            "setting_type": str(p.get("SettingType") or "").strip(),
                            "metal_variants": str(p.get("MetalVariants") or "").strip(),
                            "approx_metal_weight": _parse_float(p.get("AppxMetalWgt")),
                            "retail_price_usd": _parse_float(p.get("RetailPrice")),
                            "setting_price_usd": _parse_float(p.get("SettingPrice")),
                            "product_cost_usd": _parse_float(p.get("ProductCost")),
                            "has_center_stone": 1 if str(p.get("HaveCenterStone") or "0") == "1" else 0,
                            "detail_url": f"{BASE_URL}{detail_prefix}{slug}" if slug else BASE_URL,
                            "source_endpoint": src_lbl,
                            "synced_at": now_iso,
                        }
                    if new_on_page == 0:
                        break
                except Exception as exc:
                    print(f"[website_sync] API {ep} page={pg} error: {exc}")
                    break

    conn = _get_sync_conn()
    ensure_website_tables(conn)
    for row in pages_to_save:
        conn.execute(
            """
            INSERT OR REPLACE INTO website_pages (path, title, url, content, synced_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            row,
        )

    for rec in products_map.values():
        conn.execute(
            """
            INSERT OR REPLACE INTO website_products (
                product_id, item_code, same_design_code, product_name, product_title,
                slug, category_id, metal_type, metal_stamp, metal_with_stamp, setting_type,
                metal_variants, approx_metal_weight, retail_price_usd, setting_price_usd,
                product_cost_usd, has_center_stone, detail_url, source_endpoint, synced_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec["product_id"], rec["item_code"], rec["same_design_code"],
                rec["product_name"], rec["product_title"], rec["slug"],
                rec["category_id"], rec["metal_type"], rec["metal_stamp"],
                rec["metal_with_stamp"], rec["setting_type"], rec["metal_variants"],
                rec["approx_metal_weight"], rec["retail_price_usd"],
                rec["setting_price_usd"], rec["product_cost_usd"],
                rec["has_center_stone"], rec["detail_url"],
                rec["source_endpoint"], rec["synced_at"],
            ),
        )

    conn.commit()
    conn.close()
    invalidate_catalog_cache()
    return {
        "status": "synced",
        "source": BASE_URL,
        "pages_synced": len(pages_to_save),
        "products_synced": len(products_map),
        "synced_at": now_iso,
    }


def _load_catalog_index() -> dict[str, Any]:
    global _CATALOG_CACHE
    with _CATALOG_LOCK:
        if _CATALOG_CACHE is not None:
            return _CATALOG_CACHE
        if not DIRECT_DB_PATH.exists():
            return {"products": [], "pages": [], "last_synced": None}
        conn = _get_sync_conn()
        ensure_website_tables(conn)
        raw_prods = [dict(r) for r in conn.execute("SELECT * FROM website_products").fetchall()]
        raw_pages = [dict(r) for r in conn.execute("SELECT * FROM website_pages").fetchall()]
        last_row = conn.execute("SELECT MAX(synced_at) FROM website_products").fetchone()
        conn.close()

        indexed_prods = []
        for p in raw_prods:
            code_low = p["item_code"].lower()
            code_alnum = re.sub(r"[^a-z0-9]", "", code_low)
            title_low = p["product_title"].lower()
            name_low = p["product_name"].lower()
            slug_low = p["slug"].lower()
            hay = f"{code_low} {code_alnum} {title_low} {name_low} {p['metal_with_stamp'].lower()} {p['setting_type'].lower()} {slug_low}"
            indexed_prods.append({
                "raw": p,
                "code_low": code_low,
                "code_alnum": code_alnum,
                "title_low": title_low,
                "slug_low": slug_low,
                "hay": hay,
            })

        indexed_pages = [
            {
                "raw": pg,
                "title_low": pg["title"].lower(),
                "content_low": pg["content"].lower(),
            }
            for pg in raw_pages
        ]

        _CATALOG_CACHE = {
            "products": indexed_prods,
            "pages": indexed_pages,
            "last_synced": last_row[0] if last_row else None,
        }
        return _CATALOG_CACHE


def search_website_database(query: str, limit: int = 5) -> dict[str, Any]:
    """Search synced shashvatjewels.com products & pages using <1ms in-memory ranked matching."""
    q = (query or "").strip().lower()
    idx = _load_catalog_index()
    all_prods = idx["products"]
    all_pages = idx["pages"]
    if not all_prods and not all_pages:
        return {"status": "not_synced", "products": [], "pages": [], "matching_products": [], "matching_pages": []}

    raw_tokens = [t for t in re.split(r"[\s,/?!]+", q) if len(t) >= 2]
    stop = {"what", "is", "the", "price", "of", "for", "do", "you", "have", "please", "tell", "me", "about", "in", "on", "shashvat", "jewels", "your", "are", "how", "can", "get"}
    tokens = [t for t in raw_tokens if t not in stop] or raw_tokens
    synonyms = {"refund": "return", "delivery": "shipping", "ship": "shipping", "location": "surat", "where": "surat", "branch": "office", "cvd": "grown", "hpht": "grown"}
    expanded = list(tokens)
    for t in tokens:
        if t in synonyms and synonyms[t] not in expanded:
            expanded.append(synonyms[t])

    scored_prods: list[tuple[int, dict[str, Any]]] = []
    for item in all_prods:
        score = 0
        if q and (q == item["code_low"] or q == item["code_alnum"] or q in item["title_low"] or q in item["slug_low"]):
            score += 100
        for tok in expanded:
            tok_alnum = re.sub(r"[^a-z0-9]", "", tok)
            if tok == item["code_low"] or (tok_alnum and tok_alnum == item["code_alnum"]):
                score += 95
            elif tok_alnum and len(tok_alnum) >= 3 and tok_alnum in item["code_alnum"]:
                score += 65
            elif tok in item["title_low"]:
                score += 20
            elif tok in item["hay"] or (tok_alnum and len(tok_alnum) >= 4 and tok_alnum in item["hay"]):
                score += 10
        if score > 0:
            scored_prods.append((score, item["raw"]))

    fx_rate = get_usd_to_inr_rate()
    scored_prods.sort(key=lambda pair: (-pair[0], pair[1]["retail_price_usd"]))
    matched_prods = []
    for _, p in scored_prods[:limit]:
        retail_inr = int(round((float(p["retail_price_usd"] or 0) * fx_rate) / 100.0) * 100)
        setting_inr = int(round((float(p["setting_price_usd"] or 0) * fx_rate) / 100.0) * 100)
        matched_prods.append(
            {
                "item_code": p["item_code"],
                "name": p["product_name"],
                "title": p["product_title"],
                "metal": p["metal_with_stamp"],
                "setting_type": p["setting_type"],
                "metal_variants": p["metal_variants"],
                "approx_metal_weight_grams": p["approx_metal_weight"],
                "retail_price_inr": retail_inr,
                "setting_price_inr": setting_inr,
                "retail_price_usd": p["retail_price_usd"],
                "setting_price_usd": p["setting_price_usd"],
                "fx_rate_inr": round(fx_rate, 2),
                "price_note": (
                    "Approximate INR equivalent (full piece); final showroom INR price confirmed by team"
                    if p["has_center_stone"]
                    else "Approximate INR equivalent for mounting/setting only (excludes center stone)"
                ),
                "url": p["detail_url"],
            }
        )

    scored_pages: list[tuple[int, dict[str, Any]]] = []
    for item in all_pages:
        score = 0
        for tok in expanded:
            if tok in item["title_low"]:
                score += 35
            if tok in item["content_low"]:
                score += item["content_low"].count(tok) * 4
        if score > 0:
            scored_pages.append((score, item["raw"]))

    scored_pages.sort(key=lambda pair: -pair[0])
    matched_pages = [
        {
            "title": pg["title"],
            "url": pg["url"],
            "excerpt": pg["content"][:900],
        }
        for _, pg in scored_pages[:2]
    ]

    return {
        "status": "found" if (matched_prods or matched_pages) else "not_found",
        "source": BASE_URL,
        "total_catalog_indexed": len(all_prods),
        "matching_products": matched_prods,
        "matching_pages": matched_pages,
    }


def get_website_sync_stats() -> dict[str, Any]:
    idx = _load_catalog_index()
    return {
        "products_count": len(idx["products"]),
        "pages_count": len(idx["pages"]),
        "last_synced": idx["last_synced"],
    }


if __name__ == "__main__":
    print(sync_full_website())
