"""
app.py — Flask server for the audio collection web app + n8n API endpoints.

Routes:
  GET  /                    → Submission form (record or upload)
  POST /submit              → Handle audio submission
  GET  /submissions         → List all submissions with play buttons
  GET  /audio/<filename>    → Serve audio files
  GET  /api/untagged-skills → n8n: get persons with untagged skills
  POST /api/tag-skills      → n8n: write skill categories back to DB
"""

import json
import os
import sqlite3
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from flask import (
    Flask, jsonify, redirect, render_template,
    request, send_from_directory, url_for
)

# ─── Config ───────────────────────────────────────────────────────────────────
BASE_DIR     = Path(__file__).parent.parent
DB_PATH      = BASE_DIR / "db" / "recruit.db"
UPLOAD_DIR   = Path(__file__).parent / "audio_uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

ALLOWED_EXTENSIONS = {"wav", "mp3", "ogg", "webm", "m4a", "flac", "opus"}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024  # 50 MB


# ─── DB helpers ───────────────────────────────────────────────────────────────
def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_phone(raw: str) -> str:
    import re
    if not raw:
        return ""
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    return digits if len(digits) == 10 else raw


# ─── Audio analysis ───────────────────────────────────────────────────────────
def analyze_audio(file_path: Path) -> dict:
    """
    Extract audio metadata using ffprobe + pydub.
    Returns: duration_sec, sample_rate_khz, bitrate_kbps, loudness_dbfs, noise_estimate
    """
    result = {
        "duration_sec": None,
        "sample_rate_khz": None,
        "bitrate_kbps": None,
        "loudness_dbfs": None,
        "noise_estimate": "unknown",
    }

    # ── ffprobe for duration, sample_rate, bitrate ────────────────────────────
    try:
        probe_cmd = [
            "ffprobe", "-v", "quiet",
            "-print_format", "json",
            "-show_streams", "-show_format",
            str(file_path)
        ]
        probe_out = subprocess.run(probe_cmd, capture_output=True, text=True, timeout=30)
        if probe_out.returncode == 0:
            probe_data = json.loads(probe_out.stdout)

            # Duration (from format or stream)
            fmt = probe_data.get("format", {})
            duration = float(fmt.get("duration", 0) or 0)
            result["duration_sec"] = round(duration, 3)

            # Bitrate
            bitrate = float(fmt.get("bit_rate", 0) or 0)
            if bitrate > 0:
                result["bitrate_kbps"] = round(bitrate / 1000, 1)

            # Sample rate from first audio stream
            for stream in probe_data.get("streams", []):
                if stream.get("codec_type") == "audio":
                    sr = int(stream.get("sample_rate", 0) or 0)
                    if sr > 0:
                        result["sample_rate_khz"] = round(sr / 1000, 2)
                    # Also try bitrate from stream if not in format
                    if not result["bitrate_kbps"]:
                        sb = float(stream.get("bit_rate", 0) or 0)
                        if sb > 0:
                            result["bitrate_kbps"] = round(sb / 1000, 1)
                    break
    except Exception as e:
        print(f"[ffprobe error] {e}")

    # ── ffmpeg for loudness and fallback duration ────────────────────────────
    # pydub is skipped because audioop is removed in Python 3.13+
    try:
        vol_cmd = [
            "ffmpeg", "-i", str(file_path),
            "-af", "volumedetect", "-f", "null", "-"
        ]
        vol_out = subprocess.run(vol_cmd, capture_output=True, text=True, timeout=30)
        import re
        m = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", vol_out.stderr)
        if m:
            result["loudness_dbfs"] = float(m.group(1))
            
        # Extract duration if ffprobe missed it (common for webm)
        if not result["duration_sec"]:
            m_time = re.search(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", vol_out.stderr)
            if m_time:
                h, m, s = m_time.groups()
                result["duration_sec"] = round(int(h) * 3600 + int(m) * 60 + float(s), 3)
    except Exception as e2:
        print(f"[ffmpeg error] {e2}")

    # ── Noise estimate heuristic ───────────────────────────────────────────────
    loudness = result["loudness_dbfs"]
    bitrate  = result["bitrate_kbps"]
    if loudness is not None:
        if loudness > -15:
            result["noise_estimate"] = "noisy"
        elif loudness > -35:
            result["noise_estimate"] = "moderate"
        else:
            result["noise_estimate"] = "quiet/clean"

    return result


def find_person_by_phone(conn: sqlite3.Connection, phone: str) -> int | None:
    """Try to link submission to an existing person in the DB."""
    norm = normalize_phone(phone)
    if norm:
        row = conn.execute("SELECT id FROM persons WHERE phone=?", (norm,)).fetchone()
        if row:
            return row["id"]
    return None


# ─── Routes ───────────────────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/submit", methods=["POST"])
def submit():
    name  = request.form.get("name", "").strip()
    phone = request.form.get("phone", "").strip()

    if not name:
        return "Name is required", 400

    # Handle both recorded blob and uploaded file
    audio_file = request.files.get("audio_file") or request.files.get("recorded_audio")
    if not audio_file or audio_file.filename == "":
        return "No audio provided", 400

    # Determine extension
    original_ext = Path(audio_file.filename).suffix.lower().lstrip(".")
    if not original_ext:
        # Recorded blobs are often webm
        content_type = audio_file.content_type or ""
        if "webm" in content_type:
            original_ext = "webm"
        elif "ogg" in content_type:
            original_ext = "ogg"
        elif "wav" in content_type:
            original_ext = "wav"
        else:
            original_ext = "webm"

    if original_ext not in ALLOWED_EXTENSIONS:
        return f"Unsupported audio format: {original_ext}", 400

    # Save with timestamped filename
    ts        = datetime.now().strftime("%Y%m%d_%H%M%S")
    safe_name = "".join(c if c.isalnum() else "_" for c in name)
    filename  = f"{safe_name}_{ts}.{original_ext}"
    file_path = UPLOAD_DIR / filename
    audio_file.save(str(file_path))

    # Analyze audio
    meta = analyze_audio(file_path)

    # Save to DB
    conn = get_db()
    person_id = find_person_by_phone(conn, phone)
    conn.execute("""
        INSERT INTO audio_submissions
          (person_id, submitter_name, phone, filename, file_path,
           duration_sec, sample_rate_khz, bitrate_kbps, loudness_dbfs,
           noise_estimate, submitted_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)
    """, (
        person_id, name, normalize_phone(phone), filename, str(file_path),
        meta["duration_sec"], meta["sample_rate_khz"],
        meta["bitrate_kbps"], meta["loudness_dbfs"],
        meta["noise_estimate"], now_iso(),
    ))
    conn.commit()
    conn.close()

    return redirect(url_for("submissions"))


@app.route("/submissions")
def submissions():
    conn = get_db()
    rows = conn.execute("""
        SELECT s.*, p.full_name as matched_name
        FROM audio_submissions s
        LEFT JOIN persons p ON s.person_id = p.id
        ORDER BY s.submitted_at DESC
    """).fetchall()
    conn.close()
    return render_template("submissions.html", submissions=[dict(r) for r in rows])


@app.route("/delete-submissions", methods=["POST"])
def delete_submissions():
    submission_ids = request.form.getlist("submission_ids")
    if not submission_ids:
        return redirect(url_for("submissions"))

    conn = get_db()
    # Fetch file paths before deleting
    placeholders = ",".join("?" for _ in submission_ids)
    rows = conn.execute(f"SELECT file_path FROM audio_submissions WHERE id IN ({placeholders})", submission_ids).fetchall()
    
    # Delete from DB
    conn.execute(f"DELETE FROM audio_submissions WHERE id IN ({placeholders})", submission_ids)
    conn.commit()
    conn.close()

    # Delete files from disk
    for row in rows:
        path = Path(row["file_path"])
        if path.exists():
            try:
                path.unlink()
            except Exception as e:
                print(f"[Delete error] {e}")

    return redirect(url_for("submissions"))


@app.route("/audio/<filename>")
def serve_audio(filename):
    return send_from_directory(str(UPLOAD_DIR), filename)


# ─── n8n API Endpoints ────────────────────────────────────────────────────────

@app.route("/api/untagged-skills")
def api_untagged_skills():
    """
    Returns persons who have at least one skill without a category assigned.
    n8n polls this and sends each to the LLM for classification.
    """
    conn = get_db()
    rows = conn.execute("""
        SELECT p.id, p.full_name, p.email,
               GROUP_CONCAT(s.skill, ', ') as skills,
               COUNT(s.id) as skill_count
        FROM persons p
        JOIN skills s ON s.person_id = p.id
        WHERE s.skill_category IS NULL
        GROUP BY p.id
        LIMIT 50
    """).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/tag-skills", methods=["POST"])
def api_tag_skills():
    """
    Receives LLM-generated skill categories from n8n and writes them to DB.
    Expected JSON body: { "person_id": 1, "category": "automation-heavy" }
    Or batch: [{ "person_id": 1, "category": "automation-heavy" }, ...]
    """
    data = request.get_json(force=True)
    if isinstance(data, dict):
        data = [data]

    if not data:
        return jsonify({"error": "No data"}), 400

    conn = get_db()
    updated = 0
    for item in data:
        person_id = item.get("person_id")
        category  = item.get("category", "").strip()
        if person_id and category:
            conn.execute("""
                UPDATE skills SET skill_category = ?
                WHERE person_id = ? AND skill_category IS NULL
            """, (category, person_id))
            updated += conn.execute("SELECT changes()").fetchone()[0]
    conn.commit()
    conn.close()
    return jsonify({"tagged": updated})


@app.route("/api/persons")
def api_persons():
    """List all persons — useful for inspecting the merged DB."""
    conn = get_db()
    rows = conn.execute("""
        SELECT p.*,
               GROUP_CONCAT(DISTINCT s.skill) as all_skills,
               GROUP_CONCAT(DISTINCT s.skill_category) as categories
        FROM persons p
        LEFT JOIN skills s ON s.person_id = p.id
        GROUP BY p.id
        ORDER BY p.full_name
    """).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


if __name__ == "__main__":
    app.run(debug=True, port=5050)
