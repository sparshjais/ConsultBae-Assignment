"""
merge.py — Main ingestion pipeline.

Reads all 3 CSVs, normalizes fields, deduplicates, and writes to SQLite.
Run with: python ingestion/merge.py
"""

import csv
import json
import re
import sqlite3
import sys
import os
from datetime import datetime, timezone
from pathlib import Path

# Allow imports from the ingestion package itself
sys.path.insert(0, str(Path(__file__).parent))

from clean import (
    normalize_name, normalize_email, normalize_phone,
    normalize_city, normalize_date, normalize_ctc,
    normalize_status, normalize_verified, parse_skills,
    normalize_rate,
)
from dedup import find_match, merge_fields

# ─── Paths ────────────────────────────────────────────────────────────────────
BASE_DIR   = Path(__file__).parent.parent
DATA_DIR   = BASE_DIR / "data"
DB_PATH    = BASE_DIR / "db" / "recruit.db"

SOURCE1    = DATA_DIR / "source1_naukri_applicants.csv"
SOURCE2    = DATA_DIR / "source2_gig_workers.csv"
SOURCE3    = DATA_DIR / "source3_cbnexus_contacts.csv"

# ─── Issues log (for Task 4 report) ───────────────────────────────────────────
issues_log: list[dict] = []

def log_issue(source: str, row_num: int, issue_type: str, detail: str, action: str):
    issues_log.append({
        "source": source,
        "row": row_num,
        "issue_type": issue_type,
        "detail": detail,
        "action": action,
    })
    print(f"  [ISSUE] {source} row {row_num}: {issue_type} — {detail}")


