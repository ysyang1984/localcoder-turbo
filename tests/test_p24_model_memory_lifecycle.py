import unittest
from unittest import mock

from app.models import (
    OvmsController,
    get_spec,
    min_free_before_load_gb,
    probe_model_inference,
    wait_for_memory_reclaim,
)


class MemoryBarrierTest(unittest.TestCase):
    def test_qwen38_requires_more_free_memory_than_coder(self):
        self.assertGreaterEqual(min_free_before_load_gb(get_spec("coder")), 10.0)
        self.assertGreaterEqual(min_free_before_load_gb(get_spec("qwen38")), 12.0)

    def test_memory_barrier_accepts_reclaimed_memory(self):
        with mock.patch("app.models.available_physical_memory_gb", side_effect=[2.7, 19.3]), \
             mock.patch("app.models.ovms_running", return_value=False):
            result = wait_for_memory_reclaim(
                get_spec("coder"), timeout=2, stable_samples=1
            )
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(result["free_gb"], 10.0)
        self.assertGreater(result["recovered_gb"], 10.0)


class InferenceCanaryTest(unittest.TestCase):
    def test_same_served_model_with_failed_canary_is_force_restarted(self):
        controller = OvmsController()
        coder = get_spec("coder")
        state = {"served": coder}
        launches = []

        controller.served_spec = lambda: state["served"]

        def launch(spec, force):
            launches.append((spec.id, force))
            state["served"] = spec

        controller._launch = launch
        controller._wait_until = lambda spec, timeout, generation, should_stop=None: {
            "ok": True,
            "id": spec.id,
            "switched": True,
            "current": True,
            "generation": generation,
        }

        with mock.patch("app.models.ovms_runtime_ready", return_value=True), \
             mock.patch("app.models.probe_model_inference", return_value=(False, "timed out")), \
             mock.patch("app.models.ovms_source_from_cmdline", return_value=coder.source):
            result = controller.ensure("coder", timeout=10)

        self.assertTrue(result["ok"])
        self.assertEqual(launches, [("coder", True)])

    def test_wait_until_requires_canary_not_just_model_list(self):
        controller = OvmsController()
        coder = get_spec("coder")
        controller.served_spec = lambda: coder
        generation = controller._begin_transition(coder)
        probes = [(False, "wedge"), (True, "OK")]

        # probe retry 간격을 기다리지 않게 health helper 자체를 순차 응답시킨다.
        def probe(_spec):
            ok, detail = probes.pop(0) if probes else (True, "OK")
            if ok:
                controller._health_ok_at[coder.id] = 1e18
            return ok, detail

        controller._probe_and_mark_health = probe
        with mock.patch("app.models.ovms_running", return_value=True), \
             mock.patch("app.models.time.sleep", return_value=None), \
             mock.patch("app.models.time.monotonic", side_effect=[0, 0, 0, 1, 4, 4, 4, 4, 4, 4, 4, 4]):
            # time mocking is intentionally loose; if sequence exhausts the test fails loudly.
            try:
                result = controller._wait_until(coder, 10, generation)
            except StopIteration:
                self.fail("canary success 전에 과도한 loop를 수행했습니다")
        self.assertTrue(result["ok"])


class _FakeHTTPResponse:
    def __init__(self, payload):
        import json
        self.raw = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self):
        return self.raw


class CanaryContractTest(unittest.TestCase):
    def test_qwen38_uses_larger_reasoning_aware_canary_budget(self):
        import json
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return _FakeHTTPResponse({
                "choices": [{
                    "message": {"content": "", "reasoning_content": "alive"},
                    "finish_reason": "length",
                }]
            })

        with mock.patch("app.models.urllib.request.urlopen", side_effect=fake_urlopen):
            ok, detail = probe_model_inference(get_spec("qwen38"), timeout=25)

        self.assertTrue(ok)
        self.assertIn("reasoning=", detail)
        self.assertGreaterEqual(captured["payload"]["max_tokens"], 64)
        self.assertEqual(
            captured["payload"]["chat_template_kwargs"].get("enable_thinking"),
            False,
        )

    def test_coder_canary_stays_small(self):
        import json
        captured = {}

        def fake_urlopen(req, timeout=0):
            captured["payload"] = json.loads(req.data.decode("utf-8"))
            return _FakeHTTPResponse({
                "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]
            })

        with mock.patch("app.models.urllib.request.urlopen", side_effect=fake_urlopen):
            ok, detail = probe_model_inference(get_spec("coder"), timeout=25)

        self.assertTrue(ok)
        self.assertIn("content=OK", detail)
        self.assertLessEqual(captured["payload"]["max_tokens"], 16)

    def test_canary_rejects_choice_without_generated_signal(self):
        with mock.patch(
            "app.models.urllib.request.urlopen",
            return_value=_FakeHTTPResponse({
                "choices": [{"message": {"content": ""}, "finish_reason": "stop"}]
            }),
        ):
            ok, detail = probe_model_inference(get_spec("coder"), timeout=25)
        self.assertFalse(ok)
        self.assertIn("비어", detail)


class StartScriptContractTest(unittest.TestCase):
    def test_start_script_has_memory_reclaim_barrier(self):
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        text = (root / "02-START-OVMS.ps1").read_text(encoding="utf-8-sig")
        self.assertIn("Wait-MemoryReclaim", text)
        self.assertIn("MinFreeBeforeLoadGb", text)
        self.assertIn("MemoryReclaimTimeoutSec", text)
        self.assertIn("공유메모리 회수", text)


if __name__ == "__main__":
    unittest.main()
