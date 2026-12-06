# Elon Musk Second Brain

Open-source Elon Musk-style second brain in an Obsidian vault, powered by a zero-dependency Python stdlib CLI: **First Principles Thinking**, **The Algorithm**, **10x Execution**, speed, scale, and brutal prioritization.

## Features

- **Pure Python stdlib** (`brain.py`) — zero pip packages, no LangChain, no bloat.
- **Offline BM25 retrieval** with title/tag/section boosting, phrase matching, and `--tag` / `--category` filters.
- **Multi-provider RAG mentor** supporting Kimi, OpenAI, custom OpenAI-compatible endpoints (`BRAIN_*`), and local 9Router (JSON + SSE streaming).
- **Vault health validator** checking YAML frontmatter, H1 headings, duplicate stems, broken `[[wikilinks]]`, and `Index.md` coverage.
- **Interactive REPL (`--chat`)** with automatic offline search fallback when no LLM is configured.
- **Local Web Reader (`--serve`)** built with `http.server` — dark-mode UI with tag filtering, live BM25 search, clickable wikilinks, and Ask Brain drawer.

## Quick Start

```bash
# 1. Offline BM25 search (no API key needed)
python3 brain.py --search "first principles"
python3 brain.py --search "idiot index" --tag cost

# 2. List, inspect, and validate vault notes
python3 brain.py --list
python3 brain.py --show The-Algorithm
python3 brain.py --validate --strict

# 3. Interactive chat REPL (falls back to offline search if LLM is unconfigured)
python3 brain.py --chat

# 4. Local web reader UI (default http://127.0.0.1:8765)
python3 brain.py --serve

# 5. RAG mentor answer (requires .env / env vars)
cp .env.example .env
python3 brain.py "gimana cara mikir first principles buat SaaS?"
```

### Useful CLI Flags

- `--top-k N` — number of chunks to retrieve (default: `4`)
- `--tag TAG` / `--category CAT` — filter `--list`, `--search`, or RAG queries
- `--json` — machine-readable JSON output for `--search`, `--list`, `--show`, `--validate`, and ask
- `--vault PATH` — point `brain.py` at another Obsidian vault directory

## Environment Configuration

Copy `.env.example` to `.env` and configure one provider (checked in priority order):

1. **Custom (`BRAIN_*`):** `BRAIN_BASE_URL`, `BRAIN_API_KEY`, `BRAIN_MODEL` (optional, defaults to `auto`)
2. **Kimi:** `KIMI_API_KEY`, `KIMI_BASE_URL` (default `https://api.moonshot.ai/v1`), `KIMI_MODEL` (default `moonshot-v1-8k`)
3. **OpenAI:** `OPENAI_API_KEY`, `OPENAI_BASE_URL` (default `https://api.openai.com/v1`), `OPENAI_MODEL` (default `gpt-4o-mini`)
4. **Local 9Router:** `LOCAL_9ROUTER_KEY` (or `API_KEY_SECRET`), `LOCAL_9ROUTER_BASE` (default `http://localhost:20128/v1`), `LOCAL_9ROUTER_MODEL` (default `auto`)

## Vault Structure (15 Notes)

- **Index:** `Index.md`
- **Frameworks/**
  - `Frameworks/First-Principles.md`
  - `Frameworks/10x-Urgency.md`
  - `Frameworks/The-Algorithm.md`
  - `Frameworks/Decision-Velocity.md`
  - `Frameworks/Physics-of-Cost.md`
- **Principles/**
  - `Principles/Rp-1-Triliun.md`
  - `Principles/Idiot-Index.md`
  - `Principles/Vector-of-Velocity.md`
  - `Principles/Asymmetric-Risk.md`
  - `Principles/Talent-Density.md`
  - `Principles/Feedback-Loops.md`
- **Routine/**
  - `Routine/Daily-Routine.md`
  - `Routine/Timeboxing.md`
- **Templates/**
  - `Templates/Decision-Log.md`
  - `Templates/Weekly-Review.md`

## Tests

Run the stdlib unit test suite:

```bash
python3 -m unittest discover -s tests -v
```

## Principle

If it can be done with a few stdlib lines, don't install a framework.

## License

MIT — see [LICENSE](LICENSE).
