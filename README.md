# ConsultBae — AI Automation Take-Home Assignment

A complete data merge pipeline, LLM automation flow, and browser-based audio collection app built on top of 3 messy CSV datasets.

---

## Project Structure

```
Recruit/
├── data/                          # Source CSVs (3 files)
├── db/recruit.db                  # SQLite database (auto-created)
├── ingestion/
│   ├── merge.py                   # Task 1 — main pipeline runner
│   ├── clean.py                   # Field normalization helpers
│   └── dedup.py                   # Fuzzy deduplication logic
├── automation/
│   └── n8n_flow.json              # Task 2 — importable n8n workflow
├── audio_app/s
│   ├── app.py                     # Task 3 — Flask server
│   ├── templates/
│   │   ├── index.html             # Submission form (record/upload)
│   │   └── submissions.html       # Listings with play buttons
│   ├── static/
│   │   ├── recorder.js            # MediaRecorder API logic
│   │   └── style.css              # Dark glassmorphism UI
│   └── audio_uploads/             # Stored audio files
├── reports/
│   ├── data_issues.md             # Task 4 — data quality report
│   └── issues_log.json            # Machine-readable issues log
└── requirements.txt
```

---

## Quick Start

### 1. Install dependencies
```bash
pip3 install -r requirements.txt
```

### 2. Run the ingestion pipeline (Task 1)
```bash
python3 ingestion/merge.py
```
This reads all 3 CSVs, normalizes fields, deduplicates, and writes to `db/recruit.db`.

**Results**: 54 unique persons, 29 cross-source merges, 138 data issues logged.

### 3. Start the Flask app (Task 3)
```bash
python3 audio_app/app.py
```
Open http://localhost:5050

### 4. Import n8n flow (Task 2)
1. Start n8n: `docker run -it --rm -p 5678:5678 -v ~/.n8n:/home/node/.n8n docker.n8n.io/n8nio/n8n`
2. Open http://localhost:5678
3. **Import** → paste `automation/n8n_flow.json`
4. Add your Google Gemini API key as a credential:
   - In n8n go to **Credentials → Create New → Google Gemini (PaLM) API**
   - Paste your key from [aistudio.google.com/apikey](https://aistudio.google.com/apikey)
5. Make sure Flask app is running on port 5050
6. Click **Execute Workflow**

---

## Task 1 — Database Design

**Schema**: `persons`, `skills`, `raw_records`, `audio_submissions`

**Deduplication cascade**:
1. Email match (exact, lowercased) → highest confidence
2. Phone match (normalized 10-digit) → high confidence
3. Fuzzy name + city (rapidfuzz ≥ 88) → medium confidence

**Key decisions**:
- `raw_records` table keeps every original row for full audit trail
- `source_files` JSON array on each person tracks which CSVs they appeared in
- Skills unioned across sources with `UNIQUE(person_id, skill)` constraint

---

## Task 2 — n8n LLM Automation

**Flow**: Manual trigger → Fetch untagged persons from `/api/untagged-skills` → Split into batches of 5 → Google Gemini classifies skills → Parse JSON response → POST to `/api/tag-skills` → Write categories to DB → Log summary.

**Categories**: `automation-heavy`, `web-dev`, `data`, `ai-ml`, `devops`, `fullstack`, `scraping`, `other`

**LLM**: Google Gemini 2.0 Flash (`models/gemini-2.0-flash`) via **Google Gemini (PaLM) API** credentials in n8n

**n8n API endpoints** (served by Flask):
- `GET /api/untagged-skills` — returns persons with untagged skills
- `POST /api/tag-skills` — accepts `{person_id, category}`, updates DB

---

## Task 3 — Audio Collection App

**Submit page** (`/`):
- Name + phone number inputs
- Tab 1: Record directly in browser (MediaRecorder API + live waveform visualizer)
- Tab 2: Upload audio file (drag & drop or browse)
- Supports: WAV, MP3, OGG, WebM, M4A, FLAC, OPUS

**Submissions page** (`/submissions`):
- Sortable table of all submissions
- Per-row: duration, sample rate (kHz), bitrate (kbps), loudness (dBFS), quality badge
- ▶ play button with audio player per row
- DB match indicator (links submission to existing person by phone)

**Audio analysis** (automatic on every submission):
- `ffprobe` → duration, sample rate, bitrate
- `pydub` → loudness in dBFS (RMS)
- Noise heuristic: `> -15 dBFS` = noisy, `-15 to -35` = moderate, `< -35` = quiet/clean

**Requirement**: `ffmpeg` must be installed. On Mac: `brew install ffmpeg`

---

## Task 4 — Data Issues Report

See [`reports/data_issues.md`](reports/data_issues.md) for the full report covering 20 issue types and 138 individual instances.

**Highlights**:
- 5 different phone number formats → normalized to 10-digit
- CTC column mixes absolute rupees and lakhs with no unit indicator
- 7 different date formats in Source 1
- Shifted CSV row (skills in email column) in Source 2
- Duplicate header row mid-file in Source 3
- Verified boolean column has 5 variants (`Y`, `yes`, `Yes`, `N`, `No`)

---

## DB Quick Check

```bash
# Unique persons
sqlite3 db/recruit.db "SELECT COUNT(*) FROM persons;"

# Cross-source merges
sqlite3 db/recruit.db "SELECT json_array_length(source_files) as sources, COUNT(*) FROM persons GROUP BY sources;"

# Skill categories (after running n8n)
sqlite3 db/recruit.db "SELECT skill_category, COUNT(*) FROM skills GROUP BY skill_category ORDER BY COUNT(*) DESC;"
```
