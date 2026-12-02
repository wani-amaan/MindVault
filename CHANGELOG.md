# Changelog

All notable changes to MindVault are documented in this file.

## [1.0.0]
### Added & Updated
- **Document & Text Workspace:** Supports pasted notes (with live word/character counts) and `.pdf` (PyMuPDF), `.txt`, `.md` uploads up to 100 MB stored in SQLite WAL with SQLite FTS5 BM25 search and keyword highlighting.
- **Minimalist Welcome & Theme Support:** Added an animated welcome landing screen, Light/Dark warm editorial themes, and a responsive `980x660` Tauri v2 window (`dragDropEnabled: false`).
- **Domain-Prioritized Two-Column Verification:** Added `authoritative_sources.py` (PubMed, OpenAlex, arXiv, official domains, Wikipedia; social media excluded), separated Internal Conflicts from External Factual Checks, added 100,000-character multi-window checking, and added `.md` report export to `Downloads`.
- **Multi-Provider Key Router & Zero-Key Fallback:** Supports unlimited comma/newline keys (UI prioritized over `.env`, free and paid tiers) across Gemini, Groq, and OpenRouter with per-model fallbacks, key cooldowns, `/ai/test-keys`, and graceful fallback mode when no AI keys are available.
- **Grounded Document Chat:** Enforces inline section citations, hides unrelated citations on refusals, formats answers cleanly, and collapses source previews.
- **Windows Launcher & Test Suite:** Added `start_mindvault.bat` and 15 automated unit and FastAPI `TestClient` integration tests.
