"""편집기 파일 API(app/files.py) 테스트."""

import tempfile
import unittest
from pathlib import Path

from app.files import (
    BOM,
    MAX_EDIT_BYTES,
    MAX_UPLOAD_BYTES,
    check_name,
    create_entry,
    delete_entry,
    duplicate_entry,
    index_files,
    language_of,
    list_dir,
    read_file,
    rel_of,
    rename_entry,
    safe_join,
    stat_file,
    unique_child,
    upload_file,
    write_file,
)


class SafePathTest(unittest.TestCase):
    def test_stays_inside_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "sub").mkdir()
            self.assertEqual(safe_join(root, "sub"), (root / "sub").resolve())
            self.assertEqual(safe_join(root, ""), root.resolve())
            # 슬래시/역슬래시 모두 허용
            (root / "sub" / "deep").mkdir()
            self.assertEqual(
                safe_join(root, "sub\\deep"), (root / "sub" / "deep").resolve()
            )

    def test_escape_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            (Path(tmp) / "secret.txt").write_text("x", encoding="utf-8")
            for bad in ("..", "../secret.txt", "../../", "sub/../../secret.txt"):
                with self.assertRaises(ValueError, msg=bad):
                    safe_join(root, bad)

    def test_rel_of_uses_forward_slashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a").mkdir()
            (root / "a" / "b.py").write_text("x", encoding="utf-8")
            self.assertEqual(rel_of(root, root / "a" / "b.py"), "a/b.py")


class LanguageTest(unittest.TestCase):
    def test_by_extension_and_filename(self):
        self.assertEqual(language_of(Path("x.py")), "python")
        self.assertEqual(language_of(Path("x.TS")), "typescript")
        self.assertEqual(language_of(Path("Dockerfile")), "shell")
        self.assertEqual(language_of(Path("x.unknownext")), "plain")


class ListDirTest(unittest.TestCase):
    def test_dirs_first_and_skips_noise(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "node_modules").mkdir()
            (root / "site-packages").mkdir()
            (root / "zz.py").write_text("x", encoding="utf-8")
            (root / "aa.md").write_text("x", encoding="utf-8")

            entries = list_dir(root, "")["entries"]
            names = [e["name"] for e in entries]

            self.assertNotIn("node_modules", names)   # tools.SKIP_DIRS
            self.assertNotIn("site-packages", names)  # UI 전용 추가 목록
            # 폴더가 먼저, 그 다음 파일이 이름순
            self.assertEqual(names, ["src", "aa.md", "zz.py"])
            self.assertTrue(entries[0]["dir"])
            self.assertEqual(entries[2]["lang"], "python")

    def test_rejects_file_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.py").write_text("x", encoding="utf-8")
            with self.assertRaises(ValueError):
                list_dir(Path(tmp), "a.py")


class IndexTest(unittest.TestCase):
    def test_skips_binaries_and_vendored_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "src").mkdir()
            (root / "src" / "main.py").write_text("x", encoding="utf-8")
            (root / "src" / "logo.png").write_bytes(b"\x89PNG")
            (root / "node_modules").mkdir()
            (root / "node_modules" / "dep.js").write_text("x", encoding="utf-8")

            files = index_files(root)["files"]
            self.assertIn("src/main.py", files)
            self.assertNotIn("src/logo.png", files)
            self.assertNotIn("node_modules/dep.js", files)


