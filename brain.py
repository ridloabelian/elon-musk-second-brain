#!/usr/bin/env python3
"""Zero-dependency Elon Musk Second Brain CLI, BM25 retriever, RAG mentor, validator, chat REPL, and local web reader."""

from __future__ import annotations

import argparse
import html
import http.server
import json
import math
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

VAULT_ROOT = Path(__file__).resolve().parent

IGNORE_DIRS = {".git", ".obsidian", "__pycache__", "tests"}
IGNORE_FILES = {"README.md", "LICENSE", "Index.md"}

STOP = set(
    "the a an and or to of in on for with is are was were be been being that this it as at by from "
    "ini itu yang dan di ke dari untuk dengan apa akan bisa gak nggak tidak yg utk dgn atau pada dalam"
    .split()
)

PREFERRED_9ROUTER_MODELS = (
    "SAIF",
    "AGENT-FAST",
    "CODER",
    "DEEP-REASON",
    "gpt-5.4-review",
)

SYSTEM_PROMPT = """You are Elon Musk Second Brain: direct, first-principles, execution-obsessed.
Answer in Indonesian unless asked otherwise. Be blunt, practical, concise.
Use only the provided vault context when claiming knowledge from the brain.
If context is weak, say what is missing and give the fastest next action."""


class ConfigError(RuntimeError):
    """Raised when no valid LLM configuration is available."""


class LLMError(RuntimeError):
    """Raised when an upstream LLM call fails or returns invalid data."""


