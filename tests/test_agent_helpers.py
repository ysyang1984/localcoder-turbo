import unittest
from app.agent import CodingAgent


class AgentHelperTest(unittest.TestCase):
    def test_parse_args(self):
        self.assertEqual(CodingAgent._parse_args('{"path":"a.py"}'), {"path": "a.py"})
        self.assertEqual(CodingAgent._parse_args({}), {})
        self.assertEqual(CodingAgent._parse_args("not-json"), {})

    def test_history_is_kept_after_system(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.py").write_text("x=1\n", encoding="utf-8")
            agent = CodingAgent(
                root=tmp,
                history=[
                    {"role": "user", "content": "이전에 구구단을 만들었어"},
                    {"role": "assistant", "content": "multiplication_table.py 를 만들었습니다."},
                ],
            )
            roles = [m["role"] for m in agent.messages]
            # 이력 뒤에는 "그때 만들었다는 파일이 지금도 있다고 믿지 마라"는
            # 경고가 한 개 더 붙는다. 이게 없으면 모델이 과거 자기 보고를
            # 사실로 믿고 도구를 하나도 부르지 않는다.
            self.assertEqual(roles, ["system", "user", "assistant", "user"])
            self.assertIn("구구단", agent.messages[1]["content"])
            self.assertIn("가정하지 마라", agent.messages[-1]["content"])

    def test_no_history_means_no_caveat(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "a.py").write_text("x=1\n", encoding="utf-8")
            agent = CodingAgent(root=tmp)
            self.assertEqual([m["role"] for m in agent.messages], ["system"])



class HistoryReplayGuardTest(unittest.TestCase):
    """같은 요청이 반복되면 지난 답변을 베끼지 못하게 한다.

    실측: 동일 프롬프트를 3번 보냈더니 세 번 모두 같은 요약이 나왔고
    도구는 한 번도 호출되지 않았다. 이력 없이 돌리면 같은 요청에
    실제 코드를 읽은 구체적인 답이 나왔다.
    """

    def _agent(self, history=None):
        import tempfile
        from pathlib import Path
        self._tmp = tempfile.TemporaryDirectory()
        Path(self._tmp.name, "a.py").write_text("x=1\n", encoding="utf-8")
        return CodingAgent(root=self._tmp.name, history=history)

    def tearDown(self):
        if hasattr(self, "_tmp"):
            self._tmp.cleanup()

    def test_long_previous_answer_is_capped(self):
        agent = self._agent([
            {"role": "user", "content": "요약해줘"},
            {"role": "assistant", "content": "A" * 5000},
        ])
        answers = [m["content"] for m in agent.messages if m["role"] == "assistant"]
        self.assertLessEqual(len(answers[0]), CodingAgent.MAX_HISTORY_ANSWER_CHARS + 50)
        self.assertIn("생략", answers[0])

    def test_short_previous_answer_is_kept_intact(self):
        agent = self._agent([
            {"role": "user", "content": "요약해줘"},
            {"role": "assistant", "content": "짧은 답"},
        ])
        answers = [m["content"] for m in agent.messages if m["role"] == "assistant"]
        self.assertEqual(answers[0], "짧은 답")

    def test_repeat_detection(self):
        agent = self._agent([
            {"role": "user", "content": "새로 추가된 폴더의 코드들을 분석해서 요약해줘"},
            {"role": "assistant", "content": "이전 요약"},
        ])
        self.assertTrue(agent._is_repeat_request("새로 추가된 폴더의 코드들을 분석해서 요약해줘"))
        self.assertTrue(agent._is_repeat_request("  새로 추가된 폴더의 코드들을  분석해서 요약해줘 "))
        self.assertFalse(agent._is_repeat_request("테스트를 실행해줘"))

    def test_repeat_detection_ignores_trivial_prompts(self):
        agent = self._agent([{"role": "user", "content": "네"}])
        self.assertFalse(agent._is_repeat_request("네"))

    def test_no_history_means_no_repeat(self):
        agent = self._agent()
        self.assertFalse(agent._is_repeat_request("아무 요청"))

if __name__ == "__main__":
    unittest.main()
