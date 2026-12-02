# MindVault

MindVault (`v1.0.0`) is a lightweight, local-first desktop and web workspace for reading documents, checking them for internal contradictions and factual accuracy against authoritative references, and chatting with them using strict section citations.

---

## Core Capabilities

1. **Minimalist Welcome & Editorial Workspace**
   - Clean, distraction-free welcome view with Light and Dark themes persisted in `localStorage`.
   - Responsive Tauri v2 desktop window (`980x660`, resizable down to narrow layouts) or standard browser mode.

2. **Document & Note Ingestion (Up to 100 MB)**
   - Drag-and-drop or upload `.pdf` (parsed page-by-page with PyMuPDF), `.txt`, and `.md` files up to **100 MB**.
   - Paste long essays, articles, or study notes with a live character and word counter.
   - Automatic SHA-256 deduplication and paragraph-aware chunking (~900 chars per section) stored in SQLite WAL (`data/mindvault.db`).

3. **Reader & Full-Text Search**
   - Side-by-side full document view (with word count) and numbered section breakdown with page numbers.
   - Instant keyword search powered by **SQLite FTS5** (`porter unicode61` stemmer + BM25 ranking) with inline keyword highlighting.

4. **Two-Column Verification & Domain-Prioritized Fact-Checker**
   - Automatically detects document domain (`Law & Governance`, `Medicine & Health`, `Engineering & Science`, or `General Reference`).
   - Queries public institutional and scholarly APIs first (**PubMed**, **OpenAlex**, **arXiv**, official `.gov`/`.edu` references) ahead of **Wikipedia**, while filtering out social media and video sites.
   - Separates findings cleanly into two columns:
     1. **Internal & Cross-Document Conflicts** (contradicting budgets, dates, or figures within or across uploaded documents).
     2. **External Factual Checks** (filterable by `Inconsistent`, `Supported`, `Unverified`, with clickable source links).
   - Supports multi-window analysis up to **100,000 characters** and exports structured Markdown reports to your `Downloads` folder (and clipboard).

5. **Grounded Document Chat**
   - Scoped to a single document or your entire library.
   - Answers strictly from retrieved sections with collapsible `Sources (N)` citations.
   - Automatically suppresses unrelated citations when the documents do not cover the question.

6. **Unlimited BYOK Multi-Provider Routing + Zero-Key Fallback**
   - Supports **Google Gemini**, **Groq**, and **OpenRouter** (both free and paid tiers) with unlimited comma- or newline-separated keys.
   - UI keys are prioritized first, followed by `.env` keys, with automatic model fallbacks, key-box prefix warnings, and temporary cooldowns on rate-limited or invalid keys.
   - **No-Error Fallback Mode:** If no keys are provided or all providers fail, Fact-Check runs deterministic local numerical conflict detection + live authoritative reference lookup, and Document Chat returns the closest matching passages from your library instead of crashing.

---

## Tech Stack

- **Backend:** Python 3.12+, FastAPI, Uvicorn, SQLite (`aiosqlite` + FTS5), PyMuPDF, `httpx`, `python-dotenv`
- **Frontend:** React 19, TypeScript, Vite, Tauri v2 (`src-tauri`)

---

## Prerequisites

- **Python** 3.12+
- **Node.js** 20+
- **Rust** (stable toolchain, required only for the Tauri desktop window)

---

## Setup & Installation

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

### API Key Configuration (UI for Users, `.env` for Developers)

MindVault supports two flexible ways to provide API keys (and merges both automatically, checking UI keys first):

- **In-App UI (Recommended for Users & Testers):**
  Click **API Keys** in the sidebar and paste one or more keys per provider (Gemini `AIza...`, Groq `gsk_...`, OpenRouter `sk-or-...`). Keys are masked by default, stored only in browser `localStorage`, and verified with **Test Connection**.
- **`.env` File (Recommended for Developers):**
  ```powershell
  Copy-Item .env.example .env
  ```
  Add comma-separated keys under `GEMINI_API_KEYS`, `GROQ_API_KEYS`, or `OPENROUTER_API_KEYS` (or single `*_API_KEY` variables).

> Without any API keys, document ingestion, reading, FTS5 search, local conflict scanning, public reference retrieval, and excerpt-based chat all continue to work without errors.

---

## Running MindVault

**Quick Launch (Windows - 1 Click):**
Double-click `start_mindvault.bat` in the repository root to start both the FastAPI backend and the Tauri desktop window (closing the window stops the backend automatically).

**Or run manually in two terminals:**

Terminal 1 - Backend (`http://127.0.0.1:8765`):
```powershell
.\.venv\Scripts\Activate.ps1
python -m src.backend.main
```

Terminal 2 - Desktop Window (or Browser at `http://localhost:1420`):
```powershell
cd mindvault-ui
npm run tauri dev
# Or for browser-only without Rust:
# npm run dev
```

---

## Project Structure

```text
MindVault/
??? src/backend/
?   ??? main.py                  # FastAPI routes, export & startup entrypoint (port 8765)
?   ??? models.py                # Pydantic v2 request/response schemas
?   ??? database.py              # SQLite WAL + FTS5 persistence & migrations
?   ??? ingestion.py             # Text, PDF (PyMuPDF), TXT, and MD chunking
?   ??? ai_router.py             # Multi-provider key pool, model fallback & cooldowns
?   ??? authoritative_sources.py # Domain classifier & PubMed/OpenAlex/arXiv/Gov/Wiki fetchers
?   ??? fact_checker.py          # Two-column verification & zero-key fallback scanner
??? mindvault-ui/
?   ??? src/                     # React + TypeScript UI, themes & Axios API client
?   ??? src-tauri/               # Tauri v2 desktop window configuration
??? tests/
?   ??? test_ai_router.py
?   ??? test_authoritative_sources.py
?   ??? test_api.py
??? start_mindvault.bat          # Windows 1-click launcher
??? .env.example                 # Sample environment variables
??? pyproject.toml               # Python dependencies & pytest configuration
```

---

## Known Limitations

- **Scanned Image-Only PDFs:** PyMuPDF extracts embedded text; image-only scans without an OCR text layer return an empty-text validation message.
- **Fact-Check Character Window:** Documents longer than `100,000` characters are checked across the first `100,000` characters (in `20,000`-character windows), while Document Chat searches the entire document.
- **External Sources:** Authoritative lookups use free public APIs (PubMed, OpenAlex, arXiv, DuckDuckGo Instant Answer, Wikipedia) without requiring paid search API keys, so paywalled full-text articles are not retrieved.

---

## Running Tests & Build Checks

```powershell
# Backend unit & FastAPI TestClient integration tests (15 tests)
pytest tests/ -v

# Frontend TypeScript & Vite build check
cd mindvault-ui
npm run build
cd ..

# Tauri Rust check
cd mindvault-ui/src-tauri
cargo check
cd ../..
```

---

## Developer

**AMAAN QAYUM WANI. **

---

## License

Licensed under the [Apache License 2.0](LICENSE).
