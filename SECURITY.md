# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `1.0.x` | Active |

## Reporting a Vulnerability

Please do not open a public GitHub issue for security vulnerabilities. Report issues privately via GitHub's **Security -> Report a vulnerability** feature with reproduction steps and impact details.

## Security & Privacy Practices

- **Local storage:** Documents, text chunks, FTS5 indexes, and verification reports are stored locally in `data/mindvault.db` (SQLite WAL).
- **BYOK API key handling:** Keys are stored either in your git-ignored `.env` file or in browser `localStorage` when entered in the UI. Keys in the UI are masked by default, checked for provider prefix mismatches, kept on loopback (`http://127.0.0.1:8765`), and forwarded only to the AI provider endpoints you configured.
- **External requests & domain filtering:** Outbound HTTP requests occur only when running verification (domain-prioritized lookups to PubMed, OpenAlex, arXiv, DuckDuckGo Instant Answer, Wikipedia with `User-Agent: MindVault/1.0`, excluding social media and video domains) or sending AI prompts to configured providers.
- **Upload limits & XSS safety:** Only `.pdf`, `.txt`, and `.md` files up to **100 MB** are accepted on `/documents/upload`. AI responses and search highlights are rendered cleanly via React JSX without `dangerouslySetInnerHTML`.
- **CORS & CSP:** Backend CORS restricts origins to local Vite/Tauri origins, and `tauri.conf.json` enforces a strict Content Security Policy.
