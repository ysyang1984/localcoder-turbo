"""작업 폴더 복원 / 세션(열어 둔 탭) / BOM 왕복 테스트."""

import tempfile
import unittest
from pathlib import Path

from app.files import BOM, read_file, write_file
from app.fsbrowse import MAX_SESSION_TABS, WebUIState


class BestRootTest(unittest.TestCase):
    """마지막 작업 폴더가 사라져도 조용히 엉뚱한 곳으로 떨어지면 안 된다."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.store = self.base / "state.json"
        self.alive = self.base / "alive"
        self.alive.mkdir()
        self.other = self.base / "other"
        self.other.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_restores_last_root(self):
        st = WebUIState(self.store)
        st.remember(str(self.alive))
        self.assertEqual(st.best_root(), str(self.alive))

    def test_explicit_preference_wins(self):
        st = WebUIState(self.store)
        st.remember(str(self.alive))
        self.assertEqual(st.best_root(str(self.other)), str(self.other))

    def test_falls_back_to_next_living_recent(self):
        st = WebUIState(self.store)
        st.remember(str(self.alive))
        dead = self.base / "dead"
        dead.mkdir()
        st.remember(str(dead))
        dead.rmdir()                      # 폴더가 사라진 상황

        # last_root는 죽었지만 최근 목록의 살아 있는 폴더로 복구되어야 한다.
        self.assertEqual(st.best_root(), str(self.alive))

    def test_returns_empty_when_nothing_survives(self):
        st = WebUIState(self.store)
        gone = self.base / "gone"
        gone.mkdir()
        st.remember(str(gone))
        gone.rmdir()
        self.assertEqual(st.best_root(), "")

    def test_ignores_invalid_preference(self):
        st = WebUIState(self.store)
        st.remember(str(self.alive))
        self.assertEqual(st.best_root(str(self.base / "nope")), str(self.alive))


class SessionTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.store = self.base / "state.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_round_trip_and_isolation_per_root(self):
        st = WebUIState(self.store)
        st.remember("C:/proj/a")
        st.remember("C:/proj/b")

        st.save_session("C:/proj/a", ["main.py", "util.py"], "util.py")
        st.save_session("C:/proj/b", ["index.html"], "index.html")

        self.assertEqual(
            st.session_of("C:/proj/a"),
            {"tabs": ["main.py", "util.py"], "active": "util.py"},
        )
        self.assertEqual(
            st.session_of("C:/proj/b"), {"tabs": ["index.html"], "active": "index.html"}
        )
        self.assertEqual(st.session_of("C:/proj/never"), {"tabs": [], "active": ""})

    def test_survives_reload_from_disk(self):
        st = WebUIState(self.store)
        st.remember("C:/proj/a")
        st.save_session("C:/proj/a", ["main.py"], "main.py")

        # 서버를 껐다 켠 상황
        again = WebUIState(self.store)
        self.assertEqual(
            again.session_of("C:/proj/a"), {"tabs": ["main.py"], "active": "main.py"}
        )

    def test_path_separators_are_normalized(self):
        st = WebUIState(self.store)
        st.remember("C:/proj/a")
        st.save_session("C:/proj/a", ["main.py"], "main.py")
        # UI는 describe()가 돌려준 역슬래시 경로를 되돌려 보낸다.
        self.assertEqual(st.session_of("C:\\proj\\a")["tabs"], ["main.py"])

    def test_caps_tab_count(self):
        st = WebUIState(self.store)
        st.remember("C:/proj/a")
        many = [f"f{i}.py" for i in range(MAX_SESSION_TABS + 10)]
        st.save_session("C:/proj/a", many, many[0])
        self.assertEqual(len(st.session_of("C:/proj/a")["tabs"]), MAX_SESSION_TABS)

    def test_prunes_sessions_of_forgotten_folders(self):
        st = WebUIState(self.store)
        st.remember("C:/proj/a")
        st.save_session("C:/proj/a", ["a.py"], "a.py")
        st.remember("C:/proj/b")
        st.save_session("C:/proj/b", ["b.py"], "b.py")

        st.forget("C:/proj/a")
        # forget 이후 저장이 일어나면 최근 목록에 없는 폴더의 세션은 정리된다.
        st.save_session("C:/proj/b", ["b.py"], "b.py")
        self.assertEqual(st.session_of("C:/proj/a"), {"tabs": [], "active": ""})
        self.assertEqual(st.session_of("C:/proj/b")["tabs"], ["b.py"])


class BomRoundTripTest(unittest.TestCase):
    """PowerShell이 읽는 .ps1 등은 BOM이 있어야 콘솔에서 한글이 깨지지 않는다."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_bom_hidden_from_editor_but_restored_on_save(self):
        body = 'Write-Host "\ud55c\uae00"\r\n'.encode("utf-8")
        original = BOM + body
        (self.root / "a.ps1").write_bytes(original)

        d = read_file(self.root, "a.ps1")
        self.assertTrue(d["bom"])
        self.assertEqual(d["newline"], "\r\n")
        self.assertFalse(d["content"].startswith("\ufeff"))   # 편집기에는 안 보인다
        self.assertTrue(d["content"].startswith("Write-Host"))

        write_file(self.root, "a.ps1", d["content"], d["newline"], d["bom"])
        self.assertEqual((self.root / "a.ps1").read_bytes(), original)

    def test_file_without_bom_stays_without_bom(self):
        (self.root / "b.py").write_bytes(b"x = 1\n")
        d = read_file(self.root, "b.py")
        self.assertFalse(d["bom"])
        write_file(self.root, "b.py", d["content"], d["newline"], d["bom"])
        self.assertEqual((self.root / "b.py").read_bytes(), b"x = 1\n")

    def test_bom_is_not_added_by_default(self):
        write_file(self.root, "c.txt", "hi\n", "\n")
        self.assertEqual((self.root / "c.txt").read_bytes(), b"hi\n")


class StateFileRobustnessTest(unittest.TestCase):
    """상태 파일이 조금 이상해도 저장해 둔 작업 폴더가 통째로 날아가면 안 된다."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = Path(self._tmp.name) / "state.json"

    def tearDown(self):
        self._tmp.cleanup()

    def test_state_file_with_bom_still_loads(self):
        """PowerShell/메모장이 BOM을 붙여 저장해도 상태를 읽어야 한다."""
        st = WebUIState(self.store)
        st.remember("C:/proj/a")
        st.save_session("C:/proj/a", ["main.py"], "main.py")

        raw = self.store.read_bytes()
        self.assertFalse(raw.startswith(BOM))     # 우리가 쓸 땐 BOM을 붙이지 않는다
        self.store.write_bytes(BOM + raw)         # 외부 도구가 BOM을 붙인 상황

        again = WebUIState(self.store)
        self.assertEqual(again.data["last_root"], "C:/proj/a")
        self.assertEqual(again.session_of("C:/proj/a")["tabs"], ["main.py"])
        self.assertEqual(again.data["recent"], ["C:/proj/a"])

    def test_corrupt_state_file_falls_back_to_defaults(self):
        self.store.write_text("{ this is not json", encoding="utf-8")
        st = WebUIState(self.store)
        self.assertEqual(st.data["recent"], [])
        self.assertEqual(st.best_root(), "")

    def test_missing_state_file_is_fine(self):
        st = WebUIState(self.store)
        self.assertEqual(st.data["recent"], [])
        self.assertEqual(st.session_of("C:/anything"), {"tabs": [], "active": ""})


if __name__ == "__main__":
    unittest.main()