class ReadWriteTest(unittest.TestCase):
    def test_round_trip_preserves_lf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.py").write_bytes(b"one\ntwo\n")

            d = read_file(root, "a.py")
            self.assertEqual(d["content"], "one\ntwo\n")
            self.assertEqual(d["newline"], "\n")
            self.assertEqual(d["lang"], "python")

            write_file(root, "a.py", "one\ntwo\nthree\n", d["newline"])
            self.assertEqual((root / "a.py").read_bytes(), b"one\ntwo\nthree\n")

    def test_round_trip_preserves_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "a.txt").write_bytes(b"one\r\ntwo\r\n")

            d = read_file(root, "a.txt")
            # 편집기에는 항상 LF로 넘긴다.
            self.assertEqual(d["content"], "one\ntwo\n")
            self.assertEqual(d["newline"], "\r\n")

            write_file(root, "a.txt", d["content"], d["newline"])
            self.assertEqual((root / "a.txt").read_bytes(), b"one\r\ntwo\r\n")

    def test_binary_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "b.dat").write_bytes(b"abc\x00def")
            with self.assertRaises(ValueError) as ctx:
                read_file(root, "b.dat")
            self.assertIn("바이너리", str(ctx.exception))

    def test_oversized_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "big.txt").write_bytes(b"a" * (MAX_EDIT_BYTES + 1))
            with self.assertRaises(ValueError):
                read_file(root, "big.txt")

    def test_write_creates_parent_dirs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_file(root, "new/deep/x.py", "hi\n", "\n")
            self.assertEqual((root / "new" / "deep" / "x.py").read_text(encoding="utf-8"), "hi\n")

    def test_write_outside_root_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "proj"
            root.mkdir()
            with self.assertRaises(ValueError):
                write_file(root, "../escaped.txt", "nope", "\n")
            self.assertFalse((Path(tmp) / "escaped.txt").exists())

    def test_stat_reports_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertFalse(stat_file(root, "nope.py")["exists"])
            (root / "y.py").write_text("x", encoding="utf-8")
            st = stat_file(root, "y.py")
            self.assertTrue(st["exists"])
            self.assertEqual(st["path"], "y.py")



class NameValidationTest(unittest.TestCase):
    def test_rejects_dangerous_names(self):
        for bad in ("", "   ", ".", "..", "a/b", "a\\b", "a:b", "a<b", "a>b",
                    'a"b', "a|b", "a?b", "a*b", "con", "CON.txt", "lpt1.log",
                    "nul", "a" * 256):
            with self.assertRaises(ValueError, msg=bad):
                check_name(bad)

    def test_accepts_normal_names(self):
        for good in ("a.py", "my file.txt", "한글이름.md", ".gitignore", "a-b_c.2.js"):
            self.assertEqual(check_name(good), good)


class CreateRenameDeleteTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_create_file_and_dir(self):
        f = create_entry(self.root, "", "a.py", False)
        d = create_entry(self.root, "", "pkg", True)
        self.assertEqual(f["path"], "a.py")
        self.assertTrue((self.root / "a.py").is_file())
        self.assertTrue((self.root / "pkg").is_dir())
        self.assertTrue(d["dir"])

        nested = create_entry(self.root, "pkg", "b.py", False)
        self.assertEqual(nested["path"], "pkg/b.py")

    def test_create_rejects_existing(self):
        create_entry(self.root, "", "a.py", False)
        with self.assertRaises(ValueError):
            create_entry(self.root, "", "a.py", False)

    def test_create_rejects_escape(self):
        with self.assertRaises(ValueError):
            create_entry(self.root, "", "../evil.txt", False)
        with self.assertRaises(ValueError):
            create_entry(self.root, "../..", "evil.txt", False)

    def test_rename_and_move(self):
        create_entry(self.root, "", "pkg", True)
        (self.root / "a.py").write_text("x", encoding="utf-8")

        r = rename_entry(self.root, "a.py", "b.py")
        self.assertEqual(r["path"], "b.py")
        self.assertTrue((self.root / "b.py").exists())

        moved = rename_entry(self.root, "b.py", "pkg/b.py")
        self.assertEqual(moved["path"], "pkg/b.py")
        self.assertTrue((self.root / "pkg" / "b.py").exists())

    def test_rename_rejects_collision_and_root(self):
        (self.root / "a.py").write_text("x", encoding="utf-8")
        (self.root / "b.py").write_text("y", encoding="utf-8")
        with self.assertRaises(ValueError):
            rename_entry(self.root, "a.py", "b.py")
        with self.assertRaises(ValueError):
            rename_entry(self.root, "", "elsewhere")
        with self.assertRaises(ValueError):
            rename_entry(self.root, "a.py", "../escaped.py")

    def test_cannot_move_folder_into_itself(self):
        create_entry(self.root, "", "pkg", True)
        with self.assertRaises(ValueError):
            rename_entry(self.root, "pkg", "pkg/inner")

    def test_delete_file_and_tree(self):
        create_entry(self.root, "", "pkg", True)
        create_entry(self.root, "pkg", "a.py", False)

        delete_entry(self.root, "pkg/a.py")
        self.assertFalse((self.root / "pkg" / "a.py").exists())

        create_entry(self.root, "pkg", "b.py", False)
        r = delete_entry(self.root, "pkg")
        self.assertTrue(r["dir"])
        self.assertFalse((self.root / "pkg").exists())

    def test_delete_refuses_root_and_outside(self):
        with self.assertRaises(ValueError):
            delete_entry(self.root, "")
        with self.assertRaises(ValueError):
            delete_entry(self.root, "..")
        self.assertTrue(self.root.exists())

    def test_duplicate_file_and_dir(self):
        (self.root / "a.py").write_text("hello", encoding="utf-8")
        d1 = duplicate_entry(self.root, "a.py")
        self.assertEqual(d1["name"], "a (2).py")
        self.assertEqual((self.root / "a (2).py").read_text(encoding="utf-8"), "hello")

        d2 = duplicate_entry(self.root, "a.py")
        self.assertEqual(d2["name"], "a (3).py")

        create_entry(self.root, "", "pkg", True)
        create_entry(self.root, "pkg", "x.py", False)
        dd = duplicate_entry(self.root, "pkg")
        self.assertTrue((self.root / dd["name"] / "x.py").exists())


class UploadTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_upload_plain_file(self):
        r = upload_file(self.root, "", "note.md", "# 안녕\n".encode("utf-8"))
        self.assertEqual(r["path"], "note.md")
        self.assertTrue(r["text"])
        self.assertEqual(r["lang"], "markdown")
        self.assertEqual((self.root / "note.md").read_text(encoding="utf-8"), "# 안녕\n")

    def test_upload_creates_nested_dirs(self):
        r = upload_file(self.root, "", "a/b/c.txt", b"hi")
        self.assertEqual(r["path"], "a/b/c.txt")
        self.assertTrue((self.root / "a" / "b" / "c.txt").exists())

    def test_upload_auto_renames_on_collision(self):
        upload_file(self.root, "", "x.txt", b"1")
        r = upload_file(self.root, "", "x.txt", b"2")
        self.assertEqual(r["name"], "x (2).txt")
        self.assertEqual((self.root / "x.txt").read_bytes(), b"1")
        self.assertEqual((self.root / "x (2).txt").read_bytes(), b"2")

    def test_upload_rejects_escape_and_oversize(self):
        with self.assertRaises(ValueError):
            upload_file(self.root, "", "../evil.txt", b"x")
        with self.assertRaises(ValueError):
            upload_file(self.root, "", "a/../../evil.txt", b"x")
        with self.assertRaises(ValueError):
            upload_file(self.root, "", "big.bin", b"a" * (MAX_UPLOAD_BYTES + 1))

    def test_upload_detects_binary(self):
        r = upload_file(self.root, "", "logo.png", b"\x89PNG\x00\x01\x02")
        self.assertFalse(r["text"])

    def test_unique_child_numbering(self):
        (self.root / "a.txt").write_text("", encoding="utf-8")
        self.assertEqual(unique_child(self.root, "", "a.txt"), "a (2).txt")
        self.assertEqual(unique_child(self.root, "", "b.txt"), "b.txt")
