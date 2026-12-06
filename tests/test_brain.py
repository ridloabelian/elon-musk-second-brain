#!/usr/bin/env python3
"""Stdlib unittest suite for brain.py and the Elon Musk Second Brain vault."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import brain  # noqa: E402


class TestParsing(unittest.TestCase):
    def test_parse_frontmatter_inline_and_multiline_lists(self) -> None:
        raw_inline = (
            "---\n"
            "title: First Principles Thinking\n"
            "category: framework\n"
            "tags: [mental-model, core, first-principles]\n"
            "aliases: [First Principles, Fisika Berpikir]\n"
            "---\n\n"
            "# First Principles Thinking\n\nBody text.\n"
        )
        meta, body = brain.parse_frontmatter(raw_inline)
        self.assertEqual(meta["title"], "First Principles Thinking")
        self.assertEqual(meta["category"], "framework")
        self.assertEqual(meta["tags"], ["mental-model", "core", "first-principles"])
        self.assertEqual(meta["aliases"], ["First Principles", "Fisika Berpikir"])
        self.assertTrue(body.startswith("# First Principles Thinking"))

        raw_multiline = (
            "---\n"
            'title: "Quoted Title"\n'
            "category: principle\n"
            "tags:\n"
            "  - cost\n"
            "  - engineering\n"
            "---\n"
            "# Quoted Title\n"
        )
        meta2, body2 = brain.parse_frontmatter(raw_multiline)
        self.assertEqual(meta2["title"], "Quoted Title")
        self.assertEqual(meta2["tags"], ["cost", "engineering"])
        self.assertEqual(body2.strip(), "# Quoted Title")

    def test_parse_frontmatter_missing(self) -> None:
        raw = "# Plain Markdown\n\nNo frontmatter here.\n"
        meta, body = brain.parse_frontmatter(raw)
        self.assertEqual(meta, {})
        self.assertEqual(body, raw)

    def test_extract_wikilinks_variants_and_ignores_fenced_code(self) -> None:
        text = (
            "See [[First-Principles]], [[The-Algorithm|5 Steps]], and [[Idiot-Index#Formula]].\n"
            "```markdown\n"
            "Do not parse [[Fake-Code-Link]] inside fenced block.\n"
            "```\n"
            "Also [[Daily-Routine#Checklist|Daily]].\n"
        )
        links = brain.extract_wikilinks(text)
        self.assertEqual(
            links,
            ["First-Principles", "The-Algorithm", "Idiot-Index", "Daily-Routine"],
        )


class TestRetrievalAndValidation(unittest.TestCase):
    def test_bm25_ranking_on_real_vault(self) -> None:
        hits_fp = brain.retrieve("first principles", k=4, vault_root=REPO_ROOT)
        self.assertTrue(hits_fp)
        self.assertEqual(hits_fp[0]["file"], "Frameworks/First-Principles.md")

        hits_idiot = brain.retrieve("idiot index raw material", k=4, vault_root=REPO_ROOT)
        self.assertTrue(hits_idiot)
        self.assertEqual(hits_idiot[0]["file"], "Principles/Idiot-Index.md")

        hits_tb = brain.retrieve("timeboxing parkinson", k=4, vault_root=REPO_ROOT)
        self.assertTrue(hits_tb)
        self.assertEqual(hits_tb[0]["file"], "Routine/Timeboxing.md")

    def test_index_excluded_and_filters_work(self) -> None:
        notes = brain.load_notes(REPO_ROOT)
        paths = {n["path"] for n in notes}
        self.assertEqual(len(notes), 15)
        self.assertNotIn("Index.md", paths)
        self.assertNotIn("README.md", paths)

        hits_cat = brain.retrieve("execution", k=10, vault_root=REPO_ROOT, category="routine")
        self.assertTrue(all(h["category"] == "routine" for h in hits_cat))

        hits_tag = brain.retrieve("raw material", k=10, vault_root=REPO_ROOT, tag="cost")
        self.assertTrue(hits_tag)
        self.assertTrue(all("cost" in [t.lower() for t in h["tags"]] for h in hits_tag))

    def test_validate_real_vault_passes_cleanly(self) -> None:
        report = brain.validate_vault(REPO_ROOT)
        self.assertTrue(report["ok"], f"Errors: {report['errors']}")
        self.assertEqual(report["errors"], [])
        self.assertEqual(report["warnings"], [])
        self.assertEqual(report["stats"]["notes"], 15)

    def test_validate_temp_vault_catches_errors_and_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vroot = Path(tmp)
            (vroot / "Frameworks").mkdir()
            (vroot / "Principles").mkdir()

            (vroot / "Index.md").write_text("# Index\n- [[Good]]\n", encoding="utf-8")
            (vroot / "Frameworks" / "Good.md").write_text(
                "---\ntitle: Good\ncategory: framework\ntags: [core]\n---\n\n# Good\n\nLink [[Missing-Target]].\n",
                encoding="utf-8",
            )
            (vroot / "Principles" / "NoFrontmatter.md").write_text(
                "# No Frontmatter\n\nOrphan note without frontmatter.\n",
                encoding="utf-8",
            )
            (vroot / "Principles" / "Good.md").write_text(
                "---\ntitle: Duplicate Stem\ncategory: principle\ntags: [dup]\n---\n\n# Dup\n\nText.\n",
                encoding="utf-8",
            )

            report = brain.validate_vault(vroot)
            self.assertFalse(report["ok"])
            joined_errors = "\n".join(report["errors"])
            joined_warnings = "\n".join(report["warnings"])
            self.assertIn("Broken wikilink [[Missing-Target]]", joined_errors)
            self.assertIn("Missing YAML frontmatter", joined_errors)
            self.assertIn("Duplicate note stem 'good'", joined_errors)
            self.assertIn("Orphan note", joined_warnings)


class TestLLMConfigAndParsing(unittest.TestCase):
    PROVIDER_ENV_KEYS = (
        "BRAIN_API_KEY",
        "BRAIN_BASE_URL",
        "BRAIN_MODEL",
        "KIMI_API_KEY",
        "KIMI_BASE_URL",
        "KIMI_MODEL",
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_MODEL",
        "LOCAL_9ROUTER_KEY",
        "LOCAL_9ROUTER_BASE",
        "LOCAL_9ROUTER_MODEL",
        "API_KEY_SECRET",
    )

    def setUp(self) -> None:
        self._saved_env = {k: os.environ.get(k) for k in self.PROVIDER_ENV_KEYS}
        for k in self.PROVIDER_ENV_KEYS:
            os.environ.pop(k, None)

    def tearDown(self) -> None:
        for k in self.PROVIDER_ENV_KEYS:
            os.environ.pop(k, None)
            if self._saved_env[k] is not None:
                os.environ[k] = self._saved_env[k]

    def test_provider_priority_and_unconfigured_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vroot = Path(tmp)
            with self.assertRaises(brain.ConfigError):
                brain.resolve_llm_config(vroot)

            os.environ["LOCAL_9ROUTER_BASE"] = "http://127.0.0.1:20128/v1"
            cfg_9 = brain.resolve_llm_config(vroot)
            self.assertEqual(cfg_9["provider"], "9router")
            self.assertEqual(cfg_9["model"], "auto")

            os.environ["OPENAI_API_KEY"] = "sk-openai-test"
            cfg_oa = brain.resolve_llm_config(vroot)
            self.assertEqual(cfg_oa["provider"], "openai")
            self.assertEqual(cfg_oa["model"], "gpt-4o-mini")

            os.environ["KIMI_API_KEY"] = "sk-kimi-test"
            cfg_kimi = brain.resolve_llm_config(vroot)
            self.assertEqual(cfg_kimi["provider"], "kimi")
            self.assertEqual(cfg_kimi["model"], "moonshot-v1-8k")

            os.environ["BRAIN_API_KEY"] = "sk-custom"
            os.environ["BRAIN_BASE_URL"] = "https://custom.example/v1"
            os.environ["BRAIN_MODEL"] = "custom-model"
            cfg_custom = brain.resolve_llm_config(vroot)
            self.assertEqual(cfg_custom["provider"], "custom")
            self.assertEqual(cfg_custom["model"], "custom-model")

    def test_parse_llm_response_json_and_sse(self) -> None:
        json_res = json.dumps({"choices": [{"message": {"content": "Delete unnecessary steps."}}]})
        self.assertEqual(brain.parse_llm_response(json_res), "Delete unnecessary steps.")

        sse_res = (
            'data: {"choices": [{"delta": {"content": "First "}}]}\n\n'
            'data: {"choices": [{"delta": {"content": "Principles"}}]}\n\n'
            "data: [DONE]\n"
        )
        self.assertEqual(brain.parse_llm_response(sse_res), "First Principles")


class TestCLIAndWebServer(unittest.TestCase):
    def test_cli_cwd_independence_from_tmp(self) -> None:
        script = str(REPO_ROOT / "brain.py")
        val_proc = subprocess.run(
            [sys.executable, script, "--validate", "--strict"],
            cwd="/tmp",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(val_proc.returncode, 0, val_proc.stderr)
        self.assertIn("Vault validation: OK", val_proc.stdout)

        search_proc = subprocess.run(
            [sys.executable, script, "--search", "first principles", "--json"],
            cwd="/tmp",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(search_proc.returncode, 0, search_proc.stderr)
        hits = json.loads(search_proc.stdout)
        self.assertTrue(hits)
        self.assertEqual(hits[0]["file"], "Frameworks/First-Principles.md")

    def test_web_reader_endpoints_xss_and_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vroot = Path(tmp)
            (vroot / "Frameworks").mkdir()
            (vroot / "Index.md").write_text("# Index\n- [[Demo]]\n", encoding="utf-8")
            (vroot / "Frameworks" / "Demo.md").write_text(
                "---\ntitle: Demo Note\ncategory: framework\ntags: [core]\n---\n\n"
                "# Demo Note\n\n"
                "Safe body <script>alert('xss')</script> with [[Demo]].\n",
                encoding="utf-8",
            )

            server = brain.create_server(vault_root=vroot, host="127.0.0.1", port=0, quiet=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()

            def _cleanup() -> None:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2)

            self.addCleanup(_cleanup)
            base_url = f"http://127.0.0.1:{server.server_address[1]}"

            with urllib.request.urlopen(f"{base_url}/") as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn("Elon Musk Second Brain", resp.read().decode("utf-8"))

            with urllib.request.urlopen(f"{base_url}/api/notes") as resp:
                notes = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(len(notes), 1)
                self.assertEqual(notes[0]["path"], "Frameworks/Demo.md")

            note_q = urllib.parse.quote("Frameworks/Demo.md")
            with urllib.request.urlopen(f"{base_url}/api/note?path={note_q}") as resp:
                note_data = json.loads(resp.read().decode("utf-8"))
                self.assertNotIn("<script>", note_data["html"])
                self.assertIn("&lt;script&gt;", note_data["html"])
                self.assertIn('data-note="Frameworks/Demo.md"', note_data["html"])

            with urllib.request.urlopen(f"{base_url}/api/search?q=safe+body") as resp:
                search_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(search_data["hits"])
                self.assertEqual(search_data["hits"][0]["file"], "Frameworks/Demo.md")

            with urllib.request.urlopen(f"{base_url}/api/validate") as resp:
                val_data = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(val_data["ok"])

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"{base_url}/api/note?path=../etc/passwd")
            self.assertEqual(ctx.exception.code, 404)
            ctx.exception.close()

            ask_empty = urllib.request.Request(
                f"{base_url}/api/ask",
                data=json.dumps({"query": ""}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_empty:
                urllib.request.urlopen(ask_empty)
            self.assertEqual(ctx_empty.exception.code, 400)
            ctx_empty.exception.close()


if __name__ == "__main__":
    unittest.main()
