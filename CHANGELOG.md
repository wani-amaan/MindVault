# Changelog

All notable changes to MindVault are documented in this file.

## [1.0.0] - 2026-12-01
### Changed
- Rebuilt MindVault as a focused, reliable local document workspace with four end-to-end features:
  - **Document & Text Ingestion + Reader**: Supports pasted text, `.pdf` (via PyMuPDF), `.txt`, and `.md` stored in SQLite WAL with SQLite FTS5 keyword search.
  - **Multi-Provider Free AI Key Router** (`src/backend/ai_router.py`): Rotates across multiple user-supplied or `.env` keys for Google Gemini, Groq, and OpenRouter.
  - **Document Fact-Checker & Inconsistency Flagger** (`src/backend/fact_checker.py`): Extracts factual claims, flags internal/cross-document conflicts, optionally fetches Wikipedia REST API context online, and saves reports in SQLite.
  - **Grounded Document AI Chat** (`POST /chat/ask`): Retrieves relevant chunks via SQLite FTS5 and answers strictly from stored chunks with `[Document Title | Chunk #]` citations.
- Simplified Tauri desktop app (`mindvault-ui`) by removing the experimental sidecar binary bundler and enabling HTML5 drag-and-drop (`dragDropEnabled: false`).
- Added comprehensive FastAPI `TestClient` integration tests and unit tests.
