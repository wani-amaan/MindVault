# MindVault

> Read deeply. Verify claims. Ask with proof.

[![Version](https://img.shields.io/badge/Version-v1.0.0-1f3a5f.svg)](CHANGELOG.md)
[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB.svg)](pyproject.toml)
[![Tests](https://img.shields.io/badge/Tests-38%20Passing-15803d.svg)](tests/)

MindVault is a local desktop and web app for reading PDFs and notes, checking them for internal contradictions and factual errors, and asking grounded questions with section citations.

## Download & Run Locally

### 1. Download the Project

Clone the repository with Git:

```powershell
git clone https://github.com/wani-amaan/MindVault.git
cd MindVault
```

Or download it directly from GitHub: click **Code -> Download ZIP**, extract the folder, and open PowerShell inside the extracted `MindVault` directory.

### 2. Prerequisites

- **Python 3.12+**
- **Node.js 20+**
- **Rust** (stable toolchain, required only if launching the Tauri desktop window; browser mode does not need Rust)

### 3. One-Time Setup

```powershell
# Create and activate a Python virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install Python dependencies and test tools
pip install -e ".[dev]"

# Install frontend dependencies
cd mindvault-ui
npm ci
cd ..
```

### 4. Start MindVault

**Windows 1-Click Launch:**
Double-click `start_mindvault.bat` in the `MindVault` folder. It starts the FastAPI backend (`127.0.0.1:8765`), opens the MindVault window, and stops the backend when you close the window.

**Manual Launch (Two Terminals):**

Terminal 1 (Backend):
```powershell
.\.venv\Scripts\Activate.ps1
python -m src.backend.main
```

Terminal 2 (Desktop Window or Browser):
```powershell
cd mindvault-ui
npm run tauri dev
# Or run in your browser at http://localhost:1420 without Rust:
# npm run dev
```

## Core Features

- **Document & Note Library (up to 100 MB):** Streamed uploads for `.pdf`, `.txt`, and `.md` files plus pasted notes with live word/character counts, SHA-256 deduplication, and SQLite WAL storage (`data/mindvault.db`).
- **Scanned PDF Support:** Automatically runs local Tesseract (if installed) or Gemini/OpenRouter Vision OCR on up to 15 image-only PDF pages when no embedded text is found.
- **Reader & Full-Text Search:** Side-by-side full document text and numbered page sections indexed with SQLite FTS5 (`porter unicode61` + BM25) and keyword highlighting.
- **Two-Column Verification & Analysis Audit Trail:** Extracts atomic claims across all sections, applies unit/metric/time-range compatibility gates plus date-duration and percentage-math checks, retrieves relevant references concurrently across OpenAlex, Crossref, PubMed, arXiv, DuckDuckGo, and Wikipedia (filtering out social media and low-relevance hits), and separates **Internal, Math & Reasoning** from **External Factual Checks** with an expandable **Analysis Audit Trail** and Markdown export to `Downloads`.
- **Grounded Document Chat:** Answers scoped to one document or your entire library with collapsible `Sources (N)` citations, plus clean refusal handling when your files do not cover the question.
- **Zero-Key Fallback Mode:** Without any API keys (or if all keys fail), Fact-Check runs deterministic numerical conflict checks plus live public reference lookups, and Document Chat switches to extractive sentence-ranking search.

## API Key Setup (UI & `.env`)

MindVault uses a Bring Your Own Key (BYOK) setup supporting **Google Gemini**, **Groq**, and **OpenRouter** (free and paid tiers). All three fields are optional.

| Field | Provider | Key Portal | Prefix |
|---|---|---|---|
| Google Gemini API Keys | Google Gemini | [Google AI Studio](https://aistudio.google.com/app/apikey) | `AIza...` |
| Groq API Keys | Groq | [Groq Console](https://console.groq.com/keys) | `gsk_...` |
| OpenRouter API Keys | OpenRouter | [OpenRouter Keys](https://openrouter.ai/keys) | `sk-or-...` |

**In-App UI (for users & testers):**
1. Click **API Keys** in the bottom-left sidebar.
2. Paste one or more comma- or newline-separated keys (masked by default; click **Show** to inspect).
3. Click **Test Connection**, then **Save Keys** (saved only in browser `localStorage`).

**`.env` File (for developers):**
```powershell
Copy-Item .env.example .env
```
Add comma-separated keys under `GEMINI_API_KEYS`, `GROQ_API_KEYS`, or `OPENROUTER_API_KEYS` (or single `*_API_KEY` variables) and restart the backend.

MindVault checks UI keys first, then `.env` keys, falls back across active models on `404`/`503`, and temporarily cools down invalid (`401`/`403`) or rate-limited (`429`) keys.

## Using MindVault

1. **Welcome & Theme:** Opens on a minimal landing screen with a Light/Dark toggle; click **Open Workspace** to enter.
2. **Library & Import:** Drop a `.pdf`, `.txt`, or `.md` file or paste notes directly. Click any saved document to read it, or delete it via the inline confirmation prompt.
3. **Reader & Search:** Read full text alongside numbered sections, or search keywords across your library and jump directly to matches.
4. **Fact-Check:** Pick a document and click **Run Fact-Check**. Filter external checks (`All`, `Inconsistent`, `Supported`, `Unverified`), inspect coverage metrics, or click **Export Report** to save `.md` to `Downloads`.
5. **Document Chat:** Scope to one document or all documents and ask questions.

## Limitations & Troubleshooting

- **Full-Document Verification Runtime:** Fact-Check processes the entire extracted text and all extracted claims across sequential batches; very large documents (100+ pages) make multiple API requests and may take a few minutes depending on provider rate limits.
- **External Sources:** Queries open public APIs without requiring paid search keys, so paywalled full-text papers are not retrieved.
- **Port `8765` in use:** Close any running Python backend window before restarting `start_mindvault.bat` or `python -m src.backend.main`.

## Project Structure & Verification

```text
MindVault/
├── src/backend/
│   ├── main.py                  # FastAPI routes, streaming upload, export & offline QA
│   ├── models.py                # Pydantic v2 schemas
│   ├── database.py              # SQLite WAL, indexes, batch inserts & FTS5 search
│   ├── ingestion.py             # Structure-preserving chunking, PDF/TXT/MD & Vision OCR
│   ├── ai_router.py             # Multi-provider key router, model fallback & Vision OCR
│   ├── authoritative_sources.py # Concurrent OpenAlex/Crossref/PubMed/arXiv/Wiki fetcher
│   ├── semantic_metrics.py      # Clause-scoped metric identity, ratio/margin & cross-doc checks
│   └── fact_checker.py          # 4-stage JSON-mode extraction, compatibility gate & verification
├── mindvault-ui/
│   ├── src/                     # React 19 + TypeScript UI & Axios client
│   └── src-tauri/               # Tauri v2 desktop shell
├── tests/                       # 38 unit, integration & regression tests
├── start_mindvault.bat          # Windows 1-click launcher
├── .env.example                 # Environment variable template
└── pyproject.toml               # Python dependencies & pytest config
```

```powershell
.\.venv\Scripts\pytest.exe tests/ -v
npm --prefix mindvault-ui run build
cargo check --manifest-path mindvault-ui/src-tauri/Cargo.toml
```

## Developer

**AMAAN QAYUM WANI**
GitHub: [https://github.com/wani-amaan](https://github.com/wani-amaan)

## License

Licensed under the [Apache License 2.0](LICENSE).
