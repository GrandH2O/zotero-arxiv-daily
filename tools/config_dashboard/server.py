#!/usr/bin/env python3
"""Local web dashboard for Zotero arXiv Daily retrieval settings.

Run with:
    .venv/bin/python tools/config_dashboard/server.py --port 8765

The server only binds to 127.0.0.1.  Saved configuration is written to the
GitHub Actions variable ``CUSTOM_CONFIG`` of the fork (never to a local file),
so the next workflow run picks it up immediately.  A backup of the previous
variable value is kept under ~/.config/zotero-arxiv-daily/backups/.
"""

from __future__ import annotations

import argparse
import errno
import json
import mimetypes
import os
import socket
import sys
import threading
import time
import traceback
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import core  # noqa: E402

STATIC_DIR = HERE / "static"
MAX_BODY = 2_000_000
DEFAULT_PORT = int(os.environ.get("ZAD_DASHBOARD_PORT", "8765"))
BIND_HOST = "127.0.0.1"

mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")

PORT = DEFAULT_PORT


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "ZoteroArxivDailyDashboard/1.0"
    protocol_version = "HTTP/1.1"

    # -- helpers ---------------------------------------------------------
    def _common_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")

    def _send_bytes(self, status: int, data: bytes, content_type: str) -> None:
        self.send_response(status)
        self._common_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, status: int, payload: dict) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, data, "application/json; charset=utf-8")

    def _ok(self, payload: dict) -> None:
        payload = {"ok": True, **payload}
        self._json(200, payload)

    def _error(self, status: int, error: str, errors: list | None = None) -> None:
        payload: dict = {"ok": False, "error": error}
        if errors:
            payload["errors"] = errors
        self._json(status, payload)

    def _handle_exception(self, exc: Exception) -> None:
        if isinstance(exc, core.ConfigValidationError):
            self._json(400, {"ok": False, "error": str(exc), "errors": exc.errors})
        elif isinstance(exc, core.DashboardError):
            self._json(400, {"ok": False, "error": str(exc)})
        else:
            traceback.print_exc()
            self._error(500, f"服务器内部错误：{exc}")

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0") or "0")
        except ValueError:
            raise core.DashboardError("Content-Length 无效")
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise core.DashboardError("请求体过大")
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise core.DashboardError(f"请求不是合法 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise core.DashboardError("请求 JSON 必须是对象")
        return data

    def _origin_allowed(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        allowed = {
            f"http://127.0.0.1:{PORT}",
            f"http://localhost:{PORT}",
        }
        return origin in allowed

    # -- HTTP verbs ------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        try:
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                return self._serve_static("index.html")
            if path == "/favicon.ico":
                self.send_response(204)
                self._common_headers()
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if path.startswith("/static/"):
                rel = unquote(path[len("/static/") :])
                return self._serve_static(rel)
            if path == "/api/health":
                return self._json(200, {"ok": True, "service": "zad-dashboard", "time": _now()})
            if path == "/api/config":
                repo = core.get_repo_slug()
                remote, raw = core.load_remote_config(repo)
                try:
                    config = core.validate_config(remote)
                    explanation = core.explain_config(config)
                except core.ConfigValidationError as exc:
                    # Still give the page the raw YAML so the user can repair it.
                    return self._json(
                        200,
                        {
                            "ok": True,
                            "repo": repo,
                            "config": remote,
                            "yaml": raw,
                            "raw_yaml": raw,
                            "valid": False,
                            "errors": exc.errors,
                            "explanation": None,
                            "server_time": _now(),
                        },
                    )
                return self._ok(
                    {
                        "repo": repo,
                        "config": config,
                        "yaml": core.dump_config(config),
                        "raw_yaml": raw,
                        "valid": True,
                        "explanation": explanation,
                        "server_time": _now(),
                    }
                )
            if path == "/api/status":
                return self._json(200, core.get_run_status())
            if path.startswith("/api/"):
                return self._error(404, f"未知 API：{path}")
            return self._error(404, "页面不存在")
        except Exception as exc:  # noqa: BLE001
            return self._handle_exception(exc)

    def do_POST(self) -> None:  # noqa: N802
        try:
            if not self._origin_allowed():
                return self._error(403, "仅允许来自本配置台页面的请求。")
            path = urlparse(self.path).path
            body = self._read_json()

            if path == "/api/preview":
                config_in = body.get("config", body)
                config = core.validate_config(config_in)
                return self._ok(
                    {
                        "config": config,
                        "yaml": core.dump_config(config),
                        "explanation": core.explain_config(config),
                        "server_time": _now(),
                    }
                )

            if path == "/api/yaml/render":
                config = core.validate_config(body.get("config", body))
                return self._ok(
                    {"config": config, "yaml": core.dump_config(config)}
                )

            if path == "/api/yaml/parse":
                import yaml as _yaml

                text = body.get("yaml", "")
                if not isinstance(text, str) or not text.strip():
                    return self._error(400, "请输入 YAML 内容", [{"path": "yaml", "message": "YAML 不能为空"}])
                try:
                    parsed = _yaml.safe_load(text)
                except _yaml.YAMLError as exc:
                    return self._error(400, f"YAML 语法错误：{exc}", [{"path": "yaml", "message": str(exc)}])
                if not isinstance(parsed, dict):
                    return self._error(
                        400,
                        "YAML 顶层必须是对象（键: 值）",
                        [{"path": "yaml", "message": "顶层必须是对象（mapping）"}],
                    )
                config = core.validate_config(parsed)
                return self._ok(
                    {
                        "config": config,
                        "yaml": core.dump_config(config),
                        "explanation": core.explain_config(config),
                    }
                )

            if path == "/api/config":
                config_in = body.get("config", body)
                result = core.save_remote_config(config_in)
                explanation = core.explain_config(result["config"])
                return self._ok({**result, "explanation": explanation, "server_time": _now()})

            if path == "/api/keywords/preview":
                config_in = body.get("config")
                if not isinstance(config_in, dict):
                    return self._error(400, "缺少 config 对象")
                config = core.validate_config(config_in)
                extractor = body.get("extractor")
                num_keywords = body.get("num_keywords")
                result = core.preview_keywords(config, extractor=extractor, num_keywords=num_keywords)
                return self._json(200, result)

            if path == "/api/auto-run":
                enabled = body.get("enabled")
                if not isinstance(enabled, bool):
                    return self._error(
                        400,
                        "enabled 必须是布尔值 true 或 false",
                        [{"path": "enabled", "message": "需要 true 或 false"}],
                    )
                result = core.set_auto_run_enabled(enabled)
                status = core.get_run_status()
                return self._ok({**result, "status": status, "server_time": _now()})

            if path == "/api/main-run":
                saved_result = None
                config_in = body.get("config")
                if config_in is not None:
                    saved_result = core.save_remote_config(config_in)
                run = core.trigger_main_run()
                payload: dict = {"message": run["message"], "url": run["url"], "detail": run.get("detail", "")}
                if saved_result is not None:
                    payload["config"] = saved_result["config"]
                    payload["yaml"] = saved_result["yaml"]
                    payload["backup"] = saved_result.get("backup")
                    payload["bytes"] = saved_result.get("bytes")
                    payload["explanation"] = core.explain_config(saved_result["config"])
                    payload["saved"] = True
                else:
                    payload["saved"] = False
                return self._ok(payload)

            if path == "/api/test-run":
                saved_result = None
                config_in = body.get("config")
                if config_in is not None:
                    saved_result = core.save_remote_config(config_in)
                run = core.trigger_test_run()
                payload: dict = {"message": run["message"], "url": run["url"], "detail": run.get("detail", "")}
                if saved_result is not None:
                    payload["config"] = saved_result["config"]
                    payload["yaml"] = saved_result["yaml"]
                    payload["backup"] = saved_result.get("backup")
                    payload["bytes"] = saved_result.get("bytes")
                    payload["explanation"] = core.explain_config(saved_result["config"])
                    payload["saved"] = True
                else:
                    payload["saved"] = False
                return self._ok(payload)

            return self._error(404, f"未知 API：{path}")
        except Exception as exc:  # noqa: BLE001
            return self._handle_exception(exc)

    # -- static files ----------------------------------------------------
    def _serve_static(self, rel: str) -> None:
        # Never allow escaping the static directory.
        candidate = (STATIC_DIR / rel).resolve()
        try:
            candidate.relative_to(STATIC_DIR.resolve())
        except ValueError:
            return self._error(404, "文件不存在")
        if not candidate.is_file():
            return self._error(404, "文件不存在")
        ctype = mimetypes.guess_type(str(candidate))[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
            ctype += "; charset=utf-8"
        data = candidate.read_bytes()
        self.send_response(HTTPStatus.OK)
        self._common_headers()
        if candidate.name == "index.html":
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            )
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # -- logging ---------------------------------------------------------
    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        # Keep GET noise low; API actions and errors are still visible in the terminal.
        try:
            message = fmt % args
        except Exception:
            message = str(fmt)
        if '"GET /static/' in message or '"GET /api/health' in message:
            return
        sys.stderr.write(f"[{datetime.now().strftime('%H:%M:%S')}] {message}\n")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main(argv: list[str] | None = None) -> int:
    global PORT
    parser = argparse.ArgumentParser(description="Zotero arXiv Daily 本地检索配置台")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="监听端口（默认 8765）")
    parser.add_argument("--open", action="store_true", help="启动后在默认浏览器打开")
    args = parser.parse_args(argv)
    PORT = args.port

    try:
        repo = core.get_repo_slug()
    except Exception:
        repo = core.DEFAULT_REPO

    try:
        httpd = ThreadingHTTPServer((BIND_HOST, PORT), DashboardHandler)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(f"端口 {PORT} 已被占用。请换一个端口：--port {PORT + 1}", file=sys.stderr)
        else:
            print(f"无法监听 {BIND_HOST}:{PORT}：{exc}", file=sys.stderr)
        return 1
    httpd.daemon_threads = True
    url = f"http://{BIND_HOST}:{PORT}/"
    print("=" * 64)
    print("  Zotero arXiv Daily · 检索配置台")
    print(f"  地址: {url}")
    print(f"  GitHub 仓库: {repo}")
    print(f"  配置写入: GitHub Actions Variable  CUSTOM_CONFIG")
    print(f"  本地状态: {core.STATE_DIR}")
    print("  按 Ctrl+C 停止")
    print("=" * 64, flush=True)
    try:
        STATE_DIR = core.STATE_DIR
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "dashboard.port").write_text(str(PORT), encoding="utf-8")
    except Exception:
        pass

    if args.open:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        print("\n已停止。", flush=True)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
