# Changelog

All notable changes to MindVault are documented in this file.

## [1.0.0]
### Added & Updated
- **Document & Text Workspace:** Streaming uploads up to 100 MB (`.pdf`, `.txt`, `.md`), unlimited pasted notes with live word/character counts, batch SQLite WAL + FTS5 (`executemany` + indexes), and keyword highlighting.
- **Minimalist Welcome & Editorial UI:** Animated minimalist landing screen, Light/Dark warm paper & graphite themes, uniform typography, and responsive `980x660` Tauri v2 window (`dragDropEnabled: false`).
- **Domain-Prioritized Two-Column Verification:** Concurrent `asyncio.gather` lookups across PubMed, OpenAlex, arXiv, official `.gov`/`.edu` domains, and Wikipedia (excluding social media/video sites), separated Internal Conflicts vs. External Factual Checks, `100,000`-character multi-window analysis, and `.md` export to `Downloads`.
- **Unlimited BYOK Key Router & Zero-Key Fallbacks:** UI-first -> `.env`-second pooling across Gemini, Groq, and OpenRouter (free and paid tiers), model fallbacks, key prefix mismatch warnings, dead-key cooldowns, `/ai/test-keys`, deterministic local conflict checks, and extractive sentence-ranking offline Q&A.
- **Grounded Document Chat:** Inline section citations behind collapsible `Sources (N)` toggles and refusal citation suppression.
- **Windows Launcher & Test Suite:** Added `start_mindvault.bat` and 29 automated unit and FastAPI `TestClient` integration tests.
