"""Live diamond & gold pricing engine with 60s TTL Google Sheets caching."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from typing import Any

import requests

# Default solitaire/jewelry sheet fallback (used ONLY when Google Sheets is not configured
# or unreachable so local dev tests work immediately without hallucinating missing matches).
DEFAULT_DIAMOND_INVENTORY: list[dict[str, Any]] = [
    {
        "sku": "SHV-SOL-050-EF-VVS1",
        "category": "solitaire",
        "shape": "round",
        "carat": 0.50,
        "color": "E",
        "clarity": "VVS1",
        "cut": "Excellent",
        "certification": "GIA",
        "price_inr": 145000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Certified natural solitaire.",
        "last_updated": "Today 10:00 AM",
    },
    {
        "sku": "SHV-SOL-100-F-VVS1",
        "category": "solitaire",
        "shape": "round",
        "carat": 1.00,
        "color": "F",
        "clarity": "VVS1",
        "cut": "Excellent",
        "certification": "GIA",
        "price_inr": 485000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Certified natural solitaire.",
        "last_updated": "Today 10:00 AM",
    },
    {
        "sku": "SHV-SOL-100-E-IF",
        "category": "solitaire",
        "shape": "round",
        "carat": 1.00,
        "color": "E",
        "clarity": "IF",
        "cut": "Ideal",
        "certification": "GIA",
        "price_inr": 640000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Certified natural solitaire.",
        "last_updated": "Today 10:00 AM",
    },
    {
        "sku": "SHV-SOL-100-G-VS1",
        "category": "solitaire",
        "shape": "oval",
        "carat": 1.00,
        "color": "G",
        "clarity": "VS1",
        "cut": "Excellent",
        "certification": "IGI",
        "price_inr": 345000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Certified natural oval solitaire.",
        "last_updated": "Today 10:00 AM",
    },
    {
        "sku": "SHV-SOL-150-F-VVS2",
        "category": "solitaire",
        "shape": "round",
        "carat": 1.50,
        "color": "F",
        "clarity": "VVS2",
        "cut": "Excellent",
        "certification": "GIA",
        "price_inr": 890000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Certified natural solitaire.",
        "last_updated": "Today 10:00 AM",
    },
    {
        "sku": "SHV-RING-075-F-VS1",
        "category": "ring",
        "shape": "round",
        "carat": 0.75,
        "color": "F",
        "clarity": "VS1",
        "cut": "Excellent",
        "certification": "IGI",
        "price_inr": 235000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Includes 18K gold solitaire mount.",
        "last_updated": "Today 10:00 AM",
    },
    {
        "sku": "SHV-NCK-300-EF-VVS",
        "category": "necklace",
        "shape": "round",
        "carat": 3.00,
        "color": "E",
        "clarity": "VVS1",
        "cut": "Excellent",
        "certification": "IGI",
        "price_inr": 385000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Diamond necklace set in 18K gold.",
        "last_updated": "Today 10:00 AM",
    },
    {
        "sku": "SHV-LSE-200-GH-VS",
        "category": "loose_diamond",
        "shape": "pear",
        "carat": 2.00,
        "color": "G",
        "clarity": "VS2",
        "cut": "Very Good",
        "certification": "GIA",
        "price_inr": 720000,
        "in_stock": True,
        "notes": "Excluding 3% GST and making charges. Loose natural diamond stone.",
        "last_updated": "Today 10:00 AM",
    },
]


def format_inr_spoken(amount: float | int) -> str:
    """Format an INR integer into Indian spoken words (crore/lakh/thousand/hundred)."""
    n = int(round(float(amount)))
    if n <= 0:
        return "0 rupees"

    parts: list[str] = []
    crores = n // 10_000_000
    n %= 10_000_000
    lakhs = n // 100_000
    n %= 100_000
    thousands = n // 1_000
    n %= 1_000
    hundreds = n // 100
    rem = n % 100

    if crores:
        parts.append(f"{crores} crore")
    if lakhs:
        parts.append(f"{lakhs} lakh")
    if thousands:
        parts.append(f"{thousands} thousand")
    if hundreds:
        parts.append(f"{hundreds} hundred")
    if rem:
        parts.append(str(rem))

    return f"{' '.join(parts)} rupees"


def _parse_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        cleaned = re.sub(r"[^0-9.]", "", str(val))
        return float(cleaned) if cleaned else None
    except Exception:
        return None


def _normalize_token(val: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(val or "").lower())


class LivePricingStore:
    """Fetches & caches live Google Sheet rates/inventory for <=200ms lookup."""

    def __init__(self, db_path: str, cache_ttl_seconds: int = 60) -> None:
        self.db_path = db_path
        self.cache_ttl = cache_ttl_seconds
        self._lock = threading.Lock()
        self._cached_at: float = 0.0
        self._cached_payload: dict[str, Any] | None = None

    def _fetch_sqlite_fallback(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        rates: list[dict[str, Any]] = []
        products: list[dict[str, Any]] = []
        if not self.db_path or not os.path.exists(self.db_path):
            return rates, products
        try:
            conn = sqlite3.connect(self.db_path)
            conn.row_factory = sqlite3.Row
            rates = [
                dict(r)
                for r in conn.execute(
                    "SELECT metal, purity, rate_per_gram, last_updated FROM daily_rates"
                ).fetchall()
            ]
            products = [
                dict(r)
                for r in conn.execute(
                    "SELECT id, name, category, metal, purity, weight_grams, making_charges_percent, in_stock, estimated_price, description FROM products"
                ).fetchall()
            ]
            conn.close()
        except Exception as exc:
            print(f"[price_service] SQLite fallback error: {exc}")
        return rates, products

    def _fetch_from_apps_script(self) -> dict[str, Any] | None:
        url = os.environ.get("GOOGLE_APPS_SCRIPT_URL", "").strip()
        api_key = os.environ.get("GOOGLE_SHEETS_API_KEY", "").strip()
        if not url or not api_key:
            return None
        resp = requests.get(url, params={"key": api_key}, timeout=6)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("status") != "ok":
            raise RuntimeError(f"Apps Script error: {payload}")
        return {
            "source": "google_apps_script",
            "last_updated": payload.get("last_updated", "Today"),
            "today_rates": payload.get("today_rates", []),
            "diamond_inventory": payload.get("diamond_inventory", []),
        }

    def _fetch_from_sheets_v4(self) -> dict[str, Any] | None:
        sheet_id = os.environ.get("GOOGLE_SHEETS_ID", "").strip()
        api_key = os.environ.get("GOOGLE_SHEETS_API_KEY", "").strip()
        if not sheet_id or not api_key:
            return None

        base = f"https://sheets.googleapis.com/v4/spreadsheets/{sheet_id}/values:batchGet"
        resp = requests.get(
            base,
            params=[
                ("ranges", "Today_Rates!A1:Z100"),
                ("ranges", "Diamond_Inventory!A1:Z500"),
                ("key", api_key),
            ],
            timeout=6,
        )
        resp.raise_for_status()
        ranges = resp.json().get("valueRanges", [])

        def _rows_to_dicts(values: list[list[Any]]) -> list[dict[str, Any]]:
            if len(values) < 2:
                return []
            headers = [re.sub(r"\s+", "_", str(h).strip().lower()) for h in values[0]]
            out = []
            for row in values[1:]:
                if not any(str(c).strip() for c in row):
                    continue
                item = {}
                for i, h in enumerate(headers):
                    item[h] = row[i] if i < len(row) else ""
                out.append(item)
            return out

        rates_vals = ranges[0].get("values", []) if len(ranges) > 0 else []
        diam_vals = ranges[1].get("values", []) if len(ranges) > 1 else []
        return {
            "source": "google_sheets_v4",
            "last_updated": "Live Sheet",
            "today_rates": _rows_to_dicts(rates_vals),
            "diamond_inventory": _rows_to_dicts(diam_vals),
        }

    def get_snapshot(self, force_refresh: bool = False) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if (
                not force_refresh
                and self._cached_payload is not None
                and (now - self._cached_at) < self.cache_ttl
            ):
                return self._cached_payload

            sheet_data: dict[str, Any] | None = None
            for fetcher in (self._fetch_from_apps_script, self._fetch_from_sheets_v4):
                try:
                    sheet_data = fetcher()
                    if sheet_data is not None:
                        break
                except Exception as exc:
                    print(f"[price_service] Live sheet fetch failed ({fetcher.__name__}): {exc}")

            sqlite_rates, sqlite_products = self._fetch_sqlite_fallback()
            if sheet_data is None:
                normalized_rates = [
                    {
                        "metal": r["metal"],
                        "purity": r["purity"],
                        "rate_per_gram_inr": r["rate_per_gram"],
                        "making_charges_percent": 10 if "gold" in r["metal"] else 8,
                        "gst_percent": 3,
                        "last_updated": r.get("last_updated") or "Today 10:00 AM",
                    }
                    for r in sqlite_rates
                ]
                sheet_data = {
                    "source": "local_sqlite_fallback",
                    "last_updated": normalized_rates[0]["last_updated"] if normalized_rates else "Today 10:00 AM",
                    "today_rates": normalized_rates,
                    "diamond_inventory": list(DEFAULT_DIAMOND_INVENTORY),
                    "sqlite_products": sqlite_products,
                }
            else:
                if not sheet_data.get("today_rates") and sqlite_rates:
                    sheet_data["today_rates"] = [
                        {
                            "metal": r["metal"],
                            "purity": r["purity"],
                            "rate_per_gram_inr": r["rate_per_gram"],
                            "making_charges_percent": 10,
                            "gst_percent": 3,
                            "last_updated": r.get("last_updated") or "Today",
                        }
                        for r in sqlite_rates
                    ]
                sheet_data["sqlite_products"] = sqlite_products

            self._cached_payload = sheet_data
            self._cached_at = now
            return sheet_data

    def lookup_price(self, params: dict[str, Any]) -> dict[str, Any]:
        """Lookup diamond or gold prices with fuzzy filtering & high-trust guardrails."""
        snapshot = self.get_snapshot()
        category = _normalize_token(params.get("category"))
        carat = _parse_float(params.get("carat"))
        color = _normalize_token(params.get("color"))
        clarity = _normalize_token(params.get("clarity"))
        shape = _normalize_token(params.get("shape"))
        certification = _normalize_token(params.get("certification"))
        purity = _normalize_token(params.get("purity"))
        grams = _parse_float(params.get("weight_grams") or params.get("grams"))

        # Guardrail: transfer B2B/wholesale bulk requests directly to specialist.
        quantity = _parse_float(params.get("quantity")) or 1
        if category in {"wholesale", "b2b", "bulk"} or quantity >= 5:
            return {
                "status": "transfer_required",
                "reason": "wholesale_or_bulk_order",
                "action": "transfer_to_specialist",
                "message": "Bulk or wholesale diamond parcel inquiries require a senior specialist.",
            }

        # Handle live Gold / Silver rate lookup first
        if category in {"goldrate", "gold", "silver", "silverrate", "metalrate"} or (not carat and purity):
            rates = snapshot.get("today_rates", [])
            if not rates:
                return {"status": "not_found", "action": "transfer_to_specialist"}

            target_key = purity or ("18k" if "18" in category else "24k" if "24" in category else "silver" if "silver" in category else "22k")
            matched = next(
                (
                    r for r in rates
                    if target_key in _normalize_token(f"{r.get('metal','')}{r.get('purity','')}")
                ),
                rates[0],
            )
            rate_inr = _parse_float(matched.get("rate_per_gram_inr") or matched.get("rate_per_gram")) or 0
            weight = grams if grams and grams > 0 else 10.0
            total_inr = int(round(rate_inr * weight))
            rate_10g_inr = int(round(rate_inr * 10))
            making = matched.get("making_charges_percent", 10)
            return {
                "status": "found",
                "data_source": snapshot.get("source"),
                "item_summary": f"{matched.get('purity') or matched.get('metal')} — ₹{int(rate_inr):,} per gram (₹{rate_10g_inr:,} per 10g)",
                "price_inr": total_inr if grams else int(rate_inr),
                "price_spoken_format": (
                    f"{format_inr_spoken(total_inr)} for {weight:g} grams base gold value"
                    if grams
                    else f"{format_inr_spoken(rate_inr)} per gram, or {format_inr_spoken(rate_10g_inr)} for 10 grams"
                ),
                "notes": f"Excluding 3% GST and making charges (typically {making}% on finished jewelry).",
                "last_updated": str(matched.get("last_updated") or snapshot.get("last_updated", "Today")),
                "all_rates": rates,
            }

        # Diamond / Solitaire / Jewelry lookup
        inventory = snapshot.get("diamond_inventory", [])
        scored: list[tuple[int, dict[str, Any]]] = []
        for item in inventory:
            score = 0
            item_cat = _normalize_token(item.get("category"))
            item_shape = _normalize_token(item.get("shape"))
            item_color = _normalize_token(item.get("color"))
            item_clarity = _normalize_token(item.get("clarity"))
            item_cert = _normalize_token(item.get("certification"))
            item_carat = _parse_float(item.get("carat"))

            # Hard rejection only if caller gave a non-matching category unless broad search
            if category and item_cat and category not in {"diamond", "all", "jewellery", "jewelry"}:
                if category not in item_cat and item_cat not in category:
                    continue
                score += 25

            if shape:
                if shape != item_shape:
                    continue
                score += 20

            if carat is not None and item_carat is not None:
                diff = abs(item_carat - carat)
                if diff > 0.35:
                    continue
                score += max(0, int(40 - diff * 100))

            if color:
                if color in item_color or item_color in color:
                    score += 18
                else:
                    # Slight tolerance within same color group; skip distant mismatches
                    continue

            if clarity:
                if clarity in item_clarity or item_clarity in clarity:
                    score += 18
                else:
                    continue

            if certification:
                if certification != item_cert:
                    continue
                score += 12

            scored.append((score, item))

        if not scored:
            return {
                "status": "not_found",
                "action": "transfer_to_specialist",
                "data_source": snapshot.get("source"),
                "message": "Exact diamond specification was not found in today's sheet. Transfer caller to diamond specialist.",
            }

        scored.sort(key=lambda pair: (-pair[0], _parse_float(pair[1].get("price_inr")) or 0))
        candidates = [pair[1] for pair in scored]
        top = candidates[0]
        price_inr = int(round(_parse_float(top.get("price_inr")) or 0))

        # Check missing specs so receptionist asks natural clarifying follow-up when appropriate
        missing_specs: list[str] = []
        if not color:
            missing_specs.append("color grade (e.g., D, E, F, or G)")
        if not certification:
            missing_specs.append("certification preference (GIA or IGI)")
        if not clarity:
            missing_specs.append("clarity (e.g., IF, VVS1, VVS2, or VS1)")

        summary = (
            f"{float(_parse_float(top.get('carat')) or 0):.2f} Carat "
            f"{str(top.get('shape', '')).title()} "
            f"{str(top.get('certification', '')).upper()} Certified, "
            f"{str(top.get('color', '')).upper()} Color, "
            f"{str(top.get('clarity', '')).upper()} Clarity "
            f"{str(top.get('category', 'solitaire')).replace('_', ' ').title()}"
        ).strip()

        prices = [int(round(_parse_float(c.get("price_inr")) or 0)) for c in candidates if _parse_float(c.get("price_inr"))]
        min_p, max_p = (min(prices), max(prices)) if prices else (price_inr, price_inr)
        if len(candidates) > 1 and min_p != max_p:
            spoken = f"starting from {format_inr_spoken(min_p)} up to {format_inr_spoken(max_p)}"
        else:
            spoken = format_inr_spoken(price_inr)

        clarifying = (
            f"Ask the caller their preferred {' and '.join(missing_specs[:2])} for an exact match."
            if missing_specs and len(candidates) > 1
            else ""
        )

        return {
            "status": "found",
            "data_source": snapshot.get("source"),
            "sku": top.get("sku"),
            "item_summary": summary,
            "price_inr": price_inr,
            "price_spoken_format": spoken,
            "match_count": len(candidates),
            "clarifying_question": clarifying,
            "notes": "Excluding 3% GST and making charges. Certified natural diamond.",
            "last_updated": str(top.get("last_updated") or snapshot.get("last_updated", "Today 10:00 AM")),
            "matching_options": [
                {
                    "sku": c.get("sku"),
                    "carat": c.get("carat"),
                    "shape": c.get("shape"),
                    "color": c.get("color"),
                    "clarity": c.get("clarity"),
                    "certification": c.get("certification"),
                    "price_inr": int(round(_parse_float(c.get("price_inr")) or 0)),
                }
                for c in candidates[:3]
            ],
        }
