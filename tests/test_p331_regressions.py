from __future__ import annotations

from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from app.fsbrowse import WebUIState
from app.models import OvmsController, get_spec
from app.semantic_search import hybrid_search, invalidate_semantic_search


class OvmsStatusRegressionTest(unittest.TestCase):
    def test_status_payload_has_ready_state(self):
        controller = OvmsController()
        coder = get_spec("coder")
        controller.served_spec = lambda: coder
        status = controller.status_payload()
        self.assertEqual(status["state"], "ready")
        self.assertFalse(status["switching"])
        self.assertEqual(status["loaded_id"], "coder")

    def test_nonblocking_ensure_eventually_clears_switching(self):
        controller = OvmsController()
        coder = get_spec("coder")
        state = {"served": None}
        controller.served_spec = lambda: state["served"]
        controller._launch = lambda spec, force: None

        def fake_wait(spec, timeout, generation, should_stop=None):
            time.sleep(0.05)
            state["served"] = spec
            controller._update_if_current(
                generation,
                switching=False,
                target_id=spec.id,
                message=f"준비됨 · {spec.label}",
                last_error="",
            )
            return {"ok": True, "id": spec.id, "current": True}

        controller._wait_until = fake_wait
        with patch("app.models.ovms_runtime_ready", return_value=True), \
             patch("app.models.ovms_source_from_cmdline", return_value=""):
            result = controller.ensure("coder", wait=False, timeout=2)
        self.assertTrue(result["ok"])
        self.assertTrue(controller.switching)
        deadline = time.monotonic() + 1.0
        while controller.switching and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(controller.switching)
        self.assertFalse(controller._ensure_gate.locked())
        self.assertEqual(controller.status_payload()["state"], "ready")


class KoreanSemanticRegressionTest(unittest.TestCase):
    def test_inflected_crawling_collection_query_finds_crawler_code(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "src").mkdir()
            (root / "docs").mkdir()
            (root / "src" / "crawler_engine.py").write_text(
                "class CrawlerCollector:\n"
                "    def collect_pages(self):\n"
                "        return []\n",
                encoding="utf-8",
            )
            # 한국어 문서가 lexical 후보를 독점해도 코드가 의미 후보로 복구돼야 한다.
            (root / "docs" / "guide.md").write_text(
                "크롤링하는 수집 작업 사용자 안내\n",
                encoding="utf-8",
            )
            invalidate_semantic_search(td)
            out = hybrid_search(td, "크롤링하는 수집 작업을 분석해줘", mode="hybrid", limit=20)
            paths = [str(x.get("path") or "") for x in out["items"][:6]]
            self.assertIn("src/crawler_engine.py", paths)
            self.assertEqual(out["embedding_status"], "not-configured")
            self.assertFalse(out["embedding_configured"])

    def test_inflected_database_connection_query_finds_database_code(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "app").mkdir()
            (root / "app" / "database.py").write_text(
                "class DatabaseConnectionPool:\n    def connect(self): return True\n",
                encoding="utf-8",
            )
            invalidate_semantic_search(td)
            out = hybrid_search(td, "데이터베이스에서 연결하는 처리", mode="hybrid", limit=10)
            self.assertTrue(out["items"])
            self.assertEqual(out["items"][0]["path"], "app/database.py")

    def test_embedding_status_reports_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "auth.py").write_text("class AuthService: pass\n", encoding="utf-8")
            with patch.dict("os.environ", {"LOCALCODER_EMBEDDING_BASE_URL": "http://127.0.0.1:1/v1"}), \
                 patch("app.semantic_search._embed_openai", side_effect=RuntimeError("offline")):
                out = hybrid_search(td, "사용자 인증 처리", mode="hybrid")
            self.assertEqual(out["embedding_status"], "fallback")
            self.assertFalse(out["embedding_used"])


class StateNormalizationRegressionTest(unittest.TestCase):
    def test_windows_backslash_root_uses_normalized_contract(self):
        with tempfile.TemporaryDirectory() as td:
            store = Path(td) / "state.json"
            state = WebUIState(store)
            state.remember(r"C:\\proj\\demo", "turbo")
            self.assertEqual(state.snapshot()["last_root"], "C:/proj/demo")
            state.forget(r"C:\\proj\\demo")
            self.assertEqual(state.snapshot()["recent"], [])


class SetupScriptStaticTest(unittest.TestCase):
    def test_embedding_setup_script_exists(self):
        base = Path(__file__).resolve().parents[1]
        text = (base / "SETUP-EMBEDDING.ps1").read_text(encoding="utf-8")
        self.assertIn("embeddinggemma:300m-qat-q4_0", text)
        self.assertIn("/embeddings", text)
        self.assertIn("LOCALCODER_EMBEDDING_BASE_URL", text)


if __name__ == "__main__":
    unittest.main()
