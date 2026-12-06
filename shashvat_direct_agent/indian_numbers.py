"""Authentic Indian (Gujarati & Hindi) Number-to-Desi-Words Converter for Voice & Text."""

from __future__ import annotations

import re

GU_0_99: list[str] = [
    "શૂન્ય", "એક", "બે", "ત્રણ", "ચાર", "પાંચ", "છ", "સાત", "આઠ", "નવ",
    "દસ", "અગિયાર", "બાર", "તેર", "ચૌદ", "પંદર", "સોળ", "સત્તર", "અઢાર", "ઓગણીસ",
    "વીસ", "એકવીસ", "બાવીસ", "તેવીસ", "ચોવીસ", "પચ્ચીસ", "છવ્વીસ", "સત્તાવીસ", "અઠ્ઠાવીસ", "ઓગણત્રીસ",
    "ત્રીસ", "એકત્રીસ", "બત્રીસ", "તેત્રીસ", "ચોત્રીસ", "પાંત્રીસ", "છત્રીસ", "સડત્રીસ", "અડત્રીસ", "ઓગણચાલીસ",
    "ચાલીસ", "એકતાલીસ", "બેતાલીસ", "તેતાલીસ", "ચુમ્માલીસ", "પિસ્તાલીસ", "છેતાલીસ", "સુડતાલીસ", "અડતાલીસ", "ઓગણપચાસ",
    "પચાસ", "એકાવન", "બાવન", "ત્રેપન", "ચોપન", "પંચાવન", "છપ્પન", "સત્તાવન", "અઠ્ઠાવન", "ઓગણસાઠ",
    "સાઠ", "એકસઠ", "બાસઠ", "ત્રેસઠ", "ચોસઠ", "પાંસઠ", "છાસઠ", "સડસઠ", "અડસઠ", "અગણોસિત્તેર",
    "સિત્તેર", "એકોતેર", "બોતેર", "તોતેર", "ચુમોતેર", "પંચોતેર", "છોતેર", "સિત્યોતેર", "ઇઠ્યોતેર", "ઓગણ્યાએંસી",
    "એંસી", "એક્યાસી", "બ્યાસી", "ત્યાસી", "ચોર્યાસી", "પંચ્યાસી", "છ્યાસી", "સિત્યાસી", "અઠ્યાસી", "નેવ્યાસી",
    "નેવું", "એકાણું", "બાણું", "ત્રાણું", "ચોરાણું", "પંચાણું", "છન્નું", "સત્તાણું", "અઠ્ઠાણું", "નવ્વાણું",
]

HI_0_99: list[str] = [
    "शून्य", "एक", "दो", "तीन", "चार", "पांच", "छह", "सात", "आठ", "नौ",
    "दस", "ग्यारह", "बारह", "तेरह", "चौदह", "पंद्रह", "सोलह", "सत्रह", "अठारह", "उन्नीस",
    "बीस", "इक्कीस", "बाईस", "तेईस", "चौबीस", "पच्चीस", "छब्बीस", "सत्ताईस", "अट्ठाईस", "उनतीस",
    "तीस", "इकतीस", "बत्तीस", "तैंतीस", "चौंतीस", "पैंतीस", "छत्तीस", "सैंतीस", "अड़तीस", "उनतालीस",
    "चालीस", "इकतालीस", "बयालीस", "तैंतालीस", "चवालीस", "पैंतालीस", "छियालीस", "सैंतालीस", "अड़तालीस", "उनचास",
    "पचास", "इक्यावन", "बावन", "तिरेपन", "चौवन", "पचपन", "छप्पन", "सत्तावन", "अट्ठावन", "उनसठ",
    "साठ", "इकसठ", "बासठ", "तिरेसठ", "चौंसठ", "पैंसठ", "छियासठ", "सड़सठ", "अड़सठ", "उनहत्तर",
    "सत्तर", "इकहत्तर", "बहत्तर", "तिहत्तर", "चौहत्तर", "पचहत्तर", "छिहत्तर", "सतहत्तर", "अठहत्तर", "उनासी",
    "अस्सी", "इक्यासी", "बयासी", "तिरासी", "चौरासी", "पचासी", "छियासी", "सतासी", "अठासी", "नवासी",
    "नब्बे", "इक्यानवे", "बानवे", "तिरानवे", "चौरानवे", "पचानवे", "छियानवे", "सत्तानवे", "अट्ठानवे", "निन्यानवे",
]

