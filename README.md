# MindVault

> **Read deeply. Verify claims. Ask with proof.**

[![Version](https://img.shields.io/badge/Version-v1.0.0-1f3a5f.svg)](CHANGELOG.md)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](pyproject.toml)
[![FastAPI](https://img.shields.io/badge/FastAPI-Backend-009688.svg)](src/backend/main.py)
[![React](https://img.shields.io/badge/React-19-61DAFB.svg)](mindvault-ui/package.json)
[![Tauri](https://img.shields.io/badge/Tauri-v2-FFC131.svg)](mindvault-ui/src-tauri/tauri.conf.json)
[![Tests](https://img.shields.io/badge/Tests-15%20Passing-15803d.svg)](tests/)

MindVault (`v1.0.0`) is a lightweight, local-first desktop and web workspace for reading documents, checking them for internal contradictions and factual consistency against authoritative references, and asking grounded questions with section citations.

---

## Table of Contents

1. [What MindVault Does](#what-mindvault-does)
2. [Tech Stack & Prerequisites](#tech-stack--prerequisites)
3. [Installation](#installation)
4. [API Key Setup (UI & .env)](#api-key-setup-ui--env)
5. [How to Launch](#how-to-launch)
6. [How to Use MindVault (Step-by-Step Guide)](#how-to-use-mindvault-step-by-step-guide)
7. [Known Limitations & Troubleshooting](#known-limitations--troubleshooting)
8. [Project Structure & Tests](#project-structure--tests)
9. [Developer](#developer)

---

## What MindVault Does

- **Document & Note Library (Up to 100 MB):** Streamed uploads for `.pdf` (parsed page-by-page with PyMuPDF), `.txt`, and `.md` files plus unlimited pasted notes with SHA-256 deduplication and SQLite WAL storage (`data/mindvault.db`).
- **Reader & FTS5 Full-Text Search:** Side-by-side full text and numbered page sections with SQLite FTS5 (`porter unicode61` + BM25) keyword search and inline highlighting.
- **Domain-Prioritized Two-Column Fact-Checker:** Detects document domain (`Law & Governance`, `Medicine & Health`, `Engineering & Science`, `General`), queries **PubMed**, **OpenAlex**, **arXiv**, and official `.gov`/`.edu` references concurrently ahead of **Wikipedia** (excluding social media/video domains), separates **Internal & Cross-Document Conflicts** from **External Factual Checks**, supports `100,000`-character multi-window analysis, and exports Markdown reports to `Downloads`.
- **Grounded Document Chat:** Answers scoped to one document or your entire library with collapsible `Sources (N)` citations and clean refusal handling when answers are not in your files.
- **Unlimited BYOK Multi-Provider Routing + Zero-Key Fallback:** Supports **Google Gemini**, **Groq**, and **OpenRouter** (free and paid tiers) with automatic model fallbacks and dead-key cooldowns?plus offline extractive sentence Q&A and deterministic numerical conflict checks when no API key is active.

---

## Tech Stack & Prerequisites

- **Backend:** Python 3.12+, FastAPI, Uvicorn, SQLite (`aiosqlite` + FTS5), PyMuPDF, `httpx`, `python-dotenv`
- **Frontend:** React 19, TypeScript, Vite, Tauri v2 (`src-tauri`)

Required tools on your machine:
- **Python 3.12+**
- **Node.js 20+**
- **Rust** (stable toolchain, required only if launching the Tauri desktop window; optional for browser mode)

---

## Installation

```powershell
# 1. Clone the repository
git clone https://github.com/wani-amaan/MindVault.git
cd MindVault

# 2. Create and activate a Python virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install Python dependencies (and test tools)
pip install -e ".[dev]"

# 4. Install frontend dependencies
cd mindvault-ui
npm ci
cd ..
```

---

## API Key Setup (UI & `.env`)

MindVault uses a **Bring Your Own Key (BYOK)** design. You can supply free-tier or paid-tier keys from any of these three providers (use 1, 2, or all 3?empty boxes are skipped):

| Field in MindVault | Provider | Where to Get a Free Key | Typical Key Prefix |
|---|---|---|---|
| **Google Gemini API Keys** | Google Gemini | [Google AI Studio](https://aistudio.google.com/app/apikey) | `AIza...` |
| **Groq API Keys** | Groq | [Groq Console](https://console.groq.com/keys) | `gsk_...` |
| **OpenRouter API Keys** | OpenRouter | [OpenRouter Keys](https://openrouter.ai/keys) | `sk-or-...` |

### Option A: In-App UI (Recommended for Users & Testers)
1. Open MindVault and click **API Keys** in the bottom-left sidebar (or from the welcome screen).
2. Paste one or multiple keys per field separated by **commas or newlines**. Keys are masked by default (click **Show** to inspect; MindVault also warns if a key prefix looks misplaced).
3. Click **Test Connection** to verify a working key, then click **Save Keys** (stored locally in browser `localStorage`).

### Option B: `.env` File (Recommended for Developers)
1. Copy the blank template:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Open `.env` and paste single or comma-separated keys:
   ```env
   GEMINI_API_KEYS=AIzaKey1,AIzaKey2
   GROQ_API_KEYS=gsk_Key1,gsk_Key2
   OPENROUTER_API_KEYS=sk-or-Key1
   ```
3. Restart the backend (`python -m src.backend.main`); `python-dotenv` loads them automatically.

### How Key Priority, Rotation & Cooldowns Work
- **Priority Order:** UI keys are checked **first**, followed by `.env` keys (duplicates removed), across `Gemini -> Groq -> OpenRouter`.
- **Model Fallback:** If a model endpoint returns `404` or `503`, MindVault automatically steps through active fallback models for that provider.
- **Broken / Rate-Limited Key Handling:** Invalid keys (`401`/`403`) enter a 5-minute cooldown and rate-limited keys (`429`) enter a 60-second cooldown, so subsequent requests jump directly to working keys.
- **Zero-Key Fallback:** If no keys are added or every key fails, MindVault still runs without errors (see below).

---

## How to Launch

**Option 1 - Windows 1-Click Launcher:**
Double-click `start_mindvault.bat` in the project root. It starts the FastAPI backend minimized, opens the Tauri desktop window, and stops the backend automatically when you close the app.

**Option 2 - Manual Two-Terminal Launch:**

Terminal 1 (Backend on `http://127.0.0.1:8765`):
```powershell
.\.venv\Scripts\Activate.ps1
python -m src.backend.main
```

Terminal 2 (Desktop Window or Browser at `http://localhost:1420`):
```powershell
cd mindvault-ui
npm run tauri dev
# Or for browser-only without Rust:
# npm run dev
```

---

## How to Use MindVault (Step-by-Step Guide)

### 1. Welcome Screen & Theme
- MindVault opens on a minimalist welcome screen showing backend readiness (`Engine Ready`) and a **Light / Dark** theme toggle in the top-right corner.
- Click **Open Workspace** to enter the main app (click **MindVault** in the sidebar anytime to return).

### 2. Library & Import
- **Upload Files:** Drag and drop any `.pdf`, `.txt`, or `.md` file (up to **100 MB**) onto the upload area, or click it to browse.
- **Paste Notes:** Enter a title and paste essays, articles, or lecture notes (live character and word counts appear above the box), then click **Save Note**.
- **Manage Library:** Click any stored document to open it in the Reader, or click the trash icon (`Delete? Yes / No`) to remove it cleanly from SQLite and FTS5.

### 3. Reader & Search
- Select any document from the top dropdown to view the **full raw text** (with word count and file type badge) alongside **numbered sections** with page numbers.
- Type keywords into the search bar to run **SQLite FTS5 BM25** search across your library with yellow match highlighting; click **Open** on any hit to jump straight to that document.

### 4. Verification & Consistency (Fact-Check)
1. Open the **Fact-Check** tab, pick a document, and click **Run Fact-Check**.
2. MindVault detects the domain (`Law & Governance`, `Medicine & Health`, `Engineering & Science`, or `General`), checks **PubMed / OpenAlex / arXiv / official domains** ahead of **Wikipedia**, and displays results in **two side-by-side columns**:
   - **Left Column (`1. Internal & Cross-Doc Conflicts`):** Flags contradicting numbers, budgets, dates, or statements inside the document or against other documents in your library.
   - **Right Column (`2. External Factual Checks`):** Shows `Factually Inconsistent`, `Supported`, and `Unverified` claims with clickable filter pills, authority tier badges (`Institutional` vs `Reference`), and source links.
3. Click **Export Report** to save a structured `<title>-fact-check.md` file to your `Downloads` folder (and copy it to your clipboard).
4. **Without API Keys:** Runs local sentence-level numerical conflict detection plus live public reference retrieval (`Reference Fallback Mode`).

### 5. Document Chat
- Choose **All Documents** or **Only: `<document>`** from the scope dropdown and ask a question.
- **With an API Key:** Returns a formatted, grounded answer citing relevant sections inside a collapsible **Sources (N)** toggle. If your documents do not cover the question, MindVault explicitly states so and suppresses unrelated citations.
- **Without an API Key:** Automatically switches to **Offline Extractive Mode**, filtering stopwords and scoring individual sentences by keyword and question-intent clues (`when`, `how much`, `who`) to return exact matching sentences from your files (or reporting no match if absent).

---

## Known Limitations & Troubleshooting

- **Scanned Image-Only PDFs:** PyMuPDF reads embedded text only; image-only scans without an OCR text layer show an empty-text validation error.
- **Fact-Check Character Window:** Fact-Checking evaluates up to the first `100,000` characters per document (in `20,000`-character windows); Document Chat searches all stored chunks.
- **Authoritative Sources Scope:** Uses public APIs (`PubMed`, `OpenAlex`, `arXiv`, `DuckDuckGo Instant Answer`, `Wikipedia`) without requiring paid search API keys, so paywalled full-text articles are not fetched.
- **`HTTP 401` on Test Connection:** Verify the key is active and pasted into the matching provider box (`AIza...` = Gemini, `gsk_...` = Groq, `sk-or-...` = OpenRouter).
- **Port `8765` Already in Use:** Close any previous Python backend window before relaunching `start_mindvault.bat` or `python -m src.backend.main`.

---

## Project Structure & Tests

```text
MindVault/
??? src/backend/
?   ??? main.py                  # FastAPI routes, streaming upload, export & offline QA
?   ??? models.py                # Pydantic v2 request/response schemas
?   ??? database.py              # SQLite WAL, indexes, batch inserts & FTS5 search
?   ??? ingestion.py             # Streaming SHA-256, PDF (PyMuPDF), TXT, and MD chunking
?   ??? ai_router.py             # Multi-provider key pool, model fallback & cooldowns
?   ??? authoritative_sources.py # Concurrent PubMed/OpenAlex/arXiv/Gov/Wiki fetcher
?   ??? fact_checker.py          # Multi-window verification & local conflict scanner
??? mindvault-ui/
?   ??? src/                     # React 19 + TypeScript UI, themes & Axios client
?   ??? src-tauri/               # Tauri v2 desktop window configuration
??? tests/
?   ??? test_ai_router.py
?   ??? test_authoritative_sources.py
?   ??? test_api.py
??? start_mindvault.bat          # Windows 1-click launcher
??? .env.example                 # Sample environment variables
??? pyproject.toml               # Python dependencies & pytest configuration
```

Run all checks from the repository root:

```powershell
# Backend unit & FastAPI TestClient integration tests (15 tests)
.\.venv\Scripts\pytest.exe tests/ -v

# Frontend TypeScript & Vite build check
npm --prefix mindvault-ui run build

# Tauri Rust check
cargo check --manifest-path mindvault-ui/src-tauri/Cargo.toml
```

---

## Developer

**AMAAN QAYUM WANI.**

GitHub: [https://github.com/wani-amaan](https://github.com/wani-amaan)
---

## License

Licensed under the [Apache License 2.0](LICENSE).
