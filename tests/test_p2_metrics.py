import tempfile
import time
import unittest
from pathlib import Path

from app.agent import CodingAgent
from app.chat import transcript_from_events
from app.metrics import ModelMetricsStore
from app.tools import RepoTools


class ModelMetricsStoreTest(unittest.TestCase):
    def test_metrics_are_averaged_and_persisted(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "metrics.json"
            store = ModelMetricsStore(path)
            store.record_llm(
                "qwen38",
                {
                    "elapsed_sec": 10.0,
                    "ttft_sec": 2.0,
                    "tok_per_sec": 6.0,
                    "prompt_tokens": 100,
                    "completion_tokens": 60,
                    "finish_reason": "stop",
                },
            )
            store.record_llm(
                "qwen38",
                {
                    "elapsed_sec": 8.0,
                    "ttft_sec": 1.0,
                    "tok_per_sec": 8.0,
                    "prompt_tokens": 80,
                    "completion_tokens": 64,
                    "finish_reason": "tool_calls",
                },
            )
            store.record_job("qwen38", 30.0, "done")
            snap = store.snapshot("qwen38")
            self.assertEqual(snap["llm_calls"], 2)
            self.assertEqual(snap["avg_ttft_sec"], 1.5)
            self.assertEqual(snap["avg_tok_per_sec"], 7.0)
            self.assertEqual(snap["prompt_tokens"], 180)
            self.assertEqual(snap["completion_tokens"], 124)
            self.assertEqual(snap["job_ok"], 1)
            self.assertEqual(snap["avg_job_elapsed_sec"], 30.0)

            reloaded = ModelMetricsStore(path).snapshot("qwen38")
            self.assertEqual(reloaded["llm_calls"], 2)
            self.assertEqual(reloaded["avg_tok_per_sec"], 7.0)


class ToolTimingTest(unittest.TestCase):
    def test_tool_start_and_end_share_event_id_and_elapsed(self):
        events = []
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.py").write_text("x=1\n", encoding="utf-8")
            tools = RepoTools(root, event=events.append)
            result = tools.execute("read_file", {"path": "a.py", "start_line": 1, "end_line": 1})
            self.assertTrue(result.ok)

        start = next(e for e in events if e.get("type") == "tool_start")
        end = next(e for e in events if e.get("type") == "tool_end")
        self.assertTrue(start.get("tool_event_id"))
        self.assertEqual(start["tool_event_id"], end["tool_event_id"])
        self.assertGreaterEqual(end["elapsed_sec"], 0)

    def test_transcript_keeps_tool_timing_and_recovery_once(self):
        events = [
            {"type": "tool_start", "tool": "repo_tree", "args": {}, "tool_event_id": "a"},
            {"type": "tool_start", "tool": "read_file", "args": {"path": "x.py"}, "tool_event_id": "b"},
            {"type": "tool_end", "tool": "repo_tree", "ok": True, "tool_event_id": "a", "elapsed_sec": 0.123},
            {"type": "tool_end", "tool": "read_file", "ok": True, "tool_event_id": "b", "elapsed_sec": 1.25},
            {"type": "recovery", "kind": "truncation", "message": "잘림 복구", "attempt": 1},
            {"type": "warning", "message": "잘림 복구"},
            {"type": "agent_end", "answer": "ok"},
        ]
        items = transcript_from_events(events, "do it", "Qwen")
        step_items = [x for x in items if x.get("type") == "steps"]
        flat = [s for x in step_items for s in x.get("steps", [])]
        by_name = {s["name"]: s for s in flat if s.get("name") in {"repo_tree", "read_file"}}
        self.assertIn("0.12s", by_name["repo_tree"]["detail"])
        self.assertIn("1.2s", by_name["read_file"]["detail"])
        self.assertEqual(sum(1 for s in flat if s.get("name") == "복구"), 1)
        self.assertEqual(sum(1 for s in flat if s.get("detail") == "잘림 복구"), 1)


class AgentRecoveryStateTest(unittest.TestCase):
    def test_recovery_event_updates_agent_state_with_elapsed(self):
        events = []
        with tempfile.TemporaryDirectory() as td:
            agent = CodingAgent(td, event=events.append)
            agent._run_started = time.perf_counter() - 0.05
            agent._emit_recovery("stall", "응답 지연 복구", 1)
            snap = agent.state.snapshot()
            self.assertEqual(snap["recovery_count"], 1)
            self.assertEqual(snap["last_recovery"], "응답 지연 복구")
            self.assertGreaterEqual(snap["elapsed_sec"], 0.04)
            event = next(e for e in events if e.get("type") == "recovery")
            self.assertEqual(event["kind"], "stall")
            self.assertEqual(event["attempt"], 1)


class P2UiStaticTest(unittest.TestCase):
    def test_ui_has_model_average_recovery_and_tool_timing(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "app" / "ui" / "index.html").read_text(encoding="utf-8")
        js = (root / "app" / "ui" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="mPerfModel"', html)
        self.assertIn('id="mRecovery"', html)
        self.assertIn('e.type === "agent_state"', js)
        self.assertIn('e.type === "model_metrics"', js)
        self.assertIn('e.type === "recovery"', js)
        self.assertIn("tool_event_id", js)
        self.assertIn("elapsed_sec", js)
        self.assertIn('id="serverPanel"', html)
        self.assertIn('id="codeReload"', html)
        self.assertIn('addEventListener("tick"', js)
        self.assertIn('/api/server/ovms', js)


if __name__ == "__main__":
    unittest.main()