_INDIC_DIGITS = str.maketrans("૦૧૨૩૪૫૬૭૮૯०१२३४५६७८९", "01234567890123456789")


def to_ascii_digits(text: str) -> str:
    return text.translate(_INDIC_DIGITS)


def int_to_gujarati_words(n: int) -> str:
    if n < 0:
        return "માઇનસ " + int_to_gujarati_words(-n)
    if n < 100:
        return GU_0_99[n]
    parts: list[str] = []
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, n = divmod(n, 1_000)
    hundred, rem = divmod(n, 100)

    if crore:
        parts.append(f"{int_to_gujarati_words(crore)} કરોડ")
    if lakh:
        parts.append(f"{int_to_gujarati_words(lakh)} લાખ")
    if thousand:
        parts.append(f"{int_to_gujarati_words(thousand)} હજાર")
    if hundred:
        # Natural spoken Gujarati: 100='સો', 200='બસો', else '<digit>સો'
        if hundred == 1:
            parts.append("સો")
        elif hundred == 2:
            parts.append("બસો")
        else:
            parts.append(f"{GU_0_99[hundred]}સો")
    if rem:
        parts.append(GU_0_99[rem])
    return " ".join(parts)


def int_to_hindi_words(n: int) -> str:
    if n < 0:
        return "माइनस " + int_to_hindi_words(-n)
    if n < 100:
        return HI_0_99[n]
    parts: list[str] = []
    crore, n = divmod(n, 10_000_000)
    lakh, n = divmod(n, 100_000)
    thousand, n = divmod(n, 1_000)
    hundred, rem = divmod(n, 100)

    if crore:
        parts.append(f"{int_to_hindi_words(crore)} करोड़")
    if lakh:
        parts.append(f"{int_to_hindi_words(lakh)} लाख")
    if thousand:
        parts.append(f"{int_to_hindi_words(thousand)} हजार")
    if hundred:
        parts.append(f"{HI_0_99[hundred]} सौ")
    if rem:
        parts.append(HI_0_99[rem])
    return " ".join(parts)


def _words_fn(lang: str):
    if lang == "gu":
        return int_to_gujarati_words, "રૂપિયા", "ડોલર", "ટકા", "કેરેટ", "જી.એસ.ટી.", "ગ્રામ"
    if lang in ("hi", "hinglish"):
        return int_to_hindi_words, "रुपये", "डॉलर", "प्रतिशत", "कैरेट", "जी.एस.टी.", "ग्राम"
    return None, "rupees", "dollars", "percent", "karat", "GST", "grams"


def _strip_trailing_zeros(num_str: str) -> str:
    clean = num_str.replace(",", "")
    if "." in clean:
        clean = clean.rstrip("0").rstrip(".")
    return clean or "0"


