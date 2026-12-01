# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `1.0.x` | Active |

## Reporting a Vulnerability

Please do not open a public GitHub issue for security vulnerabilities. Report issues privately via GitHub's **Security -> Report a vulnerability** feature with reproduction steps and impact details.

## Security & Privacy Practices

- **Local storage**: Documents, text chunks, FTS5 indexes, and fact-check reports are stored locally in `data/mindvault.db` (SQLite).
- **API keys**: Keys are stored either in your local git-ignored `.env` file or in browser `localStorage` when entered in the UI Settings modal. Keys are sent only to `http://127.0.0.1:8765` and the AI provider you configured.
- **External requests**: Outbound HTTP calls occur only when you run a fact-check (optional Wikipedia REST API summary lookup + configured AI provider) or send a chat message (configured AI provider).
- **Upload limits & validation**: Only `.pdf`, `.txt`, and `.md` files up to 25 MB are accepted on `/documents/upload`.
