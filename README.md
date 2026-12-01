# MindVault

MindVault (`v1.0.0`) is a lightweight, local-first desktop and web app for reading documents, checking them for factual accuracy and internal inconsistencies, and chatting with them using your own free-tier AI API keys.

## What MindVault Does

1. **Upload Documents & Paste Text**: Import `.pdf` (parsed with PyMuPDF), `.txt`, or `.md` files via drag-and-drop or file picker, or paste study notes directly.
2. **Document Reader & FTS5 Search**: Split documents into readable chunks stored locally in SQLite (`data/mindvault.db`) and search across them using SQLite FTS5 full-text search.
3. **AI Fact-Checker & Inconsistency Flagger**: Extract key claims from a document, detect conflicting numbers/dates/statements within or across your uploaded documents, optionally cross-check entities against the Wikipedia REST API when online, and save reports locally.
4. **Grounded Document AI Chat**: Ask questions scoped to one document or all uploaded documents. Answers use retrieved chunks and cite `[Document Title | Chunk #]`.
5. **Multi-Provider Free Key Router**: Supports **Google Gemini**, **Groq**, and **OpenRouter** free tiers, with support for multiple keys per provider (via `.env` or the in-app **API Keys** modal) and automatic rotation if a key hits a rate limit (HTTP 429) or fails.

---

## Tech Stack

- **Backend**: Python 3.12+, FastAPI, Uvicorn, SQLite (`aiosqlite` + FTS5), PyMuPDF, `httpx`
- **Frontend**: React 19, TypeScript, Vite, Tauri v2 desktop window

---

## Prerequisites

- **Python** 3.12+
- **Node.js** 20+
- **Rust** (required only if launching the Tauri desktop window via `npm run tauri dev`)

---

## Setup & Installation

```powershell
# 1. Clone the repository
git clone https://github.com/wani-amaan/MindVault.git
cd MindVault

# 2. Create and activate a Python virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 3. Install Python dependencies (and dev test tools)
pip install -e ".[dev]"

# 4. Install frontend dependencies
cd mindvault-ui
npm ci
cd ..
```

### Flexible API Key Setup (UI for Users, `.env` for Developers)

MindVault supports two seamless ways to supply free-tier keys (and automatically falls back across all keys if one hits a rate limit):

- **For Normal Users & Testers (In-App UI ? No file editing needed):**
  Click **API Keys** in the sidebar and paste one or more keys (comma- or newline-separated) for Gemini, Groq, or OpenRouter. Keys stay in your browser `localStorage` and work immediately.
- **For Developers (`.env` File ? Auto-loaded on startup):**
  ```powershell
  Copy-Item .env.example .env
  ```
  Add one or multiple comma-separated keys (`GEMINI_API_KEYS`, `GROQ_API_KEYS`, `OPENROUTER_API_KEYS`, or single `*_API_KEY` variables). `python-dotenv` loads them automatically at backend startup.

> Without any API keys, document upload, reading, and SQLite FTS5 search still work completely offline. Fact-checking and AI chat will prompt you to add a free API key.

---

## Running MindVault

**Quick Launch (Windows - 1 Click):**
Double-click `start_mindvault.bat` in the project root to start both the backend and desktop window together.

Or open two terminals from the repository root:

**Terminal 1 — Start the FastAPI Backend (`http://127.0.0.1:8765`)**
```powershell
.\.venv\Scripts\Activate.ps1
python -m src.backend.main
```

**Terminal 2 — Start the UI**

Option A — Tauri Desktop Window:
```powershell
cd mindvault-ui
npm run tauri dev
```

Option B — Browser Dev Server (`http://localhost:1420`, no Rust required):
```powershell
cd mindvault-ui
npm run dev
```

---

## Project Structure

```
MindVault/
├── src/backend/
│   ├── main.py          # FastAPI routes & startup entrypoint (port 8765)
│   ├── models.py        # Pydantic request/response schemas
│   ├── database.py      # SQLite WAL + FTS5 persistence
│   ├── ingestion.py     # Text, PDF (PyMuPDF), TXT, and MD chunking
│   ├── ai_router.py     # Multi-provider key rotation (Gemini / Groq / OpenRouter)
│   └── fact_checker.py  # Claim extraction, conflict flagging & Wikipedia lookup
├── mindvault-ui/
│   ├── src/             # React + TypeScript UI and Axios API client
│   └── src-tauri/       # Tauri v2 desktop wrapper
├── tests/               # Unit and FastAPI TestClient integration tests
├── .env.example         # Sample environment variables
└── pyproject.toml       # Python dependencies & pytest configuration
```

---

## Running Tests & Checks

```powershell
# Backend unit + API integration tests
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

## License

Licensed under the [Apache License 2.0](LICENSE).