def humanize_indian_text(text: str, lang: str) -> str:
    """Turn ₹, %, K, weights, acronyms, and numbers into natural spoken desi words so text & TTS match 100%."""
    s = (
        text.replace("\u2011", "-")
        .replace("\u202f", " ")
        .replace("\u00a0", " ")
        .replace("—", ", ")
    )
    fn, rupee_w, dollar_w, pct_w, karat_w, gst_w, gram_w = _words_fn(lang)

    # Normalize /g, /gm, /gram before number conversion
    if lang == "gu":
        s = re.sub(r"\s*(?:/\s*(?:grams?|gms?|g)\b|per\s+gram\b)", " પ્રતિ ગ્રામ", s, flags=re.I)
    elif lang in ("hi", "hinglish"):
        s = re.sub(r"\s*(?:/\s*(?:grams?|gms?|g)\b|per\s+gram\b)", " प्रति ग्राम", s, flags=re.I)
    else:
        s = re.sub(r"\s*/\s*(?:grams?|gms?|g)\b", " per gram", s, flags=re.I)

    if fn is None:
        # Remove hyphens inside karat/carat terms ('24-karat' -> '24 carat') BEFORE numeric ranges
        s = re.sub(r"\b(\d+)\s*(?:[-–—]\s*(?:karats?|carats?|kerets?)|[kK])\b", r"\1 carat", s, flags=re.I)
        s = re.sub(r"\bkarats?\b", "carat", s, flags=re.I)
        # Address/number ranges like '14-18' -> '14 to 18' so TTS never says 'one-two'
        s = re.sub(r"(?<![A-Za-z0-9-])(\d{1,3})\s*[-–—]\s*(\d{1,3})(?![A-Za-z0-9-])", r"\1 to \2", s)
        s = re.sub(
            r"(?:₹|Rs\.?|INR)\s*([0-9][0-9,]*(?:\.[0-9]+)?(?:\s+(?:crores?|lakhs?|thousands?|hundreds?|[0-9]+))*)",
            lambda m: f"{m.group(1).replace(',', '')} rupees",
            s,
            flags=re.I,
        )
        s = s.replace("₹", "rupees")
        s = re.sub(r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)(?:\s*USD)?", lambda m: f"{_strip_trailing_zeros(m.group(1))} dollars", s, flags=re.I)
        s = re.sub(r"([0-9]+(?:\.[0-9]+)?)\s*%", lambda m: f"{_strip_trailing_zeros(m.group(1))} percent", s)
        s = re.sub(r"\b([0-9]+(?:\.[0-9]+)?)\s*(?:gms?|g)\b", lambda m: f"{_strip_trailing_zeros(m.group(1))} grams", s, flags=re.I)
        s = re.sub(r"\b(rupees)\s+(rupees)\b", r"\1", s, flags=re.I)
        return re.sub(r"\s{2,}", " ", s).strip()

    s = to_ascii_digits(s)

    def _num_to_words(num_str: str) -> str:
        clean = _strip_trailing_zeros(num_str)
        if "." in clean:
            whole, frac = clean.split(".", 1)
            w_txt = fn(int(whole)) if whole.isdigit() else whole
            f_txt = " ".join(fn(int(d)) for d in frac if d.isdigit())
            point_w = "પોઇન્ટ" if lang == "gu" else "पॉइंट"
            return f"{w_txt} {point_w} {f_txt}".strip()
        return fn(int(clean)) if clean.isdigit() else num_str

    # 0. Address/number ranges like '14-18', '14 to 18', '8-12' -> 'ચૌદ થી અઢાર' / 'चौदह से अठारह'
    range_joiner = "થી" if lang == "gu" else "से"
    s = re.sub(
        r"(?<![A-Za-z0-9-])(\d{1,3})\s*(?:[-–—]|\bto\b)\s*(\d{1,3})(?![A-Za-z0-9-])",
        lambda m: f"{_num_to_words(m.group(1))} {range_joiner} {_num_to_words(m.group(2))}",
        s,
        flags=re.I,
    )

    # 1. INR currency (₹ / Rs / INR), preserving multi-word mixed numbers like '₹7 હજાર 850'
    def _inr_mixed_repl(m: re.Match[str]) -> str:
        inner = re.sub(r"[0-9][0-9,]*(?:\.[0-9]+)?", lambda d: _num_to_words(d.group(0)), m.group(1))
        return f"{inner} {rupee_w}"

    s = re.sub(
        r"(?:₹|Rs\.?|INR)\s*([0-9][0-9,]*(?:\.[0-9]+)?(?:\s+(?:કરોડ|લાખ|હજાર|સો|करोड़|लाख|हजार|सौ|[0-9]+))*)",
        _inr_mixed_repl,
        s,
        flags=re.I,
    )
    s = s.replace("₹", f" {rupee_w} ")
    if lang == "gu":
        s = re.sub(r"\b(રૂપિયા)\s+(આઠસો|બસો|સો|[0-9]+)\b", r"\2 \1", s)

    # 2. USD currency ($ + USD)
    s = re.sub(
        r"\$\s*([0-9][0-9,]*(?:\.[0-9]+)?)(?:\s*USD)?",
        lambda m: f"{_num_to_words(m.group(1))} {dollar_w}",
        s,
        flags=re.I,
    )

    # 3. Percentages (3% -> ત્રણ ટકા / तीन प्रतिशत)
    s = re.sub(r"([0-9]+(?:\.[0-9]+)?)\s*%", lambda m: f"{_num_to_words(m.group(1))} {pct_w}", s)

    # 4. Karats (22K / 22કે / carat / ct -> બાવીસ કેરેટ / बाईस कैरेट)
    s = re.sub(r"(?<![A-Za-z])(\d+)\s*(?:[kK]\b|કે(?!\w)|के(?!\w))", lambda m: f"{_num_to_words(m.group(1))} {karat_w}", s)
    s = re.sub(r"\b(?:carats?|cts?)\b", karat_w, s, flags=re.I)
    if lang == "gu":
        s = re.sub(r"(ચોવીસ|બાવીસ|અઢાર|ચૌદ)કે(?!\w)", r"\1 કેરેટ", s)

    # 5. Weight units (10g / 15gm -> દસ ગ્રામ / दस ग्राम)
    s = re.sub(
        r"(?<![A-Za-z-])([0-9]+(?:\.[0-9]+)?)\s*(?:grams?|gms?|g)\b",
        lambda m: f"{_num_to_words(m.group(1))} {gram_w}",
        s,
        flags=re.I,
    )

    # 5.5 Split 6-digit Indian pincodes cleanly so '394510' never speaks as 3 lakh 94 thousand
    s = re.sub(
        r"\b(\d{6})\b",
        lambda m: " ".join(fn(int(ch)) for ch in m.group(1)),
        s,
    )

    # 6. Standalone numbers not glued to alphanumeric SKU letters
    s = re.sub(
        r"(?<![A-Za-z0-9-])([0-9][0-9,]*(?:\.[0-9]+)?)(?![A-Za-z0-9-])",
        lambda m: _num_to_words(m.group(1)),
        s,
    )

    # 7. Dotted Indian-script acronyms so Sarvam bulbul:v3 articulates every letter cleanly
    if lang == "gu":
        s = re.sub(r"(?:\bGST\b|જી\s+એસ\s+ટી|જીએસટી)", gst_w, s, flags=re.I)
        s = re.sub(r"\bGIA\b", "જી.આઈ.એ.", s, flags=re.I)
        s = re.sub(r"\bIGI\b", "આઈ.જી.આઈ.", s, flags=re.I)
        s = re.sub(r"\bCVD\b", "સી.વી.ડી.", s, flags=re.I)
        s = re.sub(r"\bUSD\b", "ડોલર", s, flags=re.I)
        s = re.sub(r"(?<!\S)બે\s+સો(?!\S)", "બસો", s)
        s = s.replace("ગહનાઓ", "દાગીના").replace("ગહના", "દાગીના")
        s = s.replace("લેબ-ગ્રોઇન", "લેબ-ગ્રોન").replace("લેબ ગ્રોઇન", "લેબ-ગ્રોન").replace("ગrown", "ગ્રોન")
    else:
        s = re.sub(r"(?:\bGST\b|जी\s+एस\s+ટી|जीएसटी|जी\s+एस\s+टी)", gst_w, s, flags=re.I)
        s = re.sub(r"\bGIA\b", "जी.आई.ए.", s, flags=re.I)
        s = re.sub(r"\bIGI\b", "आई.जी.आई.", s, flags=re.I)
        s = re.sub(r"\bCVD\b", "सी.वी.डी.", s, flags=re.I)
        s = re.sub(r"\bUSD\b", "डॉलर", s, flags=re.I)
        s = s.replace("मेटिंग", "मेकिंग")

    return re.sub(r"\s{2,}", " ", s).strip()
