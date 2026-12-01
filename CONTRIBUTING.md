# Contributing to MindVault

Thank you for your interest in contributing to MindVault.

## Prerequisites

- Python 3.12+
- Node.js 20+
- Rust (stable) for building/running the Tauri desktop shell

## Local Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

cd mindvault-ui
npm ci
cd ..
```

## Running Checks Before a Pull Request

```powershell
# Backend tests
pytest tests/ -v

# Frontend TypeScript & Vite build
cd mindvault-ui
npm run build
cd ..

# Tauri Rust check
cd mindvault-ui/src-tauri
cargo check
cd ../..
```

## Code Guidelines

- Keep modules simple, readable, and well-tested.
- Never commit `.env` files, API keys, local databases (`data/*.db`), or hardcoded machine paths.
- Keep `README.md` accurate and aligned with what the code actually does.
