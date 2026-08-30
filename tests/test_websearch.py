import unittest

from app.websearch import _DuckParser, _unwrap_ddg, search


class DuckParseTest(unittest.TestCase):
    def test_unwrap_uddg(self):
        href = "https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa"
        self.assertEqual(_unwrap_ddg(href), "https://example.com/a")

    def test_parser_reads_title_and_snippet(self):
        html = """
        <a class="result__a" href="https://example.com/page">Hello <b>World</b></a>
        <a class="result__snippet">A short blurb about the topic.</a>
        """
        p = _DuckParser()
        p.feed(html)
        self.assertEqual(len(p.results), 1)
        self.assertEqual(p.results[0]["url"], "https://example.com/page")
        self.assertEqual(p.results[0]["title"], "Hello World")
        self.assertIn("blurb", p.results[0]["snippet"])

    def test_empty_query_is_rejected(self):
        data = search("   ")
        self.assertFalse(data["ok"])


if __name__ == "__main__":
    unittest.main()
