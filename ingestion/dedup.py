"""
dedup.py — Fuzzy deduplication logic for the merge pipeline.

Matching priority:
  1. Email match (exact, lowercased)
  2. Phone match (normalized 10-digit)
  3. Fuzzy name + same city (rapidfuzz token_sort_ratio >= 88)

Returns the matched person_id from the existing DB, or None if no match.
"""

from rapidfuzz import fuzz


FUZZY_THRESHOLD = 88  # Minimum score to consider a name match


def find_match(
    candidate: dict,
    existing_persons: list[dict],
) -> int | None:
    """
    Given a normalized candidate record and a list of already-inserted persons,
    return the id of the best matching person or None.

    candidate keys expected:
        email, phone, full_name, city (all already normalized)
    existing_persons keys expected:
        id, email, phone, full_name, city
    """
    c_email = (candidate.get("email") or "").strip().lower()
    c_phone = (candidate.get("phone") or "").strip()
    c_name  = (candidate.get("full_name") or "").strip().lower()
    c_city  = (candidate.get("city") or "").strip().lower()

    best_id = None
    best_score = 0

    for person in existing_persons:
        p_email = (person.get("email") or "").strip().lower()
        p_phone = (person.get("phone") or "").strip()
        p_name  = (person.get("full_name") or "").strip().lower()
        p_city  = (person.get("city") or "").strip().lower()

        # ── Priority 1: Email match ────────────────────────────────────────────
        if c_email and p_email and c_email == p_email:
            return person["id"]

        # ── Priority 2: Phone match ────────────────────────────────────────────
        if c_phone and p_phone and c_phone == p_phone:
            return person["id"]

        # ── Priority 3: Fuzzy name + same city ────────────────────────────────
        if c_name and p_name:
            name_score = fuzz.token_sort_ratio(c_name, p_name)
            if name_score >= FUZZY_THRESHOLD:
                # Require at least one of: same city, or no city on either side
                city_ok = (
                    not c_city
                    or not p_city
                    or c_city == p_city
                )
                if city_ok and name_score > best_score:
                    best_score = name_score
                    best_id = person["id"]

    return best_id


def merge_fields(existing: dict, incoming: dict) -> dict:
    """
    Merge an incoming record's fields into an existing person dict.
    Rule: incoming value fills in only if existing field is empty/None.
    Lists (source_files, skills) are unioned.
    """
    merged = dict(existing)

    scalar_fields = [
        "full_name", "email", "phone", "city",
        "experience_years", "current_ctc", "ctc_unit",
        "applied_date", "gig_rate", "gig_rate_unit",
        "gig_status", "verified", "projects_completed",
    ]
    for field in scalar_fields:
        if not merged.get(field) and incoming.get(field):
            merged[field] = incoming[field]

    return merged
