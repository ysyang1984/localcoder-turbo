"""인터넷 검색. 표준 라이브러리만 사용한다. API 키 없음."""

from __future__ import annotations

from html import unescape
from html.parser import HTMLParser
import json
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, unquote, urlencode, urlparse
from urllib.request import Request, urlopen


USER_AGENT = "LocalCoderTurbo/1.1 (local coding agent; +https://127.0.0.1)"
TIMEOUT = 12


def _get(url: str, data: bytes | None = None) -> str:
    req = Request(
        url,
        data=data,
        headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/json"},
        method="POST" if data else "GET",
    )
    with urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _strip_tags(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _unwrap_ddg(href: str) -> str:
    if "uddg=" in href:
        qs = parse_qs(urlparse(href).query)
        vals = qs.get("uddg") or []
        if vals:
            return unquote(vals[0])
    if href.startswith("//"):
        return "https:" + href
    return href


class _DuckParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.results: list[dict[str, str]] = []
        self._in_title = False
        self._in_snippet = False
        self._href = ""
        self._title: list[str] = []
        self._snippet: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        ad = {k: (v or "") for k, v in attrs}
        cls = ad.get("class", "")
        if tag == "a" and "result__a" in cls:
            self._in_title = True
            self._href = _unwrap_ddg(ad.get("href", ""))
            self._title = []
        elif tag in {"a", "div"} and "result__snippet" in cls:
            self._in_snippet = True
            self._snippet = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._in_title:
            self._in_title = False
            title = _strip_tags("".join(self._title))
            if title and self._href:
                self.results.append(
                    {"title": title, "url": self._href, "snippet": ""}
                )
        if tag in {"a", "div"} and self._in_snippet:
            self._in_snippet = False
            snip = _strip_tags("".join(self._snippet))
            if self.results and not self.results[-1]["snippet"]:
                self.results[-1]["snippet"] = snip

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title.append(data)
        elif self._in_snippet:
            self._snippet.append(data)


def duckduckgo(query: str, max_results: int) -> list[dict[str, str]]:
    body = urlencode({"q": query, "kl": "wt-wt"}).encode("utf-8")
    html = _get("https://html.duckduckgo.com/html/", data=body)
    parser = _DuckParser()
    parser.feed(html)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in parser.results:
        url = item["url"]
        if not url or url in seen:
            continue
        if "duckduckgo.com" in urlparse(url).netloc and "uddg=" not in url:
            continue
        seen.add(url)
        out.append(item)
        if len(out) >= max_results:
            break
    return out


def wikipedia(query: str, max_results: int) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for lang in ("ko", "en"):
        qs = urlencode(
            {
                "action": "query",
                "list": "search",
                "srsearch": query,
                "srlimit": str(max_results),
                "format": "json",
                "utf8": "1",
            }
        )
        raw = _get(f"https://{lang}.wikipedia.org/w/api.php?{qs}")
        data = json.loads(raw)
        hits = ((data.get("query") or {}).get("search") or [])
        for hit in hits:
            title = str(hit.get("title") or "").strip()
            if not title:
                continue
            snippet = _strip_tags(str(hit.get("snippet") or ""))
            url = f"https://{lang}.wikipedia.org/wiki/{title.replace(' ', '_')}"
            items.append({"title": title, "url": url, "snippet": snippet})
            if len(items) >= max_results:
                return items
        if items:
            return items
    return items


def search(query: str, max_results: int = 5) -> dict[str, Any]:
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "검색어가 비어 있습니다.", "results": []}
    max_results = max(1, min(int(max_results or 5), 8))
    source = "duckduckgo"
    try:
        results = duckduckgo(query, max_results)
    except (URLError, HTTPError, TimeoutError, OSError, ValueError):
        results = []
    if not results:
        source = "wikipedia"
        try:
            results = wikipedia(query, max_results)
        except (URLError, HTTPError, TimeoutError, OSError, ValueError, json.JSONDecodeError) as exc:
            return {
                "ok": False,
                "error": f"검색 실패: {exc}",
                "results": [],
            }
    return {"ok": True, "source": source, "query": query, "results": results}
