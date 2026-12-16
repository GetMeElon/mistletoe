"""Mistletoe Live. A room full of people, one QR code, one button.

Phones turn each line of a Spotify Wrapped into a salted fingerprint before
anything is sent, so this app stores fingerprints, not music. A name and the
shared line arrive only with a yes, and are shown only when both people say yes.

    modal deploy live_room.py
"""
import hashlib
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import parse_qs

import modal

app = modal.App("mistletoe-live")
image = modal.Image.debian_slim(python_version="3.12").pip_install("segno==1.6.1")
if modal.is_local():
    here = os.path.dirname(os.path.abspath(__file__))
    for f in ("live.html", "join.html"):
        image = image.add_local_file(os.path.join(here, "web", f), "/site/" + f)
store = modal.Dict.from_name("mistletoe-live", create_if_missing=True)

KEEP = 4 * 3600  # seconds, then the room is gone
CODE, PID, FP = re.compile(r"^[A-Z0-9]{4}$"), re.compile(r"^[a-f0-9]{32}$"), re.compile(r"^[a-f0-9]{16}$")


def pair_up(room):
    """Join people on something exactly two people in the room hold. Rarest bond first."""
    people, count = room["people"], {}
    for p in people.values():
        for fp in p["prints"]:
            count[fp] = count.get(fp, 0) + 1
    tried = {frozenset(m["ids"]) for m in room["pairs"]}
    busy = {i for m in room["pairs"] if m["state"] != "closed" for i in m["ids"]}
    free = [i for i in people if i not in busy]
    options = []
    for n, a in enumerate(free):
        for b in free[n + 1:]:
            only = [fp for fp in people[a]["prints"] if fp in people[b]["prints"] and count[fp] == 2]
            if only and frozenset((a, b)) not in tried:
                options.append((-len(only), n, a, b, only[0]))
    made = 0
    for _, _, a, b, fp in sorted(options):
        if a not in busy and b not in busy:
            busy |= {a, b}
            made += 1
            room["pairs"].append({"ids": [a, b], "fp": fp, "yes": {}, "state": "asked"})
    room["rounds"] += 1
    return made


@app.function(schedule=modal.Period(hours=1))
def sweep():
    """Delete rooms past their time, even if nobody opens them again."""
    for code, room in list(store.items()):
        if time.time() - room["t"] > KEEP:
            store.pop(code, None)


# one container on purpose, so one lock guards the room
@app.function(image=image, max_containers=1, scaledown_window=1200, timeout=120)
@modal.concurrent(max_inputs=200)
@modal.wsgi_app(label="mistletoe-live")
def web():
    import io

    import segno

    lock, cache = threading.Lock(), {}

    def load(code):
        room = cache.get(code) or store.get(code)
        if room and time.time() - room["t"] > KEEP:
            store.pop(code, None)
            cache.pop(code, None)
            return None
        if room:
            cache[code] = room
        return room

    def act(path, d):
        code = str(d.get("c", ""))
        if not CODE.match(code):
            return 400, {"error": "bad code"}
        room, key = load(code), hashlib.sha256(str(d.get("key", "")).encode()).hexdigest()
        if path == "/open":
            if room and room["key"] != key:
                return 409, {"error": "code in use"}
            if not room:
                cache[code] = room = {"key": key, "t": time.time(), "salt": secrets.token_hex(8), "people": {}, "pairs": [], "rounds": 0}
                store[code] = room
            return 200, {"ok": True}
        if not room:
            return 404, {"error": "This room has closed."}
        people, host = room["people"], secrets.compare_digest(room["key"], key)
        ids = list(people)
        if path == "/screen":
            if not host:
                return 403, {"error": "not your room"}
            return 200, {"n": len(ids), "rounds": room["rounds"], "pairs": [
                {"a": ids.index(m["ids"][0]), "b": ids.index(m["ids"][1]), "state": m["state"], "yes": sum(1 for y in m["yes"].values() if y),
                 **({"names": [m["yes"][i]["name"] for i in m["ids"]], "what": m["yes"][m["ids"][0]]["what"]} if m["state"] == "met" else {})}
                for m in room["pairs"] if all(i in people for i in m["ids"])]}
        if path in ("/go", "/wipe"):
            if not host:
                return 403, {"error": "not your room"}
            if path == "/wipe":
                store.pop(code, None)
                cache.pop(code, None)
                return 200, {"ok": True}
            made = pair_up(room)
            store[code] = room
            return 200, {"made": made}
        me = str(d.get("id", ""))
        if path == "/salt":
            return 200, {"salt": room["salt"]}
        if not PID.match(me):
            return 400, {"error": "bad id"}
        if path == "/join":
            prints = [p for p in d.get("prints", []) if isinstance(p, str) and FP.match(p)][:25]
            if not prints:
                return 400, {"error": "Add at least one artist or song."}
            if me not in people and len(people) >= 400:
                return 400, {"error": "The room is full."}
            people[me] = {"prints": sorted(set(prints))}
            store[code] = room
            return 200, {"ok": True}
        if me not in people:
            return 404, {"error": "You are not in this room."}
        mine = [m for m in room["pairs"] if me in m["ids"]]
        m = mine[-1] if mine else None
        if path == "/leave":
            people.pop(me)
            for x in mine:
                x["state"] = "closed"
                x["yes"] = {}
            store[code] = room
            return 200, {"ok": True}
        if path == "/say" and m and m["state"] == "asked" and me not in m["yes"]:
            if d.get("yes") is True:
                m["yes"][me] = {"name": str(d.get("name", ""))[:24], "what": str(d.get("what", ""))[:60]}
                if len(m["yes"]) == 2:
                    m["state"] = "met"
            else:
                m["state"], m["yes"] = "closed", {}
            store[code] = room
        out = {"n": len(ids), "rounds": room["rounds"], "pair": None}
        if m:
            other = next(i for i in m["ids"] if i != me)
            out["pair"] = {"fp": m["fp"], "state": m["state"], "said": me in m["yes"], "name": m["yes"][other]["name"] if m["state"] == "met" else None}
        return 200, out

    def wsgi(env, start):
        def reply(code, body, kind="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            start(f"{code} X", [("Content-Type", kind), ("Content-Length", str(len(data))), ("Cache-Control", "no-store"),
                                ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer")])
            return [data]
        path = env.get("PATH_INFO", "/")
        try:
            if env["REQUEST_METHOD"] == "GET":
                page = "live.html" if path == "/" else "join.html" if re.match(r"^/[A-Z0-9]{4}$", path) else None
                if page:
                    with open("/site/" + page, "rb") as f:
                        return reply(200, f.read(), "text/html; charset=utf-8")
                code = parse_qs(env.get("QUERY_STRING", "")).get("c", [""])[0]
                if path == "/qr.svg" and CODE.match(code):
                    out = io.BytesIO()
                    segno.make("https://" + env["HTTP_HOST"] + "/" + code, error="m").save(out, kind="svg", scale=10, border=2, dark="#4B0A26", light="#ffffff")
                    return reply(200, out.getvalue(), "image/svg+xml")
                return reply(404, {"error": "not found"})
            size = int(env.get("CONTENT_LENGTH") or 0)
            if not 0 < size <= 4000:
                return reply(400, {"error": "bad request"})
            d = json.loads(env["wsgi.input"].read(size))
            with lock:
                code, body = act(path, d if isinstance(d, dict) else {})
            return reply(code, body)
        except Exception as err:
            print("error", type(err).__name__)
            return reply(500, {"error": "Something broke. Try again."})

    return wsgi