# ─── DB setup ─────────────────────────────────────────────────────────────────
def init_db(conn: sqlite3.Connection):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS persons (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name           TEXT NOT NULL,
            email               TEXT,
            phone               TEXT,
            city                TEXT,
            experience_years    REAL,
            current_ctc         INTEGER,
            ctc_unit            TEXT,
            applied_date        TEXT,
            gig_rate            REAL,
            gig_rate_unit       TEXT,
            gig_status          TEXT,
            verified            INTEGER,
            projects_completed  INTEGER,
            source_files        TEXT    DEFAULT '[]',
            created_at          TEXT,
            updated_at          TEXT
        );

        CREATE TABLE IF NOT EXISTS skills (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            person_id       INTEGER NOT NULL REFERENCES persons(id),
            skill           TEXT NOT NULL,
            skill_category  TEXT DEFAULT NULL,
            source          TEXT,
            UNIQUE(person_id, skill)
        );

        CREATE TABLE IF NOT EXISTS raw_records (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            person_id   INTEGER REFERENCES persons(id),
            source_file TEXT NOT NULL,
            raw_json    TEXT NOT NULL,
            ingested_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audio_submissions (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            person_id       INTEGER REFERENCES persons(id),
            submitter_name  TEXT NOT NULL,
            phone           TEXT,
            filename        TEXT NOT NULL,
            file_path       TEXT NOT NULL,
            duration_sec    REAL,
            sample_rate_khz REAL,
            bitrate_kbps    REAL,
            loudness_dbfs   REAL,
            noise_estimate  TEXT,
            submitted_at    TEXT NOT NULL
        );
    """)
    conn.commit()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def upsert_person(conn: sqlite3.Connection, record: dict, existing_persons: list[dict]) -> tuple[int, bool]:
    """
    Find or create a person. Returns (person_id, was_created).
    Updates existing_persons in-place for subsequent lookups.
    """
    person_id = find_match(record, existing_persons)

    if person_id is None:
        # Insert new person
        cur = conn.execute("""
            INSERT INTO persons
              (full_name, email, phone, city,
               experience_years, current_ctc, ctc_unit,
               applied_date, gig_rate, gig_rate_unit,
               gig_status, verified, projects_completed,
               source_files, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (
            record.get("full_name") or "",
            record.get("email") or None,
            record.get("phone") or None,
            record.get("city") or None,
            record.get("experience_years"),
            record.get("current_ctc"),
            record.get("ctc_unit") or None,
            record.get("applied_date") or None,
            record.get("gig_rate"),
            record.get("gig_rate_unit") or None,
            record.get("gig_status") or None,
            record.get("verified"),
            record.get("projects_completed"),
            json.dumps(record.get("source_files", [])),
            now_iso(), now_iso(),
        ))
        pid = cur.lastrowid
        # Add to in-memory cache for subsequent lookups
        existing_persons.append({**record, "id": pid})
        return pid, True
    else:
        # Merge fields into existing record
        existing = next(p for p in existing_persons if p["id"] == person_id)
        merged = merge_fields(existing, record)

        # Union source_files
        existing_sources = json.loads(
            conn.execute("SELECT source_files FROM persons WHERE id=?", (person_id,)).fetchone()[0] or "[]"
        )
        new_sources = list(set(existing_sources + record.get("source_files", [])))

        conn.execute("""
            UPDATE persons SET
              full_name=?, email=?, phone=?, city=?,
              experience_years=?, current_ctc=?, ctc_unit=?,
              applied_date=?, gig_rate=?, gig_rate_unit=?,
              gig_status=?, verified=?, projects_completed=?,
              source_files=?, updated_at=?
            WHERE id=?
        """, (
            merged.get("full_name") or existing["full_name"],
            merged.get("email") or existing.get("email"),
            merged.get("phone") or existing.get("phone"),
            merged.get("city") or existing.get("city"),
            merged.get("experience_years") or existing.get("experience_years"),
            merged.get("current_ctc") or existing.get("current_ctc"),
            merged.get("ctc_unit") or existing.get("ctc_unit"),
            merged.get("applied_date") or existing.get("applied_date"),
            merged.get("gig_rate") or existing.get("gig_rate"),
            merged.get("gig_rate_unit") or existing.get("gig_rate_unit"),
            merged.get("gig_status") or existing.get("gig_status"),
            merged.get("verified") if merged.get("verified") is not None else existing.get("verified"),
            merged.get("projects_completed") or existing.get("projects_completed"),
            json.dumps(new_sources),
            now_iso(),
            person_id,
        ))
        # Update cache
        existing.update(merged)
        existing["source_files"] = new_sources
        return person_id, False


def upsert_skills(conn: sqlite3.Connection, person_id: int, skills: list[str], source: str):
    for skill in skills:
        conn.execute("""
            INSERT OR IGNORE INTO skills (person_id, skill, source)
            VALUES (?, ?, ?)
        """, (person_id, skill, source))


def save_raw(conn: sqlite3.Connection, person_id: int | None, source_file: str, raw_row: dict):
    conn.execute("""
        INSERT INTO raw_records (person_id, source_file, raw_json, ingested_at)
        VALUES (?, ?, ?, ?)
    """, (person_id, source_file, json.dumps(raw_row, ensure_ascii=False), now_iso()))


# ─── Source 1: naukri_applicants ──────────────────────────────────────────────
def ingest_source1(conn: sqlite3.Connection, existing_persons: list[dict]):
    SOURCE_NAME = "source1_naukri_applicants"
    print(f"\n=== Ingesting {SOURCE_NAME} ===")
    inserted = merged = skipped = 0

    # Track emails seen in this file to detect within-file duplicates
    seen_emails_in_file: dict[str, int] = {}
    seen_phones_in_file: dict[str, int] = {}

    with open(SOURCE1, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row_num, raw in enumerate(reader, start=2):
            raw_name  = raw.get("Full Name", "").strip()
            raw_email = raw.get("Email", "").strip()
            raw_phone = raw.get("Phone", "").strip()
            raw_city  = raw.get("City", "").strip()
            raw_exp   = raw.get("Experience (Years)", "").strip()
            raw_ctc   = raw.get("Current CTC", "").strip()
            raw_date  = raw.get("Applied Date", "").strip()
            raw_skills= raw.get("Skills", "").strip()

            # ── Blank row check ────────────────────────────────────────────────
            if not raw_name and not raw_email:
                log_issue(SOURCE_NAME, row_num, "BLANK_ROW", "All key fields empty", "Skipped")
                skipped += 1
                continue

            # ── Normalize ──────────────────────────────────────────────────────
            name  = normalize_name(raw_name)
            email = normalize_email(raw_email)
            phone = normalize_phone(raw_phone)
            city  = normalize_city(raw_city)
            date  = normalize_date(raw_date)
            ctc_val, ctc_unit = normalize_ctc(raw_ctc)

            # ── CTC sanity check ───────────────────────────────────────────────
            if raw_ctc and ctc_val is None:
                log_issue(SOURCE_NAME, row_num, "INVALID_CTC",
                          f"Cannot parse CTC '{raw_ctc}' for {name}", "Stored as NULL")
            elif ctc_unit == "lakhs":
                log_issue(SOURCE_NAME, row_num, "CTC_UNIT_AMBIGUOUS",
                          f"CTC '{raw_ctc}' interpreted as {ctc_val/100000:.1f} lakhs for {name}",
                          "Converted to absolute rupees")

            # ── Date normalization check ───────────────────────────────────────
            if raw_date and not date.startswith("20"):
                log_issue(SOURCE_NAME, row_num, "DATE_FORMAT",
                          f"Unparseable date '{raw_date}' for {name}", "Stored as-is")

            # ── Email validity ─────────────────────────────────────────────────
            if raw_email and not email:
                log_issue(SOURCE_NAME, row_num, "INVALID_EMAIL",
                          f"Malformed email '{raw_email}' for {name}", "Stored as NULL")

            # ── Phone validity ─────────────────────────────────────────────────
            if raw_phone and not phone:
                log_issue(SOURCE_NAME, row_num, "INVALID_PHONE",
                          f"Unparseable phone '{raw_phone}' for {name}", "Stored as NULL")
            elif raw_phone and phone:
                if not raw_phone.replace("+91","").replace("-","").strip().startswith(phone[1:] if len(phone)>1 else phone):
                    log_issue(SOURCE_NAME, row_num, "PHONE_FORMAT",
                              f"Phone '{raw_phone}' normalized to '{phone}'", "Normalized")

            # ── Within-file duplicate detection ───────────────────────────────
            if email and email in seen_emails_in_file:
                log_issue(SOURCE_NAME, row_num, "DUPLICATE_EMAIL_IN_FILE",
                          f"Email '{email}' already seen at row {seen_emails_in_file[email]} ({name})",
                          "Will merge into existing person record")
            elif email:
                seen_emails_in_file[email] = row_num

            if phone and phone in seen_phones_in_file:
                log_issue(SOURCE_NAME, row_num, "DUPLICATE_PHONE_IN_FILE",
                          f"Phone '{phone}' already seen at row {seen_phones_in_file[phone]} ({name})",
                          "Will merge — same person with different email variant")
            elif phone:
                seen_phones_in_file[phone] = row_num

            try:
                exp = float(raw_exp) if raw_exp else None
            except ValueError:
                exp = None

            record = {
                "full_name": name,
                "email": email,
                "phone": phone,
                "city": city,
                "experience_years": exp,
                "current_ctc": ctc_val,
                "ctc_unit": ctc_unit,
                "applied_date": date,
                "source_files": [SOURCE_NAME],
            }

            pid, created = upsert_person(conn, record, existing_persons)
            save_raw(conn, pid, SOURCE_NAME, dict(raw))
            upsert_skills(conn, pid, parse_skills(raw_skills), SOURCE_NAME)

            if created:
                inserted += 1
            else:
                merged += 1

    conn.commit()
    print(f"  → Inserted: {inserted}, Merged: {merged}, Skipped: {skipped}")
    return inserted, merged


# ─── Source 2: gig_workers ────────────────────────────────────────────────────
def ingest_source2(conn: sqlite3.Connection, existing_persons: list[dict]):
    SOURCE_NAME = "source2_gig_workers"
    print(f"\n=== Ingesting {SOURCE_NAME} ===")
    inserted = merged = skipped = 0

    with open(SOURCE2, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row_num, raw in enumerate(reader, start=2):
            raw_email  = raw.get("email_id", "").strip()
            raw_name   = raw.get("worker_name", "").strip()
            raw_rate   = raw.get("rate", "").strip()
            raw_loc    = raw.get("location", "").strip()
            raw_status = raw.get("status", "").strip()
            raw_skills = raw.get("skill_tags", "").strip()

            # ── Blank row ──────────────────────────────────────────────────────
            if not raw_email and not raw_name:
                log_issue(SOURCE_NAME, row_num, "BLANK_ROW",
                          "Completely empty row", "Skipped")
                skipped += 1
                continue

            # ── Shifted column detection ───────────────────────────────────────
            # Known bad row: skills ended up in email_id column
            if raw_email and "," in raw_email and "@" not in raw_email:
                log_issue(SOURCE_NAME, row_num, "SHIFTED_COLUMNS",
                          f"email_id field contains skills data: '{raw_email[:50]}'",
                          "Row identified as column-shifted duplicate of Isha Chopra — skipped")
                skipped += 1
                save_raw(conn, None, SOURCE_NAME, dict(raw))
                continue

            email  = normalize_email(raw_email)
            name   = normalize_name(raw_name)
            city   = normalize_city(raw_loc)
            status = normalize_status(raw_status)
            rate_val, rate_unit = normalize_rate(raw_rate)

            # ── Email case normalization ───────────────────────────────────────
            if raw_email and raw_email != raw_email.lower():
                log_issue(SOURCE_NAME, row_num, "EMAIL_UPPERCASE",
                          f"Email '{raw_email}' was uppercased", "Lowercased")

            # ── Status normalization ───────────────────────────────────────────
            if raw_status and raw_status not in ("Active", "Inactive", "Paused"):
                log_issue(SOURCE_NAME, row_num, "STATUS_INCONSISTENT",
                          f"Status '{raw_status}' for {name}", f"Normalized to '{status}'")

            # ── Rate format ────────────────────────────────────────────────────
            if raw_rate and rate_val is None:
                log_issue(SOURCE_NAME, row_num, "RATE_UNPARSEABLE",
                          f"Rate '{raw_rate}' for {name}", "Stored as NULL")

            record = {
                "full_name": name,
                "email": email,
                "city": city,
                "gig_rate": rate_val,
                "gig_rate_unit": rate_unit,
                "gig_status": status,
                "source_files": [SOURCE_NAME],
            }

            pid, created = upsert_person(conn, record, existing_persons)
            save_raw(conn, pid, SOURCE_NAME, dict(raw))
            upsert_skills(conn, pid, parse_skills(raw_skills), SOURCE_NAME)

            if created:
                inserted += 1
            else:
                merged += 1

    conn.commit()
    print(f"  → Inserted: {inserted}, Merged: {merged}, Skipped: {skipped}")
    return inserted, merged


# ─── Source 3: cbnexus_contacts ───────────────────────────────────────────────
def ingest_source3(conn: sqlite3.Connection, existing_persons: list[dict]):
    SOURCE_NAME = "source3_cbnexus_contacts"
    print(f"\n=== Ingesting {SOURCE_NAME} ===")
    inserted = merged = skipped = 0
    header_cols = {"Name", "Phone Number", "City", "Verified", "Projects Completed"}

    with open(SOURCE3, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row_num, raw in enumerate(reader, start=2):
            raw_name     = raw.get("Name", "").strip()
            raw_phone    = raw.get("Phone Number", "").strip()
            raw_city     = raw.get("City", "").strip()
            raw_verified = raw.get("Verified", "").strip()
            raw_projects = raw.get("Projects Completed", "").strip()

            # ── Duplicate header row ───────────────────────────────────────────
            if raw_name == "Name" and raw_phone == "Phone Number":
                log_issue(SOURCE_NAME, row_num, "DUPLICATE_HEADER",
                          "Header row repeated mid-file", "Skipped")
                skipped += 1
                continue

            # ── Blank row ──────────────────────────────────────────────────────
            if not raw_name and not raw_phone:
                log_issue(SOURCE_NAME, row_num, "BLANK_ROW",
                          "Empty row", "Skipped")
                skipped += 1
                continue

            name     = normalize_name(raw_name)
            phone    = normalize_phone(raw_phone)
            city     = normalize_city(raw_city)
            verified = normalize_verified(raw_verified)

            # ── Name casing ────────────────────────────────────────────────────
            if raw_name and raw_name == raw_name.upper() and len(raw_name) > 1:
                log_issue(SOURCE_NAME, row_num, "NAME_ALL_CAPS",
                          f"Name '{raw_name}' was all-caps", "Title-cased")

            # ── Phone normalization ────────────────────────────────────────────
            if raw_phone and not phone:
                log_issue(SOURCE_NAME, row_num, "INVALID_PHONE",
                          f"Unparseable phone '{raw_phone}' for {name}", "Stored as NULL")
            elif raw_phone and re.sub(r"\D","",raw_phone) != phone:
                log_issue(SOURCE_NAME, row_num, "PHONE_FORMAT",
                          f"Phone '{raw_phone}' normalized to '{phone}'", "Normalized")

            # ── Verified inconsistency ─────────────────────────────────────────
            if raw_verified not in ("Y", "N", ""):
                log_issue(SOURCE_NAME, row_num, "VERIFIED_FORMAT",
                          f"Verified '{raw_verified}' for {name}",
                          f"Normalized to {verified}")

            try:
                projects = int(raw_projects) if raw_projects else None
            except ValueError:
                projects = None

            record = {
                "full_name": name,
                "phone": phone,
                "city": city,
                "verified": int(verified) if verified is not None else None,
                "projects_completed": projects,
                "source_files": [SOURCE_NAME],
            }

            pid, created = upsert_person(conn, record, existing_persons)
            save_raw(conn, pid, SOURCE_NAME, dict(raw))

            if created:
                inserted += 1
            else:
                merged += 1

    conn.commit()
    print(f"  → Inserted: {inserted}, Merged: {merged}, Skipped: {skipped}")
    return inserted, merged


# ─── Main ─────────────────────────────────────────────────────────────────────
def main():
    print("=" * 60)
    print("ConsultBae — Data Merge Pipeline")
    print("=" * 60)

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")

    init_db(conn)

    # In-memory cache of all persons for fast dedup lookups
    existing_persons: list[dict] = []

    # Ingest in order: most data-rich source first
    i1, m1 = ingest_source1(conn, existing_persons)
    i2, m2 = ingest_source2(conn, existing_persons)
    i3, m3 = ingest_source3(conn, existing_persons)

    # ── Final summary ──────────────────────────────────────────────────────────
    total_persons = conn.execute("SELECT COUNT(*) FROM persons").fetchone()[0]
    total_skills  = conn.execute("SELECT COUNT(DISTINCT person_id) FROM skills").fetchone()[0]
    total_raw     = conn.execute("SELECT COUNT(*) FROM raw_records").fetchone()[0]

    print("\n" + "=" * 60)
    print("PIPELINE COMPLETE")
    print("=" * 60)
    print(f"  Total unique persons in DB : {total_persons}")
    print(f"  Persons with skills tagged : {total_skills}")
    print(f"  Raw records stored         : {total_raw}")
    print(f"  Data issues logged         : {len(issues_log)}")

    # Cross-source merge stats
    multi_source = conn.execute("""
        SELECT COUNT(*) FROM persons
        WHERE json_array_length(source_files) > 1
    """).fetchone()[0]
    print(f"  Records merged across CSVs : {multi_source}")

    # Save issues log to JSON for Task 4 report generation
    issues_path = BASE_DIR / "reports" / "issues_log.json"
    issues_path.parent.mkdir(parents=True, exist_ok=True)
    import json as _json
    with open(issues_path, "w") as f:
        _json.dump(issues_log, f, indent=2)
    print(f"\n  Issues log saved → {issues_path}")
    print(f"  Database saved   → {DB_PATH}")

    conn.close()


if __name__ == "__main__":
    main()