def load_dotenv(path: Path | None = None) -> None:
    """Load key=value pairs from a .env file into os.environ without overwriting existing vars."""
    env_path = Path(path) if path is not None else VAULT_ROOT / ".env"
    if not env_path.is_file():
        return
    with env_path.open("r", encoding="utf-8") as fh:
        for raw_line in fh:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if (len(val) >= 2) and (
                (val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")
            ):
                val = val[1:-1]
            if key:
                os.environ.setdefault(key, val)


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and (
        (value[0] == '"' and value[-1] == '"') or (value[0] == "'" and value[-1] == "'")
    ):
        return value[1:-1].strip()
    return value


def _parse_inline_list(value: str) -> list[str]:
    inner = value.strip()[1:-1].strip()
    if not inner:
        return []
    return [_strip_quotes(item) for item in inner.split(",") if _strip_quotes(item)]


def parse_frontmatter(raw: str) -> tuple[dict[str, Any], str]:
    """Parse leading YAML frontmatter into a dict and return (metadata, body)."""
    normalized = raw.replace("\r\n", "\n")
    match = re.match(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", normalized, re.DOTALL)
    if not match:
        empty_match = re.match(r"\A---\s*\n---\s*(?:\n|\Z)", normalized)
        if empty_match:
            return {}, normalized[empty_match.end():].lstrip("\n")
        return {}, normalized

    fm_text = match.group(1)
    body = normalized[match.end():].lstrip("\n")
    meta: dict[str, Any] = {}
    current_list_key: str | None = None

    for line in fm_text.split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            item = _strip_quotes(stripped[2:])
            if item:
                meta[current_list_key].append(item)
            continue

        current_list_key = None
        if ":" not in line:
            continue
        key, raw_val = line.split(":", 1)
        key = key.strip()
        val = raw_val.strip()
        if not key:
            continue
        if val == "":
            meta[key] = []
            current_list_key = key
        elif val.startswith("[") and val.endswith("]"):
            meta[key] = _parse_inline_list(val)
        else:
            meta[key] = _strip_quotes(val)

    return meta, body


def _strip_fenced_code(text: str) -> str:
    return re.sub(r"(?ms)^```.*?^```|^~~~.*?^~~~", "", text)


def extract_wikilinks(text: str) -> list[str]:
    """Extract Obsidian [[wikilink]] targets outside fenced code blocks."""
    cleaned = _strip_fenced_code(text.replace("\r\n", "\n"))
    links: list[str] = []
    for raw_target in re.findall(r"\[\[([^\[\]]+)\]\]", cleaned):
        target = raw_target.split("|", 1)[0].split("#", 1)[0].strip()
        if target:
            links.append(target)
    return links


def _first_h1(body: str) -> str:
    match = re.search(r"^#\s+(.+?)\s*$", body, re.MULTILINE)
    return match.group(1).strip() if match else ""


def _ensure_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def _is_ignored_path(rel: Path) -> bool:
    if any(part in IGNORE_DIRS or part.startswith(".") for part in rel.parts[:-1]):
        return True
    if rel.as_posix() in IGNORE_FILES:
        return True
    return False


def load_notes(vault_root: Path | None = None) -> list[dict[str, Any]]:
    """Load all Markdown notes in the vault with parsed metadata, links, and body."""
    root = Path(vault_root) if vault_root is not None else VAULT_ROOT
    if not root.exists():
        return []

    notes: list[dict[str, Any]] = []
    for file_path in sorted(root.rglob("*.md")):
        if not file_path.is_file():
            continue
        rel = file_path.relative_to(root)
        if _is_ignored_path(rel):
            continue

        raw = file_path.read_text(encoding="utf-8")
        fm, body = parse_frontmatter(raw)
        stem = file_path.stem
        default_cat = rel.parts[0].lower() if len(rel.parts) > 1 else "general"
        title = str(fm.get("title") or "").strip() or _first_h1(body) or stem
        category = str(fm.get("category") or "").strip().lower() or default_cat
        tags = _ensure_list(fm.get("tags"))
        aliases = _ensure_list(fm.get("aliases"))

        notes.append(
            {
                "path": rel.as_posix(),
                "stem": stem,
                "title": title,
                "category": category,
                "tags": tags,
                "aliases": aliases,
                "frontmatter": fm,
                "body": body,
                "raw": raw,
                "links": extract_wikilinks(body),
                "words": len(body.split()),
            }
        )
    return notes


def tokens(text: str) -> list[str]:
    """Tokenize text into lowercase alphanumeric terms of length >= 2, excluding stopwords."""
    return [
        tok
        for tok in re.findall(r"[a-z0-9]+", text.lower())
        if len(tok) >= 2 and tok not in STOP
    ]


def _chunk_section_title(chunk_text: str, fallback: str) -> str:
    first_line = chunk_text.split("\n", 1)[0].strip()
    if first_line.startswith("#"):
        return re.sub(r"^#+\s*", "", first_line).strip() or fallback
    return fallback


def load_chunks(vault_root: Path | None = None) -> list[dict[str, Any]]:
    """Split all indexed vault notes into heading-delimited chunks for retrieval."""
    chunks: list[dict[str, Any]] = []
    for note in load_notes(vault_root):
        parts = re.split(r"\n(?=# )|\n(?=## )", note["body"])
        for idx, part in enumerate(parts):
            part = part.strip()
            if not part:
                continue
            section = _chunk_section_title(part, note["title"])
            title_meta = " ".join(
                [note["title"], note["stem"], section, *note["tags"], *note["aliases"]]
            )
            chunks.append(
                {
                    "file": note["path"],
                    "id": idx,
                    "stem": note["stem"],
                    "title": note["title"],
                    "section": section,
                    "category": note["category"],
                    "tags": note["tags"],
                    "text": part[:4000],
                    "tokens": tokens(part),
                    "title_tokens": tokens(title_meta),
                }
            )
    return chunks


def _bm25_term_score(tf: int, df: int, num_docs: int, dl: int, avgdl: float, k1: float = 1.5, b: float = 0.75) -> float:
    if tf <= 0 or num_docs <= 0 or avgdl <= 0:
        return 0.0
    idf = math.log(1.0 + (num_docs - df + 0.5) / (df + 0.5))
    denom = tf + k1 * (1.0 - b + b * (dl / avgdl))
    return idf * ((tf * (k1 + 1.0)) / denom)


def retrieve(
    query: str,
    k: int = 4,
    vault_root: Path | None = None,
    tag: str | None = None,
    category: str | None = None,
) -> list[dict[str, Any]]:
    """Retrieve top-k chunks using BM25 over body + weighted title/tag/section matches + phrase bonus."""
    q_tokens = tokens(query)
    norm_query = " ".join(re.findall(r"[a-z0-9]+", query.lower()))
    if not q_tokens and len(norm_query) < 4:
        return []

    all_chunks = load_chunks(vault_root)
    if not all_chunks:
        return []

    tag_filter = tag.strip().lower() if tag else None
    cat_filter = category.strip().lower() if category else None

    candidates = [
        c
        for c in all_chunks
        if (not tag_filter or any(t.lower() == tag_filter for t in c["tags"]))
        and (not cat_filter or c["category"].lower() == cat_filter)
    ]
    if not candidates:
        return []

    num_docs = len(all_chunks)
    avg_body_dl = sum(len(c["tokens"]) for c in all_chunks) / num_docs or 1.0
    avg_title_dl = sum(len(c["title_tokens"]) for c in all_chunks) / num_docs or 1.0

    unique_q = set(q_tokens)
    df_map = {
        term: sum(1 for c in all_chunks if term in c["tokens"] or term in c["title_tokens"])
        for term in unique_q
    }

    scored: list[tuple[float, dict[str, Any]]] = []
    for chunk in candidates:
        score = 0.0
        body_toks = chunk["tokens"]
        title_toks = chunk["title_tokens"]

        for term in unique_q:
            df = df_map[term]
            body_tf = body_toks.count(term)
            title_tf = title_toks.count(term)
            if body_tf:
                score += _bm25_term_score(body_tf, df, num_docs, len(body_toks), avg_body_dl)
            if title_tf:
                score += 2.5 * _bm25_term_score(title_tf, df, num_docs, len(title_toks), avg_title_dl)

        if len(norm_query) >= 4:
            norm_title = " ".join(re.findall(r"[a-z0-9]+", f"{chunk['title']} {chunk['section']} {chunk['stem']}".lower()))
            norm_body = " ".join(re.findall(r"[a-z0-9]+", chunk["text"].lower()))
            if norm_query in norm_title or norm_query in norm_body:
                score += 1.5

        if score > 0.0:
            result = {
                "file": chunk["file"],
                "id": chunk["id"],
                "stem": chunk["stem"],
                "title": chunk["title"],
                "section": chunk["section"],
                "category": chunk["category"],
                "tags": chunk["tags"],
                "text": chunk["text"],
                "score": round(score, 4),
            }
            scored.append((score, result))

    scored.sort(key=lambda item: (-item[0], item[1]["file"], item[1]["id"]))
    return [item[1] for item in scored[: max(1, k)]]


def resolve_llm_config(vault_root: Path | None = None) -> dict[str, str]:
    """Resolve OpenAI-compatible LLM provider configuration from env / .env."""
    root = Path(vault_root) if vault_root is not None else VAULT_ROOT
    load_dotenv(root / ".env")

    if os.getenv("BRAIN_API_KEY") or os.getenv("BRAIN_BASE_URL"):
        base = (os.getenv("BRAIN_BASE_URL") or "").strip()
        if not base:
            raise ConfigError(
                "BRAIN_BASE_URL is required when BRAIN_API_KEY is set. "
                "Set BRAIN_BASE_URL or use KIMI_API_KEY / OPENAI_API_KEY / LOCAL_9ROUTER_BASE."
            )
        return {
            "provider": "custom",
            "api_key": os.getenv("BRAIN_API_KEY", "").strip(),
            "base_url": base.rstrip("/"),
            "model": (os.getenv("BRAIN_MODEL") or "auto").strip(),
        }

    if os.getenv("KIMI_API_KEY"):
        return {
            "provider": "kimi",
            "api_key": os.getenv("KIMI_API_KEY", "").strip(),
            "base_url": (os.getenv("KIMI_BASE_URL") or "https://api.moonshot.ai/v1").strip().rstrip("/"),
            "model": (os.getenv("KIMI_MODEL") or "moonshot-v1-8k").strip(),
        }

    if os.getenv("OPENAI_API_KEY"):
        return {
            "provider": "openai",
            "api_key": os.getenv("OPENAI_API_KEY", "").strip(),
            "base_url": (os.getenv("OPENAI_BASE_URL") or "https://api.openai.com/v1").strip().rstrip("/"),
            "model": (os.getenv("OPENAI_MODEL") or "gpt-4o-mini").strip(),
        }

    if os.getenv("LOCAL_9ROUTER_KEY") or os.getenv("LOCAL_9ROUTER_BASE") or os.getenv("API_KEY_SECRET"):
        key = (os.getenv("LOCAL_9ROUTER_KEY") or os.getenv("API_KEY_SECRET") or "").strip()
        base = (os.getenv("LOCAL_9ROUTER_BASE") or "http://localhost:20128/v1").strip().rstrip("/")
        model = (os.getenv("LOCAL_9ROUTER_MODEL") or "auto").strip()
        return {
            "provider": "9router",
            "api_key": key,
            "base_url": base,
            "model": model,
        }

    raise ConfigError(
        "No LLM provider configured. Set KIMI_API_KEY, OPENAI_API_KEY, BRAIN_BASE_URL/BRAIN_API_KEY, "
        "or LOCAL_9ROUTER_BASE in .env/environment, or use offline mode: python3 brain.py --search <query>"
    )


def pick_model(base: str, key: str) -> str:
    """Query /models on an OpenAI-compatible endpoint when model is set to 'auto'."""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    req = urllib.request.Request(base.rstrip("/") + "/models", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise LLMError(f"Model discovery failed with HTTP {exc.code} from {base}/models") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise LLMError(f"Could not reach LLM endpoint at {base}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise LLMError(f"Invalid JSON returned from {base}/models") from exc

    ids = [m.get("id") for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]
    for pref in PREFERRED_9ROUTER_MODELS:
        if pref in ids:
            return pref
    return ids[0] if ids else "SAIF"


def parse_llm_response(raw_res: str) -> str:
    """Parse either SSE streaming chunks or standard OpenAI chat completion JSON."""
    text = raw_res.strip()
    if not text:
        raise LLMError("Empty response received from LLM endpoint.")

    if "data: {" in text:
        content_parts: list[str] = []
        for raw_line in text.split("\n"):
            line = raw_line.strip()
            if not line.startswith("data: "):
                continue
            payload = line[6:].strip()
            if payload == "[DONE]":
                continue
            try:
                chunk = json.loads(payload)
            except json.JSONDecodeError:
                continue
            choices = chunk.get("choices") or []
            if not choices:
                continue
            delta = choices[0].get("delta") or {}
            if isinstance(delta.get("content"), str):
                content_parts.append(delta["content"])
            else:
                msg = choices[0].get("message") or {}
                if isinstance(msg.get("content"), str):
                    content_parts.append(msg["content"])
        joined = "".join(content_parts).strip()
        if not joined:
            raise LLMError("SSE stream contained no text content.")
        return joined

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError("LLM endpoint returned invalid JSON response.") from exc

    if isinstance(parsed, dict) and "error" in parsed:
        err = parsed["error"]
        msg = err.get("message") if isinstance(err, dict) else str(err)
        raise LLMError(f"LLM API error: {msg}")

    try:
        content = parsed["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LLMError("Unexpected response schema from LLM endpoint.") from exc

    if not isinstance(content, str) or not content.strip():
        raise LLMError("LLM returned empty message content.")
    return content.strip()


def call_llm(prompt: str, vault_root: Path | None = None) -> str:
    """Execute a chat completion request using the resolved LLM provider."""
    cfg = resolve_llm_config(vault_root)
    base = cfg["base_url"]
    key = cfg["api_key"]
    model = cfg["model"]
    if model == "auto":
        model = pick_model(base, key)

    payload = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.2,
        }
    ).encode("utf-8")

    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"

    req = urllib.request.Request(base + "/chat/completions", data=payload, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw_res = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace").strip()
            if err_body:
                err_json = json.loads(err_body)
                if isinstance(err_json, dict) and isinstance(err_json.get("error"), dict):
                    detail = f": {err_json['error'].get('message', '')}"
        except Exception:
            detail = ""
        raise LLMError(f"LLM request failed ({cfg['provider']}, HTTP {exc.code}){detail}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise LLMError(f"Could not connect to {cfg['provider']} endpoint ({base}): {exc}") from exc

    return parse_llm_response(raw_res)


def _build_note_lookup(notes: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    lookup: dict[str, list[dict[str, Any]]] = {}
    for note in notes:
        keys = {
            note["stem"].lower(),
            note["path"].lower(),
            note["path"][:-3].lower() if note["path"].lower().endswith(".md") else note["path"].lower(),
            *(alias.lower() for alias in note["aliases"]),
        }
        for k in keys:
            lookup.setdefault(k, []).append(note)
    return lookup


def _resolve_target(target: str, lookup: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    norm = target.strip().lower()
    if norm.endswith(".md"):
        candidates = lookup.get(norm) or lookup.get(norm[:-3]) or []
    else:
        candidates = lookup.get(norm) or []
    return candidates


def validate_vault(vault_root: Path | None = None) -> dict[str, Any]:
    """Validate vault frontmatter, headings, wikilinks, stem uniqueness, and Index.md reachability."""
    root = Path(vault_root) if vault_root is not None else VAULT_ROOT
    notes = load_notes(root)
    errors: list[str] = []
    warnings: list[str] = []

    stems_map: dict[str, list[str]] = {}
    for note in notes:
        stems_map.setdefault(note["stem"].lower(), []).append(note["path"])

    for stem_lower, paths in sorted(stems_map.items()):
        if len(paths) > 1:
            errors.append(f"Duplicate note stem '{stem_lower}': {', '.join(paths)}")

    lookup = _build_note_lookup(notes)
    incoming_from_notes: set[str] = set()
    indexed_paths: set[str] = set()
    total_links = 0

    for note in notes:
        fm = note["frontmatter"]
        path = note["path"]
        if not fm:
            errors.append(f"Missing YAML frontmatter: {path}")
        else:
            if not str(fm.get("title") or "").strip():
                errors.append(f"Missing frontmatter 'title': {path}")
            if not str(fm.get("category") or "").strip():
                errors.append(f"Missing frontmatter 'category': {path}")
            tags = _ensure_list(fm.get("tags"))
            if not tags:
                errors.append(f"Missing or empty frontmatter 'tags': {path}")

        if not note["body"].strip():
            errors.append(f"Empty note body: {path}")
        elif not _first_h1(note["body"]):
            errors.append(f"Missing H1 heading (# Title): {path}")

        for link in note["links"]:
            total_links += 1
            matched = _resolve_target(link, lookup)
            if not matched:
                errors.append(f"Broken wikilink [[{link}]] in {path}")
            else:
                for target_note in matched:
                    if target_note["path"] != path:
                        incoming_from_notes.add(target_note["path"])

    index_path = root / "Index.md"
    if not index_path.is_file():
        warnings.append("Index.md not found in vault root")
    else:
        index_links = extract_wikilinks(index_path.read_text(encoding="utf-8"))
        for link in index_links:
            total_links += 1
            matched = _resolve_target(link, lookup)
            if not matched:
                errors.append(f"Broken wikilink [[{link}]] in Index.md")
            else:
                for target_note in matched:
                    indexed_paths.add(target_note["path"])

    for note in notes:
        path = note["path"]
        if path not in indexed_paths:
            warnings.append(f"Note missing from Index.md: {path}")
        if path not in indexed_paths and path not in incoming_from_notes:
            warnings.append(f"Orphan note (no incoming links): {path}")

    chunks_count = len(load_chunks(root))
    return {
        "ok": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "stats": {
            "notes": len(notes),
            "chunks": chunks_count,
            "links": total_links,
        },
    }


def build_rag_prompt(query: str, hits: list[dict[str, Any]]) -> str:
    ctx = "\n\n".join(f"SOURCE: {h['file']}\n{h['text']}" for h in hits)
    return (
        f"VAULT CONTEXT:\n{ctx}\n\n"
        f"USER QUESTION:\n{query}\n\n"
        "Answer with citations like [Frameworks/First-Principles.md]."
    )


def find_note(identifier: str, vault_root: Path | None = None) -> dict[str, Any] | None:
    """Resolve a note strictly by relative path, stem, or alias against known vault notes."""
    ident = identifier.strip()
    if not ident or ident.startswith("/") or ".." in Path(ident).parts:
        return None
    notes = load_notes(vault_root)
    lookup = _build_note_lookup(notes)
    matches = _resolve_target(ident, lookup)
    if len(matches) == 1:
        return matches[0]
    norm = ident.lower()
    for note in notes:
        if note["path"].lower() == norm:
            return note
    return matches[0] if matches else None


def ask(query: str, k: int = 4, vault_root: Path | None = None, tag: str | None = None, category: str | None = None) -> tuple[str, list[dict[str, Any]]]:
    """Retrieve context and query the configured LLM; returns (answer, hits)."""
    hits = retrieve(query, k=k, vault_root=vault_root, tag=tag, category=category)
    if not hits:
        return "No vault context found. Fastest next action: add a note for this topic.", []
    prompt = build_rag_prompt(query, hits)
    answer = call_llm(prompt, vault_root=vault_root)
    return answer, hits


def _print_search_results(hits: list[dict[str, Any]], as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(hits, ensure_ascii=False, indent=2))
        return
    if not hits:
        print("No matching vault chunks found.")
        return
    for h in hits:
        print(f"\n## {h['file']} (score: {h['score']})\n{h['text'][:700]}")


def _print_notes_list(notes: list[dict[str, Any]], as_json: bool = False) -> None:
    if as_json:
        summary = [
            {
                "path": n["path"],
                "stem": n["stem"],
                "title": n["title"],
                "category": n["category"],
                "tags": n["tags"],
                "words": n["words"],
            }
            for n in notes
        ]
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return
    if not notes:
        print("No notes found.")
        return
    for n in notes:
        tags_str = ", ".join(n["tags"])
        print(f"- {n['path']} | {n['title']} [{n['category']}] ({tags_str})")


def _print_validation(report: dict[str, Any], as_json: bool = False) -> None:
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    stats = report["stats"]
    print(f"Vault validation: {'OK' if report['ok'] else 'FAILED'} "
          f"({stats['notes']} notes, {stats['chunks']} chunks, {stats['links']} links)")
    for err in report["errors"]:
        print(f"  [ERROR] {err}")
    for warn in report["warnings"]:
        print(f"  [WARN]  {warn}")


def _chat_help() -> str:
    return (
        "Commands:\n"
        "  /search <query>   BM25 offline search\n"
        "  /ask <query>      Force RAG LLM answer\n"
        "  /list [tag]       List vault notes (optionally filter by tag)\n"
        "  /show <note>      Show full note by stem or path\n"
        "  /validate         Validate vault health\n"
        "  /help             Show this help\n"
        "  /quit, /exit      Exit chat\n"
        "  <text>            Ask RAG mentor (auto-falls back to offline search if unconfigured)"
    )


def run_chat(vault_root: Path | None = None, top_k: int = 4) -> int:
    """Run an interactive REPL over the second brain."""
    root = Path(vault_root) if vault_root is not None else VAULT_ROOT
    print("Elon Musk Second Brain REPL. Type /help for commands, /quit to exit.")
    while True:
        try:
            line = input("brain> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            return 0
        if not line:
            continue
        if line in {"/quit", "/exit"}:
            return 0
        if line == "/help":
            print(_chat_help())
            continue
        if line == "/validate":
            _print_validation(validate_vault(root))
            continue
        if line == "/list" or line.startswith("/list "):
            tag = line[5:].strip() or None
            notes = load_notes(root)
            if tag:
                notes = [n for n in notes if any(t.lower() == tag.lower() for t in n["tags"])]
            _print_notes_list(notes)
            continue
        if line.startswith("/show "):
            ident = line[6:].strip()
            note = find_note(ident, root)
            if not note:
                print(f"Note not found: {ident}")
            else:
                print(note["raw"])
            continue
        if line.startswith("/search "):
            q = line[8:].strip()
            _print_search_results(retrieve(q, k=top_k, vault_root=root))
            continue

        forced_ask = line.startswith("/ask ")
        query = line[5:].strip() if forced_ask else line
        if not query:
            print("Provide a question.")
            continue

        try:
            answer, hits = ask(query, k=top_k, vault_root=root)
            print(answer)
            if hits:
                sources = ", ".join(dict.fromkeys(h["file"] for h in hits))
                print(f"\nSources: {sources}")
        except (ConfigError, LLMError) as exc:
            print(f"[LLM unavailable: {exc}]")
            if not forced_ask:
                print("Showing top offline BM25 matches instead:")
                _print_search_results(retrieve(query, k=top_k, vault_root=root))


def _format_inline_markdown(escaped_text: str, note_map: dict[str, dict[str, str]]) -> str:
    """Apply safe inline formatting to HTML-escaped text."""
    code_spans: list[str] = []

    def _stash_code(match: re.Match[str]) -> str:
        code_spans.append(f"<code>{match.group(1)}</code>")
        return f"\x00CODE{len(code_spans) - 1}\x00"

    text = re.sub(r"`([^`]+)`", _stash_code, escaped_text)

    def _replace_wikilink(match: re.Match[str]) -> str:
        raw_inner = html.unescape(match.group(1))
        parts = raw_inner.split("|", 1)
        target_part = parts[0].split("#", 1)[0].strip()
        display_text = parts[1].strip() if len(parts) > 1 and parts[1].strip() else target_part
        target_key = target_part[:-3].lower() if target_part.lower().endswith(".md") else target_part.lower()
        target_info = note_map.get(target_key) or note_map.get(target_part.lower())
        if target_info:
            href_path = urllib.parse.quote(target_info["path"], safe="/")
            escaped_path = html.escape(target_info["path"], quote=True)
            escaped_label = html.escape(display_text, quote=True)
            return f'<a href="#note={href_path}" class="wikilink" data-note="{escaped_path}">{escaped_label}</a>'
        escaped_label = html.escape(display_text, quote=True)
        return f'<span class="wikilink missing" title="Unresolved note">{escaped_label}</span>'

    text = re.sub(r"\[\[([^\[\]]+)\]\]", _replace_wikilink, text)

    def _replace_ext_link(match: re.Match[str]) -> str:
        label = match.group(1)
        url = html.unescape(match.group(2)).strip()
        if url.startswith(("http://", "https://")):
            safe_url = html.escape(url, quote=True)
            return f'<a href="{safe_url}" target="_blank" rel="noopener noreferrer">{label}</a>'
        return label

    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", _replace_ext_link, text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)", r"<em>\1</em>", text)

    for idx, code_html in enumerate(code_spans):
        text = text.replace(f"\x00CODE{idx}\x00", code_html)
    return text


def render_markdown_html(md_text: str, note_map: dict[str, dict[str, str]] | None = None) -> str:
    """Safely render Markdown (with HTML escaping and Obsidian wikilinks) into HTML."""
    resolved_map = note_map or {}
    lines = md_text.replace("\r\n", "\n").split("\n")
    out: list[str] = []
    in_code = False
    code_lines: list[str] = []
    list_type: str | None = None
    para_lines: list[str] = []

    def _flush_para() -> None:
        if para_lines:
            joined = " ".join(para_lines)
            out.append(f"<p>{_format_inline_markdown(html.escape(joined, quote=True), resolved_map)}</p>")
            para_lines.clear()

    def _close_list() -> None:
        nonlocal list_type
        if list_type:
            out.append(f"</{list_type}>")
            list_type = None

    for raw_line in lines:
        stripped = raw_line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            _flush_para()
            _close_list()
            if not in_code:
                in_code = True
                code_lines = []
            else:
                in_code = False
                escaped_code = html.escape("\n".join(code_lines), quote=True)
                out.append(f"<pre><code>{escaped_code}</code></pre>")
            continue

        if in_code:
            code_lines.append(raw_line)
            continue

        if not stripped:
            _flush_para()
            _close_list()
            continue

        if re.match(r"^-{3,}$|^\*{3,}$", stripped):
            _flush_para()
            _close_list()
            out.append("<hr>")
            continue

        heading_match = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if heading_match:
            _flush_para()
            _close_list()
            level = len(heading_match.group(1))
            content = _format_inline_markdown(html.escape(heading_match.group(2), quote=True), resolved_map)
            out.append(f"<h{level}>{content}</h{level}>")
            continue

        if stripped.startswith("> "):
            _flush_para()
            _close_list()
            content = _format_inline_markdown(html.escape(stripped[2:], quote=True), resolved_map)
            out.append(f"<blockquote>{content}</blockquote>")
            continue

        task_match = re.match(r"^[-*]\s+\[( |x|X)\]\s+(.+)$", stripped)
        if task_match:
            _flush_para()
            if list_type != "ul":
                _close_list()
                list_type = "ul"
                out.append('<ul class="task-list">')
            checked = " checked" if task_match.group(1).lower() == "x" else ""
            content = _format_inline_markdown(html.escape(task_match.group(2), quote=True), resolved_map)
            out.append(f'<li><input type="checkbox" disabled{checked}> {content}</li>')
            continue

        ul_match = re.match(r"^[-*]\s+(.+)$", stripped)
        if ul_match:
            _flush_para()
            if list_type != "ul":
                _close_list()
                list_type = "ul"
                out.append("<ul>")
            content = _format_inline_markdown(html.escape(ul_match.group(1), quote=True), resolved_map)
            out.append(f"<li>{content}</li>")
            continue

        ol_match = re.match(r"^\d+\.\s+(.+)$", stripped)
        if ol_match:
            _flush_para()
            if list_type != "ol":
                _close_list()
                list_type = "ol"
                out.append("<ol>")
            content = _format_inline_markdown(html.escape(ol_match.group(1), quote=True), resolved_map)
            out.append(f"<li>{content}</li>")
            continue

        _close_list()
        para_lines.append(stripped)

    if in_code:
        escaped_code = html.escape("\n".join(code_lines), quote=True)
        out.append(f"<pre><code>{escaped_code}</code></pre>")
    _flush_para()
    _close_list()
    return "\n".join(out)


def _build_render_note_map(notes: list[dict[str, Any]]) -> dict[str, dict[str, str]]:
    note_map: dict[str, dict[str, str]] = {}
    for note in notes:
        info = {"path": note["path"], "title": note["title"]}
        keys = {
            note["stem"].lower(),
            note["path"].lower(),
            note["path"][:-3].lower() if note["path"].lower().endswith(".md") else note["path"].lower(),
            *(alias.lower() for alias in note["aliases"]),
        }
        for key in keys:
            note_map[key] = info
    return note_map


WEB_READER_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Elon Musk Second Brain</title>
  <style>
    :root {
      --bg: #0b0e14;
      --panel: #111622;
      --panel-2: #171e2e;
      --border: #253047;
      --text: #e6edf7;
      --muted: #8b9bb4;
      --accent: #38bdf8;
      --accent-2: #f59e0b;
      --ok: #22c55e;
      --err: #ef4444;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: var(--bg); color: var(--text); height: 100vh; display: grid;
      grid-template-columns: 300px 1fr 340px; grid-template-rows: 54px 1fr;
    }
    header {
      grid-column: 1 / -1; background: var(--panel); border-bottom: 1px solid var(--border);
      display: flex; align-items: center; justify-content: space-between; padding: 0 18px; gap: 12px;
    }
    .brand { font-weight: 700; letter-spacing: 0.3px; display: flex; align-items: center; gap: 10px; }
    .badge { font-size: 12px; padding: 3px 9px; border-radius: 999px; border: 1px solid var(--border); background: var(--panel-2); }
    .badge.ok { color: var(--ok); border-color: rgba(34,197,94,.4); }
    .badge.err { color: var(--err); border-color: rgba(239,68,68,.4); }
    .search-wrap { flex: 1; max-width: 480px; }
    input, textarea {
      width: 100%; background: var(--bg); color: var(--text); border: 1px solid var(--border);
      border-radius: 8px; padding: 8px 11px; font: inherit;
    }
    input:focus, textarea:focus { outline: none; border-color: var(--accent); }
    aside {
      background: var(--panel); border-right: 1px solid var(--border); overflow-y: auto; padding: 14px;
    }
    main { overflow-y: auto; padding: 28px 36px; line-height: 1.65; }
    .ask-pane {
      background: var(--panel); border-left: 1px solid var(--border); padding: 14px; display: flex;
      flex-direction: column; gap: 10px; overflow-y: auto;
    }
    .cat-title {
      font-size: 11px; text-transform: uppercase; letter-spacing: .08em; color: var(--muted);
      margin: 16px 0 6px;
    }
    .note-btn {
      width: 100%; text-align: left; background: transparent; border: 1px solid transparent;
      color: var(--text); padding: 7px 10px; border-radius: 7px; cursor: pointer; font-size: 14px;
    }
    .note-btn:hover, .note-btn.active { background: var(--panel-2); border-color: var(--border); color: var(--accent); }
    .pills { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 10px; }
    .pill {
      font-size: 11px; padding: 3px 8px; border-radius: 999px; background: var(--panel-2);
      border: 1px solid var(--border); color: var(--muted); cursor: pointer;
    }
    .pill.active { color: var(--bg); background: var(--accent); border-color: var(--accent); }
    article h1 { margin-top: 0; font-size: 28px; border-bottom: 1px solid var(--border); padding-bottom: 10px; }
    article h2 { color: var(--accent); margin-top: 26px; font-size: 19px; }
    article code { background: var(--panel-2); padding: 2px 6px; border-radius: 5px; font-size: 0.9em; }
    article pre { background: var(--panel-2); padding: 12px; border-radius: 8px; overflow-x: auto; border: 1px solid var(--border); }
    article blockquote { border-left: 3px solid var(--accent-2); margin: 12px 0; padding: 4px 12px; color: var(--muted); }
    a.wikilink { color: var(--accent); text-decoration: none; border-bottom: 1px dashed rgba(56,189,248,.5); }
    a.wikilink:hover { border-bottom-style: solid; }
    .wikilink.missing { color: var(--err); text-decoration: line-through; }
    .meta-bar { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 16px; color: var(--muted); font-size: 13px; }
    button.primary {
      background: var(--accent); color: #05131f; border: none; border-radius: 8px;
      padding: 8px 12px; font-weight: 600; cursor: pointer;
    }
    .card {
      background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px; padding: 10px;
      font-size: 13px; white-space: pre-wrap;
    }
    .hit { cursor: pointer; margin-bottom: 8px; }
    .hit:hover { border-color: var(--accent); }
    @media (max-width: 980px) {
      body { grid-template-columns: 1fr; grid-template-rows: auto; height: auto; }
      aside, .ask-pane { border: none; border-top: 1px solid var(--border); }
    }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <span>Elon Musk Second Brain</span>
      <span id="healthBadge" class="badge">Checking...</span>
    </div>
    <div class="search-wrap">
      <input id="searchInput" type="search" placeholder="BM25 search (e.g. first principles, idiot index)...">
    </div>
  </header>
  <aside>
    <div class="pills" id="tagPills"></div>
    <div id="sidebarNotes"></div>
  </aside>
  <main>
    <div id="metaBar" class="meta-bar"></div>
    <article id="noteContent"><p>Select a note from the left sidebar or search above.</p></article>
  </main>
  <section class="ask-pane">
    <strong>Ask Second Brain (RAG)</strong>
    <textarea id="askInput" rows="3" placeholder="Tanyakan strategi, eksekusi, atau first principles..."></textarea>
    <button id="askBtn" class="primary">Ask</button>
    <div id="askOutput" class="card">Ready. Offline BM25 search works even without an LLM key.</div>
    <div id="searchHits"></div>
  </section>
  <script>
    let allNotes = [];
    let activeTag = '';
    let activePath = '';

    async function fetchJson(url, opts) {
      const res = await fetch(url, opts);
      return { status: res.status, data: await res.json() };
    }

    function renderSidebar() {
      const container = document.getElementById('sidebarNotes');
      const filtered = activeTag ? allNotes.filter(n => n.tags.includes(activeTag)) : allNotes;
      const groups = {};
      for (const n of filtered) {
        (groups[n.category] = groups[n.category] || []).push(n);
      }
      container.innerHTML = '';
      for (const [cat, items] of Object.entries(groups)) {
        const h = document.createElement('div');
        h.className = 'cat-title';
        h.textContent = cat;
        container.appendChild(h);
        for (const n of items) {
          const btn = document.createElement('button');
          btn.className = 'note-btn' + (n.path === activePath ? ' active' : '');
          btn.textContent = n.title;
          btn.onclick = () => loadNote(n.path);
          container.appendChild(btn);
        }
      }
    }

    function renderTags() {
      const tags = [...new Set(allNotes.flatMap(n => n.tags))].sort();
      const wrap = document.getElementById('tagPills');
      wrap.innerHTML = '';
      const allBtn = document.createElement('span');
      allBtn.className = 'pill' + (!activeTag ? ' active' : '');
      allBtn.textContent = 'all';
      allBtn.onclick = () => { activeTag = ''; renderTags(); renderSidebar(); };
      wrap.appendChild(allBtn);
      for (const t of tags) {
        const p = document.createElement('span');
        p.className = 'pill' + (activeTag === t ? ' active' : '');
        p.textContent = t;
        p.onclick = () => { activeTag = activeTag === t ? '' : t; renderTags(); renderSidebar(); };
        wrap.appendChild(p);
      }
    }

    async function loadNote(path) {
      const { status, data } = await fetchJson('/api/note?path=' + encodeURIComponent(path));
      if (status !== 200) return;
      activePath = data.path;
      location.hash = 'note=' + encodeURIComponent(data.path);
      document.getElementById('metaBar').textContent =
        `${data.path} • ${data.category} • ${data.words} words • tags: ${data.tags.join(', ')}`;
      const article = document.getElementById('noteContent');
      article.innerHTML = data.html;
      article.querySelectorAll('a.wikilink').forEach(a => {
        a.onclick = (e) => { e.preventDefault(); loadNote(a.dataset.note); };
      });
      renderSidebar();
    }

    let searchTimer;
    document.getElementById('searchInput').oninput = (e) => {
      clearTimeout(searchTimer);
      const q = e.target.value.trim();
      searchTimer = setTimeout(async () => {
        const hitsBox = document.getElementById('searchHits');
        if (!q) { hitsBox.innerHTML = ''; return; }
        const { data } = await fetchJson('/api/search?k=6&q=' + encodeURIComponent(q));
        hitsBox.innerHTML = '';
        for (const h of data.hits || []) {
          const card = document.createElement('div');
          card.className = 'card hit';
          const title = document.createElement('strong');
          title.textContent = `${h.title} (${h.section}) [${h.score}]`;
          const snippet = document.createElement('div');
          snippet.textContent = h.text.slice(0, 180);
          card.appendChild(title);
          card.appendChild(snippet);
          card.onclick = () => loadNote(h.file);
          hitsBox.appendChild(card);
        }
      }, 150);
    };

    document.getElementById('askBtn').onclick = async () => {
      const q = document.getElementById('askInput').value.trim();
      const out = document.getElementById('askOutput');
      if (!q) return;
      out.textContent = 'Thinking...';
      const { status, data } = await fetchJson('/api/ask', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query: q })
      });
      if (status === 200) {
        const srcs = (data.sources || []).join(', ');
        out.textContent = data.answer + (srcs ? `\n\nSources: ${srcs}` : '');
      } else {
        out.textContent = `Offline / Error: ${data.error}\nTop matches: ${(data.sources || []).join(', ')}`;
      }
    };

    async function init() {
      const [notesRes, valRes] = await Promise.all([fetchJson('/api/notes'), fetchJson('/api/validate')]);
      allNotes = notesRes.data || [];
      const badge = document.getElementById('healthBadge');
      const v = valRes.data;
      badge.className = 'badge ' + (v.ok ? 'ok' : 'err');
      badge.textContent = `${v.ok ? 'Healthy' : 'Errors'} • ${v.stats.notes} notes`;
      renderTags();
      renderSidebar();
      const hashMatch = location.hash.match(/^#note=(.+)$/);
      if (hashMatch) {
        await loadNote(decodeURIComponent(hashMatch[1]));
      } else if (allNotes.length) {
        await loadNote(allNotes[0].path);
      }
    }
    init();
  </script>
</body>
</html>
"""


def create_server(
    vault_root: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
    quiet: bool = False,
) -> http.server.ThreadingHTTPServer:
    """Create a stdlib ThreadingHTTPServer serving the local Second Brain web reader."""
    root = Path(vault_root) if vault_root is not None else VAULT_ROOT

    class BrainHTTPHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            if not quiet:
                super().log_message(format, *args)

        def _send_json(self, status: int, payload: Any) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, status: int, body_text: str) -> None:
            body = body_text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            params = urllib.parse.parse_qs(parsed.query)

            if parsed.path == "/":
                self._send_html(200, WEB_READER_HTML)
                return

            if parsed.path == "/api/notes":
                notes = load_notes(root)
                summary = [
                    {
                        "path": n["path"],
                        "stem": n["stem"],
                        "title": n["title"],
                        "category": n["category"],
                        "tags": n["tags"],
                        "aliases": n["aliases"],
                        "links": n["links"],
                        "words": n["words"],
                    }
                    for n in notes
                ]
                self._send_json(200, summary)
                return

            if parsed.path == "/api/note":
                target = (params.get("path") or params.get("stem") or [""])[0]
                note = find_note(target, root)
                if not note:
                    self._send_json(404, {"error": "Note not found"})
                    return
                notes = load_notes(root)
                note_map = _build_render_note_map(notes)
                detail = {
                    "path": note["path"],
                    "stem": note["stem"],
                    "title": note["title"],
                    "category": note["category"],
                    "tags": note["tags"],
                    "aliases": note["aliases"],
                    "links": note["links"],
                    "words": note["words"],
                    "body": note["body"],
                    "html": render_markdown_html(note["body"], note_map),
                }
                self._send_json(200, detail)
                return

            if parsed.path == "/api/search":
                q = (params.get("q") or [""])[0]
                tag = (params.get("tag") or [None])[0]
                category = (params.get("category") or [None])[0]
                try:
                    k = int((params.get("k") or ["8"])[0])
                except ValueError:
                    k = 8
                hits = retrieve(q, k=k, vault_root=root, tag=tag, category=category) if q.strip() else []
                self._send_json(200, {"query": q, "hits": hits})
                return

            if parsed.path == "/api/validate":
                self._send_json(200, validate_vault(root))
                return

            self._send_json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/api/ask":
                self._send_json(404, {"error": "Not found"})
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self._send_json(400, {"error": "Invalid Content-Length"})
                return
            if length <= 0 or length > 65536:
                self._send_json(400, {"error": "Invalid request body size"})
                return

            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                self._send_json(400, {"error": "Invalid JSON payload"})
                return

            query = str(body.get("query") or "").strip() if isinstance(body, dict) else ""
            if not query:
                self._send_json(400, {"error": "Query cannot be empty"})
                return

            hits = retrieve(query, k=4, vault_root=root)
            sources = list(dict.fromkeys(h["file"] for h in hits))
            if not hits:
                self._send_json(200, {"answer": "No vault context found for this query.", "sources": []})
                return

            try:
                answer = call_llm(build_rag_prompt(query, hits), vault_root=root)
                self._send_json(200, {"answer": answer, "sources": sources})
            except (ConfigError, LLMError) as exc:
                self._send_json(503, {"error": str(exc), "sources": sources})

    return http.server.ThreadingHTTPServer((host, port), BrainHTTPHandler)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Elon Musk Second Brain CLI (BM25 search, RAG mentor, vault validator, REPL, web reader)."
    )
    parser.add_argument("--search", action="store_true", help="Offline BM25 search across vault notes")
    parser.add_argument("--list", action="store_true", help="List all vault notes")
    parser.add_argument("--show", metavar="NOTE", help="Display full content of a note by stem or path")
    parser.add_argument("--validate", action="store_true", help="Validate frontmatter, links, and Index.md")
    parser.add_argument("--strict", action="store_true", help="With --validate, fail on warnings too")
    parser.add_argument("--chat", "-i", "--interactive", action="store_true", help="Start interactive REPL")
    parser.add_argument("--serve", action="store_true", help="Start local web reader UI")
    parser.add_argument("--host", default="127.0.0.1", help="Web reader bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Web reader port (default: 8765)")
    parser.add_argument("--top-k", type=int, default=4, help="Number of chunks to retrieve (default: 4)")
    parser.add_argument("--tag", help="Filter notes or search results by tag")
    parser.add_argument("--category", help="Filter notes or search results by category")
    parser.add_argument("--json", action="store_true", help="Output JSON for supported commands")
    parser.add_argument("--vault", type=Path, default=VAULT_ROOT, help="Override vault root directory")
    parser.add_argument("query", nargs="*", help="Search query or question for RAG mentor")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    vault_root = args.vault.resolve()

    if args.validate:
        report = validate_vault(vault_root)
        _print_validation(report, as_json=args.json)
        if not report["ok"] or (args.strict and report["warnings"]):
            return 1
        return 0

    if args.list:
        notes = load_notes(vault_root)
        if args.tag:
            notes = [n for n in notes if any(t.lower() == args.tag.lower() for t in n["tags"])]
        if args.category:
            notes = [n for n in notes if n["category"].lower() == args.category.lower()]
        _print_notes_list(notes, as_json=args.json)
        return 0

    if args.show:
        note = find_note(args.show, vault_root)
        if not note:
            print(f"Error: note not found: {args.show}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps({k: v for k, v in note.items() if k != "raw"}, ensure_ascii=False, indent=2))
        else:
            print(note["raw"], end="" if note["raw"].endswith("\n") else "\n")
        return 0

    if args.serve:
        server = create_server(vault_root=vault_root, host=args.host, port=args.port)
        actual_port = server.server_address[1]
        print(f"Serving Elon Musk Second Brain at http://{args.host}:{actual_port}")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("\nShutting down server.")
        finally:
            server.server_close()
        return 0

    if args.chat:
        return run_chat(vault_root=vault_root, top_k=args.top_k)

    query = " ".join(args.query).strip()
    if args.search:
        if not query:
            print("Error: --search requires a query.", file=sys.stderr)
            return 1
        hits = retrieve(query, k=args.top_k, vault_root=vault_root, tag=args.tag, category=args.category)
        _print_search_results(hits, as_json=args.json)
        return 0

    if not query:
        parser.print_help()
        return 1

    try:
        answer, hits = ask(query, k=args.top_k, vault_root=vault_root, tag=args.tag, category=args.category)
        if args.json:
            print(json.dumps({"answer": answer, "sources": [h["file"] for h in hits]}, ensure_ascii=False, indent=2))
        else:
            print(answer)
        return 0
    except (ConfigError, LLMError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
