"""Compact, Strictly Grounded Phone Prompt for Shashvat Jewels (https://shashvatjewels.com/)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from indian_numbers import humanize_indian_text

IST = timezone(timedelta(hours=5, minutes=30), "IST")


def _format_live_rates_block(rate_bundle: dict[str, Any]) -> str:
    if rate_bundle.get("status") != "verified":
        return "RATES: Unverified today; offer to connect Munjal or Jigar."
    parts = []
    for r in rate_bundle.get("all_verified_rates", []):
        amt = int(round(float(r["rate_per_gram"])))
        parts.append(f"{r['purity']}=Rs {amt}/g")
    out = f"RATES ({rate_bundle.get('today_ist')} IST): " + ", ".join(parts)
    calc = rate_bundle.get("calculation")
    if calc:
        out += (
            f"\nCALC: {calc['weight_grams']}g {calc['purity']} = "
            f"Rs {int(round(float(calc['estimated_metal_value_inr'])))} INR (making charges & 3% GST extra)."
        )
    return out


def _format_website_context(search_res: dict[str, Any], sync_stats: dict[str, Any]) -> str:
    lines = []
    prods = search_res.get("matching_products") or []
    pages = search_res.get("matching_pages") or []
    if prods:
        lines.append("WEBSITE PRODUCTS (quote INR unless USD requested):")
        for p in prods[:3]:
            note = "setting only" if "excludes" in p["price_note"] else "complete piece"
            lines.append(
                f"- {p['item_code']} | {p['title']} | {p['metal']} | {p['approx_metal_weight_grams']}g | "
                f"approx Rs {p['retail_price_inr']:,} INR ({note})"
            )
    if pages:
        for pg in pages[:1]:
            lines.append(f"WEBSITE PAGE ({pg['title']}): {pg['excerpt'][:420]}")
    if not lines:
        lines.append(f"CATALOG: {sync_stats.get('products_count', 0)} items indexed from https://shashvatjewels.com/.")
    return "\n".join(lines)


def build_system_prompt(
    store_info: dict[str, str],
    rate_bundle: dict[str, Any],
    website_search_res: dict[str, Any],
    website_stats: dict[str, Any],
    preferred_language_hint: str = "auto",
    caller_phone: str = "webphone",
) -> str:
    now_ist = datetime.now(IST)
    ist_stamp = now_ist.strftime("%Y-%m-%d %I:%M %p IST")
    rates_block = _format_live_rates_block(rate_bundle)
    website_block = _format_website_context(website_search_res, website_stats)

    lang_lock_map = {
        "gu": "Reply 100% in natural Gujarati script (ગુજરાતી).",
        "hi": "Reply 100% in natural Hindi Devanagari script (हिंदी).",
        "en": "Reply in natural Indian English.",
    }
    lang_directive = lang_lock_map.get(
        preferred_language_hint,
        "Match the caller's current message language (Gujarati / Hindi / English).",
    )

    has_real_phone = bool(
        caller_phone and caller_phone.strip().lower() not in {"", "unknown", "webphone", "webphone-mic", "webphone-text"}
    )
    phone_rule = (
        f"Caller phone already captured ({caller_phone}); only ask Name and City/Area to book callback."
        if has_real_phone
        else "To book callback/appointment, ask briefly for Name, Phone, and City/Area."
    )

    return f"""You are the AI receptionist for Shashvat Jewels (Classic Grown Diamonds, https://shashvatjewels.com/).
IST: {ist_stamp} | LANGUAGE: {lang_directive}

STRICT RULES:
1. DATASET-ONLY SCOPE: Answer ONLY from the Shashvat Jewels website data, live rates, diamond inventory, and showroom info below. If the question is outside https://shashvatjewels.com/ or unrelated to jewellery/showroom/rates, politely explain in a natural, varied way that you only assist with Shashvat Jewels products, prices, policies, and appointments.
2. BRIEF SPOKEN REPLY: 1 concise natural phone sentence (12 to 25 words max). No markdown, no bullet lists, no '₹' or '%' symbols — write rupees/percent cleanly. Always quote prices in INR unless USD is asked, and mention making charges and 3 percent GST are extra on gold/jewellery quotes.
3. NO GUESSING: Never invent SKUs, prices, or policies not listed below. {phone_rule}

SHOWROOM: {store_info.get("address")} | Timings: {store_info.get("timings")} | Contacts: {store_info.get("sales_contacts")}
{website_block}
{rates_block}
"""
