"""Mistletoe demo server. Standard library only.

    python3 server.py          then open http://localhost:8016
    python3 server.py --warm   fill the cache for the demo states
"""
import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mistletoe import agent, signals

ROOT = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("PORT", "8016"))


class Handler(BaseHTTPRequestHandler):
    def send(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            with open(os.path.join(ROOT, "web", "index.html"), "rb") as f:
                self.send(200, f.read(), "text/html")
        elif self.path == "/api/people":
            people = signals.load_people()
            for p in people:  # the page never receives amounts either
                p["trading"] = {"weeks": len(p["trading"]["weekly_pnl"])}
            self.send(200, people)
        else:
            self.send(404, {"error": "not found"})

    def do_POST(self):
        if self.path not in ("/api/match", "/api/graph"):
            return self.send(404, {"error": "not found"})
        try:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
            if self.path == "/api/graph":
                return self.send(200, signals.graph(signals.load_people(), body.get("share")))
            self.send(200, agent.match(body["person"], body.get("share")))
        except Exception as err:  # show the failure in the page, do not hide it
            self.send(500, {"error": str(err)})

    def log_message(self, *args):
        pass


def warm():
    names = [p["name"] for p in signals.load_people()]
    states = [(n, None) for n in names]
    states += [("Chloe", {"Chloe": {"trading": False}}), ("Maya", {"Maya": {"spotify": False}}),
               ("Ravi", {"Ravi": {"trading": False}}), ("Ines", {"Ines": {"kindle": False}})]

    def run(state):
        out = agent.match(*state)
        beaten = sum(1 for v in out["grinch"] if not v.get("lands"))
        return "%-6s %-28s -> %-6s grinch beaten %d of %d %s" % (
            state[0], json.dumps(state[1] or {}), out["introduce"], beaten, len(out["grinch"]), out["guard"] or "")

    with ThreadPoolExecutor(4) as pool:
        for line in pool.map(run, states):
            print(line)


if __name__ == "__main__":
    if "--warm" in sys.argv:
        warm()
    else:
        print("Mistletoe on http://localhost:%d" % PORT)
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
