"""Phase 5: show the dashboard on this PC at http://127.0.0.1:8000

    python serve.py            # serve public/ and open the browser
    python serve.py --no-open  # serve only

Serves the files in public/ and nothing else. Bound to 127.0.0.1, so only this PC can see it
(the phone version comes in Phase 7 via GitHub Pages). Port 8000, so it never clashes with
your old dashboard on 8765. Read-only for trading: there is no way to place an order through this server.

The one thing it writes is YOUR trade journal (data/journal/trades.json) via /api/journal: GET reads it,
POST {"action": add|close|update|reopen|delete, ...} changes it. Only pages served from this PC can call it:
the Host must be this server and the request must carry the X-Journal header (a page on another website
can't add that header without a CORS check this server never approves).
"""
import functools
import http.server
import json
import sys
import webbrowser
from pathlib import Path

HOST, PORT = "127.0.0.1", 8000
PUBLIC = Path(__file__).resolve().parent / "public"
API = "/api/journal"
ALLOWED_HOSTS = {f"{HOST}:{PORT}", f"localhost:{PORT}"}
MAX_BODY = 64 * 1024


class Handler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        # Always fetch fresh signals and charts instead of a cached copy.
        if self.path.split("?")[0].endswith(".json"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def log_message(self, *args):     # keep the window quiet
        pass

    # ---- trade journal API (this PC only) ----
    def _api_ok(self):
        return (self.headers.get("Host") in ALLOWED_HOSTS and self.headers.get("X-Journal") == "1"
                and self.path.split("?")[0] == API)

    def _send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        super().end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] != API:
            return super().do_GET()
        if not self._api_ok():
            return self._send_json(403, {"error": "forbidden"})
        from sd import journal
        try:
            self._send_json(200, journal.view())
        except Exception as e:
            self._send_json(500, {"error": f"journal could not be read: {type(e).__name__}"})

    def do_POST(self):
        if not self._api_ok() or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._send_json(403, {"error": "forbidden"})
        n = int(self.headers.get("Content-Length") or 0)
        if not 0 < n <= MAX_BODY:
            return self._send_json(413, {"error": "request too large"})
        from sd import journal
        try:
            d = json.loads(self.rfile.read(n))
            self._send_json(200, journal.handle(d.get("action"), d))
        except journal.JournalError as e:
            self._send_json(400, {"error": str(e)})
        except ValueError:
            self._send_json(400, {"error": "bad request"})
        except Exception as e:
            self._send_json(500, {"error": f"journal could not be saved: {type(e).__name__}"})


def main():
    handler = functools.partial(Handler, directory=str(PUBLIC))
    try:
        server = http.server.ThreadingHTTPServer((HOST, PORT), handler)
    except OSError:
        print(f"Port {PORT} is busy: the dashboard is probably already running. Opening it.")
        webbrowser.open(f"http://{HOST}:{PORT}/")
        return 0
    print(f"Dashboard: http://{HOST}:{PORT}/   (close this window to stop it)")
    if "--no-open" not in sys.argv:
        webbrowser.open(f"http://{HOST}:{PORT}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
