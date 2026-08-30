"""WebUI와 origin을 분리한 읽기 전용 프로젝트 미리보기 서버."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import json
import mimetypes
from typing import Any, Protocol
from urllib.parse import unquote, urlparse

from .files import safe_join


MAX_PREVIEW_BYTES = 32 * 1024 * 1024
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".ico": "image/x-icon", ".pdf": "application/pdf",
}


class PreviewState(Protocol):
    root: Any
    def workspace_root(self, workspace_id: str | None): ...


def make_preview_handler(state: PreviewState):
    class PreviewHandler(BaseHTTPRequestHandler):
        server_version = "LocalCoderPreview/1.1"
        protocol_version = "HTTP/1.0"

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path == "/health":
                self._json(200, {"ok": True, "preview": True})
                return
            workspace_id = "default"
            rel = ""
            if path.startswith("/w/"):
                parts = path.split("/", 4)
                if len(parts) >= 5 and parts[3] == "preview":
                    workspace_id = unquote(parts[2])
                    rel = unquote(parts[4])
            elif path.startswith("/preview/"):
                rel = unquote(path[len("/preview/"):])
            if not rel:
                self._json(404, {"error": "preview only"})
                return
            try:
                target_root = (
                    state.workspace_root(workspace_id)
                    if hasattr(state, "workspace_root") else state.root
                )
                target = safe_join(target_root, rel)
            except ValueError as exc:
                self._json(403, {"error": str(exc)})
                return
            if not target.is_file():
                self._json(404, {"error": f"파일이 없습니다: {rel}"})
                return
            if target.stat().st_size > MAX_PREVIEW_BYTES:
                self._json(413, {"error": "미리보기에는 너무 큰 파일입니다."})
                return
            ctype = CONTENT_TYPES.get(target.suffix.lower()) or mimetypes.guess_type(target.name)[0] or "application/octet-stream"
            raw = target.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self' data: blob:; "
                "style-src 'self' 'unsafe-inline' data:; "
                "script-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; font-src 'self' data:; media-src 'self' data: blob:; "
                "connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'",
            )
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self) -> None:
            self._json(405, {"error": "preview server is read-only"})

        def log_message(self, fmt: str, *args: Any) -> None:
            pass

    return PreviewHandler
