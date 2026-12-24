"""Runs inside a built image: does each engine load a page and submit a form?

The page is served from the container itself, so only the image can fail this.
Whether a real challenge still clears is the live check's job.
"""
import http.server
import json
import platform
import sys
import threading
import time
import urllib.error
import urllib.request

SITE = "http://127.0.0.1:8070/"


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        sent = self.rfile.read(int(self.headers.get("content-length") or 0))
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(b"<title>Local</title>GOT " + sent)

    do_POST = do_GET

    def log_message(self, *_args):
        pass


def is_solved(engine, wanted, **request):
    body = json.dumps({"url": SITE, "engine": engine, "maxTimeout": 100000, **request}).encode()
    call = urllib.request.Request("http://127.0.0.1:8191/v1", body, {"content-type": "application/json"})
    started = time.monotonic()
    try:
        answer = json.load(urllib.request.urlopen(call, timeout=130))
    except urllib.error.HTTPError as e:
        answer = json.load(e)
    solved = answer["status"] == "ok" and wanted in answer["solution"]["response"]
    print("PASS" if solved else "FAIL", engine, request["cmd"],
          "%.1fs" % (time.monotonic() - started), answer["message"][:200], flush=True)
    return solved


server = http.server.ThreadingHTTPServer(("127.0.0.1", 8070), Page)
threading.Thread(target=server.serve_forever, daemon=True).start()
for _ in range(90):
    try:
        urllib.request.urlopen("http://127.0.0.1:8191/health", timeout=2)
        break
    except OSError:
        time.sleep(1)

print("machine", platform.machine(), flush=True)
results = [is_solved(engine, wanted, **request)
           for engine in ("chrome", "stealth")
           for wanted, request in (("GOT", {"cmd": "request.get"}),
                                   ("GOT a=b", {"cmd": "request.post", "postData": "a=b"}))]
sys.exit(0 if all(results) else 1)
