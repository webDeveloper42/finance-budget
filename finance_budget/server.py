"""Finance Budget web server: the budget page and its API, on this computer only.

    finance-budget web [--port 8766] [--file BUDGET.db] [--open]

Listens on 127.0.0.1 and refuses other hostnames, so nothing outside this computer can reach it.
Uses only the Python standard library. The page talks to the same engine as the terminal app
(webapi.BudgetApi), so the numbers and rules are identical.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .model import data_dir, default_path
from .webapi import BudgetApi, BudgetError

STATIC = Path(__file__).resolve().parent / "static"
PAGE_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/icons.js": ("icons.js", "text/javascript; charset=utf-8"),
}
LOOPBACK = {"127.0.0.1", "localhost", "[::1]"}
MAX_JSON = 2 * 1024 * 1024
MAX_UPLOAD = 25 * 1024 * 1024      # a bank CSV/OFX/QFX file
SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]")
DEFAULT_PORT = 8766


class App:
    """The one budget engine this server talks to, and the folder uploaded bank files wait in."""

    def __init__(self, budget_file):
        self.budget_file = os.path.abspath(os.path.expanduser(budget_file))
        folder = Path(self.budget_file).parent
        folder.mkdir(parents=True, exist_ok=True)
        self.incoming = folder / "incoming"
        self.budget = BudgetApi(self.budget_file)
        self._sweep()

    def _sweep(self):
        """Bank files left over from an import you never finished are removed after a day."""
        if not self.incoming.is_dir():
            return
        for f in self.incoming.iterdir():
            try:
                if f.is_file() and time.time() - f.stat().st_mtime > 86400:
                    f.unlink()
            except OSError:
                pass

    def save_upload(self, stream, name, length):
        name = SAFE_NAME.sub("_", os.path.basename(name or "")).strip(" .")[:120] or "upload"
        self.incoming.mkdir(mode=0o700, exist_ok=True)
        target = self.incoming / name
        left = length
        with open(target, "wb") as out:
            while left > 0:
                chunk = stream.read(min(1 << 20, left))
                if not chunk:
                    break
                out.write(chunk)
                left -= len(chunk)
        if left:
            try:
                target.unlink()
            except OSError:
                pass
            raise BudgetError("The upload was cut off. Try again")
        return {"name": name}

    def uploaded(self, name):
        if not isinstance(name, str) or not name or SAFE_NAME.search(name) or name.startswith("."):
            raise BudgetError("Choose the file again")
        path = self.incoming / name
        if not path.is_file():
            raise BudgetError("Choose the file again")
        return path


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "FinanceBudget"
        sys_version = ""

        def log_request(self, code="-", size="-"):  # quiet unless something fails
            if str(code).startswith(("4", "5")):
                super().log_request(code, size)

        # ── guards ──────────────────────────────────────────────────────
        def _host_allowed(self):
            """Other hostnames are refused, so a web page can't reach this through DNS rebinding."""
            host = (self.headers.get("Host") or "").lower()
            return host.rsplit(":", 1)[0] in LOOPBACK

        def _same_origin(self):
            origin = self.headers.get("Origin")
            return not origin or urlsplit(origin).netloc.lower() == (self.headers.get("Host") or "").lower()

        def _send(self, status, body, content_type="application/json", disposition=None, cache="no-store"):
            if not isinstance(body, (bytes, bytearray)):
                body = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            if content_type.startswith("text/html"):
                self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                                 "style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; "
                                 "object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
            if disposition:
                self.send_header("Content-Disposition", disposition)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _guarded(self, call):
            try:
                result = call()
            except BudgetError as error:
                return self._send(400, {"error": str(error)})
            except Exception:  # noqa: BLE001
                traceback.print_exc()
                return self._send(500, {"error": "Something went wrong. Nothing else was changed. See the Finance Budget log."})
            if result is None:
                return self._send(404, {"error": "Not found"})
            return self._send(200, result)

        # ── reading ─────────────────────────────────────────────────────
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self._host_allowed():
                self.close_connection = True
                return self._send(403, {"error": "Forbidden"})
            parts = urlsplit(self.path)
            path, query = parts.path, parse_qs(parts.query)
            one = lambda k: (query.get(k) or [None])[0]  # noqa: E731
            number = lambda k: int(one(k)) if (one(k) or "").isdigit() else None  # noqa: E731
            if path in PAGE_FILES:
                name, kind = PAGE_FILES[path]
                return self._send(200, (STATIC / name).read_bytes(), kind)
            if path == "/favicon.ico":
                return self._send(204, b"", "image/x-icon")
            b = app.budget
            if path == "/api/budget/state":
                return self._guarded(lambda: b.state(one("month"), one("hidden") == "1"))
            if path == "/api/budget/scheduled":
                return self._guarded(b.scheduled)
            if path == "/api/budget/reports":
                return self._guarded(lambda: b.reports(one("month"), one("span") or 3))
            if path == "/api/budget/plan":
                return self._guarded(lambda: b.plan(one("month")))
            if path == "/api/budget/register":
                return self._guarded(lambda: b.register(number("account")))
            if path == "/api/budget/category":
                return self._guarded(lambda: b.category(one("month"), number("id")))
            if path == "/api/budget/export":
                try:
                    body = b.export_csv()
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
                    return self._send(500, {"error": "That download didn't work. See the Finance Budget log."})
                if isinstance(body, str):
                    body = body.encode()
                return self._send(200, body, "text/csv; charset=utf-8",
                                  disposition='attachment; filename="budget-transactions.csv"')
            return self._send(404, {"error": "Not found"})

        # ── changing ────────────────────────────────────────────────────
        def do_POST(self):
            parts = urlsplit(self.path)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if parts.path == "/api/upload":
                self.close_connection = True  # a refused upload's unread bytes can't be read as a next request
                # Other sites' pages can't set this header without a preflight, and preflights are never answered.
                if not (self._host_allowed() and self._same_origin() and self.headers.get("X-Capture-Upload") == "1"):
                    return self._send(403, {"error": "Forbidden"})
                if length < 0 or length > MAX_UPLOAD:
                    return self._send(413, {"error": "That file is too big"})
                name = (parse_qs(parts.query).get("path") or [""])[0]
                return self._guarded(lambda: app.save_upload(self.rfile, name, length))
            json_type = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() == "application/json"
            if not (self._host_allowed() and self._same_origin() and json_type):
                self.close_connection = True
                return self._send(403, {"error": "Forbidden"})
            if length < 0 or length > MAX_JSON:
                self.close_connection = True
                return self._send(413, {"error": "That's too long"})
            try:
                data = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                data = None
            if not isinstance(data, dict):
                return self._send(400, {"error": "Bad request"})
            b = app.budget
            if parts.path == "/api/budget/do":
                return self._guarded(lambda: b.do(data.get("action"), data))
            if parts.path == "/api/budget/import/preview":
                return self._guarded(lambda: b.import_preview(str(app.uploaded(data.get("file"))), data))
            if parts.path == "/api/budget/import/commit":
                return self._guarded(lambda: self._commit(data))
            return self._send(404, {"error": "Not found"})

        def _commit(self, data):
            """Imports the bank file, then clears it out of the incoming folder."""
            path = app.uploaded(data.get("file"))
            result = app.budget.import_commit(str(path), data)
            try:
                path.unlink()
            except OSError:
                pass
            return result

    return Handler


def serve(budget_file=None, port=None, open_browser=False):
    port = port or int(os.environ.get("FINANCE_BUDGET_PORT") or DEFAULT_PORT)
    app = App(budget_file or os.environ.get("FINANCE_BUDGET_FILE") or default_path())
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))
    except OSError:
        sys.exit(f"Port {port} is busy. Is Finance Budget already running? Open http://127.0.0.1:{port}/ "
                 f"or try: finance-budget web --port {port + 1}")
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"Finance Budget is running at {url}\nYour budget: {app.budget_file}\nPress Ctrl+C to stop.", flush=True)
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()
        app.budget.close()


def main(argv=None):
    p = argparse.ArgumentParser(prog="finance-budget web", description="Run Finance Budget in your browser, on this computer only.")
    p.add_argument("--port", type=int, default=None, help=f"default {DEFAULT_PORT} (or FINANCE_BUDGET_PORT)")
    p.add_argument("-f", "--file", default=None, help=f"budget file (default: {os.path.join(data_dir(), 'budget.db')})")
    p.add_argument("--open", action="store_true", help="open the page in your browser once it's running")
    a = p.parse_args(argv)
    serve(a.file, a.port, a.open)


if __name__ == "__main__":
    main()
