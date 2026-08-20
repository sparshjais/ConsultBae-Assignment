"""
clean.py — Field normalization helpers for the merge pipeline.
Handles all the messy data found in the 3 source CSVs.
"""

import re
import phonenumbers
from datetime import datetime

# ─── City normalization map ───────────────────────────────────────────────────
CITY_MAP = {
    "gurgaon": "Gurugram",
    "gurugram": "Gurugram",
    "bangalore": "Bengaluru",
    "bengaluru": "Bengaluru",
    "noida": "Noida",
    "pune": "Pune",
    "delhi": "Delhi",
    "new delhi": "New Delhi",
    "delhi ncr": "Delhi NCR",
    "delhi ncr": "Delhi NCR",
}


def normalize_name(name: str) -> str:
    """Title-case a name, strip extra whitespace."""
    if not name or str(name).strip() in ("", "nan"):
        return ""
    return " ".join(str(name).strip().split()).title()


def normalize_email(email: str) -> str:
    """Lowercase and strip whitespace from email."""
    if not email or str(email).strip() in ("", "nan"):
        return ""
    cleaned = str(email).strip().lower()
    # Basic validity check — must contain @ and a dot after it
    if "@" not in cleaned or "." not in cleaned.split("@")[-1]:
        return ""
    return cleaned


def normalize_phone(raw: str) -> str:
    """
    Normalize Indian mobile numbers to a consistent 10-digit string.
    Handles: +91XXXXXXXXXX, 91XXXXXXXXXX, 09XXXXXXXXX, XXXXXXXXXX
    Returns empty string if not parseable.
    """
    if not raw or str(raw).strip() in ("", "nan"):
        return ""
    raw = str(raw).strip()
    # Remove all non-digit characters
    digits_only = re.sub(r"\D", "", raw)
    # Handle 12-digit with country code 91
    if len(digits_only) == 12 and digits_only.startswith("91"):
        digits_only = digits_only[2:]
    # Handle 11-digit with leading 0
    if len(digits_only) == 11 and digits_only.startswith("0"):
        digits_only = digits_only[1:]
    # Valid Indian mobile: 10 digits starting with 6-9
    if len(digits_only) == 10 and digits_only[0] in "6789":
        return digits_only
    return ""


def normalize_city(city: str) -> str:
    """Map all city variants to a canonical form."""
    if not city or str(city).strip() in ("", "nan"):
        return ""
    key = str(city).strip().lower()
    return CITY_MAP.get(key, str(city).strip().title())


def normalize_date(raw: str) -> str:
    """
    Parse many date formats → ISO 8601 YYYY-MM-DD.
    Formats seen in source1: 24-07-2026, 2026-08-08, 01-08-2026,
    7 Jul 2026, 07/13/2026, 19 Jul 2026, 08/19/2026
    """
    if not raw or str(raw).strip() in ("", "nan"):
        return ""
    raw = str(raw).strip()
    formats = [
        "%d-%m-%Y",   # 24-07-2026
        "%Y-%m-%d",   # 2026-08-08
        "%d/%m/%Y",   # 01/08/2026
        "%m/%d/%Y",   # 07/13/2026 (US format — ambiguous, try after dd/mm)
        "%d %b %Y",   # 7 Jul 2026
        "%d %B %Y",   # 7 July 2026
    ]
    for fmt in formats:
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return raw  # Return as-is if unparseable


def normalize_ctc(raw) -> tuple[float | None, str]:
    """
    Normalize CTC to (value_in_rupees, unit_label).
    Heuristic: if value < 100, treat as lakhs (×100000).
    Returns (None, '') if unparseable.
    """
    if raw is None or str(raw).strip() in ("", "nan"):
        return None, ""
    try:
        val = float(str(raw).strip())
        if val < 100:
            # Likely in lakhs
            return round(val * 100_000), "lakhs"
        else:
            return int(val), "absolute"
    except (ValueError, TypeError):
        return None, ""


def normalize_status(raw: str) -> str:
    """Normalize gig worker status to Active/Inactive/Paused."""
    if not raw or str(raw).strip() in ("", "nan"):
        return ""
    mapping = {
        "active": "Active",
        "inactive": "Inactive",
        "paused": "Paused",
    }
    return mapping.get(str(raw).strip().lower(), str(raw).strip().title())


def normalize_verified(raw: str) -> bool | None:
    """Normalize Verified column: Y/yes/Yes → True, N/No/no → False."""
    if not raw or str(raw).strip() in ("", "nan"):
        return None
    val = str(raw).strip().lower()
    if val in ("y", "yes", "true", "1"):
        return True
    if val in ("n", "no", "false", "0"):
        return False
    return None


def parse_skills(raw: str) -> list[str]:
    """Split comma-separated skills, strip whitespace, lowercase."""
    if not raw or str(raw).strip() in ("", "nan"):
        return []
    return [s.strip().lower() for s in str(raw).split(",") if s.strip()]


def normalize_rate(raw: str) -> tuple[float | None, str]:
    """
    Parse rate strings like '1415/hr', '28k/month', '72k/month'.
    Returns (numeric_value, unit) or (None, '').
    """
    if not raw or str(raw).strip() in ("", "nan"):
        return None, ""
    raw = str(raw).strip().lower()
    m = re.match(r"(\d+(?:\.\d+)?)(k?)\s*/\s*(hr|month)", raw)
    if m:
        val = float(m.group(1))
        if m.group(2) == "k":
            val *= 1000
        unit = m.group(3)
        return val, unit
    return None, ""
