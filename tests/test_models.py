import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.models import MODELS, OvmsController, get_spec, heal_local_model, model_on_disk, route


class RouteTest(unittest.TestCase):
    def test_manual_mode_wins(self):
        d = route("아키텍처를 바꿔", "coder")
        self.assertEqual(d["id"], "coder")
        d = route("오타 고쳐", "qwen38")
        self.assertEqual(d["id"], "qwen38")

    def test_auto_never_picks_the_slow_dense_model(self):
        """auto는 속도를 우선한다. Dense 27B는 이 기기에서 5~7배 느리다.

        예전에는 길이/참조 개수로 자동 전환했는데, 900자는 한글 한 문단이면
        넘는 평범한 길이라 대부분의 요청이 느린 모델로 새고 있었다.
        """
        hard = "이 서비스의 아키텍처를 재설계하고 여러 파일에 나눠 반영해"
        self.assertEqual(route(hard, "auto")["id"], "coder")

        long_prompt = "버그를 고쳐줘. " * 200          # 900자를 훨씬 넘김
        self.assertEqual(route(long_prompt, "auto")["id"], "coder")

        many_refs = [{"path": f"f{i}.py"} for i in range(8)]
        self.assertEqual(route("이 파일들 정리", "auto", many_refs)["id"], "coder")

    def test_auto_tells_user_how_to_get_the_hard_model(self):
        d = route("아키텍처를 재설계해줘", "auto")
        self.assertEqual(d["id"], "coder")
        self.assertIn(MODELS["qwen38"].label, d["reason"])

    def test_simple_prompt_stays_on_coder(self):
        d = route("오타만 고쳐줘", "auto")
        self.assertEqual(d["id"], "coder")
        d = route("WebSocket 재연결 위치를 찾아", "auto")
        self.assertEqual(d["id"], "coder")

    def test_slow_model_still_reachable_by_hand(self):
        refs = [{"path": f"f{i}.py"} for i in range(5)]
        self.assertEqual(route("이 파일들 정리", "qwen38", refs)["id"], "qwen38")

    def test_catalog_has_both(self):
        self.assertIn("coder", MODELS)
        self.assertIn("qwen38", MODELS)
        self.assertEqual(MODELS["coder"].api_name, "Qwen3-Coder-30B-A3B-Instruct")
        self.assertEqual(MODELS["qwen38"].api_name, "Qwen3.8-27B")


class OnDiskTest(unittest.TestCase):
    def test_complete_marker_file(self):
        from app.models import ModelSpec
        spec = ModelSpec(
            id="t", label="t", short="t", api_name="t",
            source="OpenVINO/t", tool_parser="x", role="fast",
            expected="", description="",
            markers=(("openvino_language_model.bin", 100),),
        )
        with tempfile.TemporaryDirectory() as td:
            from app import models as m
            old = m.MODELS_DIR
            m.MODELS_DIR = Path(td)
            try:
                folder = Path(td) / spec.source
                folder.mkdir(parents=True)
                self.assertFalse(model_on_disk(spec))
                blob = folder / "openvino_language_model.bin"
                blob.write_bytes(b"x" * 50)
                self.assertFalse(model_on_disk(spec))
                blob.write_bytes(b"x" * 120)
                self.assertTrue(model_on_disk(spec))
                wip = folder.parent / (folder.name + ".lfswip")
                wip.write_text("x", encoding="utf-8")
                heal_local_model(spec)
                self.assertFalse(wip.exists())
            finally:
                m.MODELS_DIR = old


class OvmsControlTest(unittest.TestCase):
    def test_stop_reports_only_marker_process_ids(self):
        controller = OvmsController(port=8123, base_url="http://127.0.0.1:8123/v3")
        noisy = "PowerShell 7.5.2\nOVMS_STOPPED:101,202\n"
        with mock.patch("app.models._ps", return_value=(0, noisy)):
            result = controller.stop()
        self.assertEqual(result["process_ids"], ["101", "202"])
        self.assertEqual(result["stopped"], 2)

    def test_port_validation_and_update(self):
        controller = OvmsController()
        controller.set_port(8123)
        self.assertEqual(controller.port, 8123)
        self.assertEqual(controller.base_url, "http://127.0.0.1:8123/v3")
        with self.assertRaises(ValueError):
            controller.set_port(70000)


if __name__ == "__main__":
    unittest.main()
