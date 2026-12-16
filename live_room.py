"""Mistletoe Live. One QR code, two fields, one button.

People give a name and a public Spotify link, or type a few artists. The app reads
the song list, then pairs people on a song or artist that exactly two people in the room
have. Names show only when both people say yes. Rooms are deleted after 4 hours.

    modal deploy live_room.py
"""
import hashlib
import json
import os
import re
import secrets
import threading
import time
import unicodedata
import urllib.request
from urllib.parse import parse_qs, urlparse

import modal

app = modal.App("mistletoe-live")
image = modal.Image.debian_slim(python_version="3.12").pip_install("segno==1.6.1")
if modal.is_local():
    here = os.path.dirname(os.path.abspath(__file__))
    for f in ("live.html", "join.html"):
        image = image.add_local_file(os.path.join(here, "web", f), "/site/" + f)
store = modal.Dict.from_name("mistletoe-live", create_if_missing=True)

KEEP = 4 * 3600  # seconds, then the room is gone
CODE, PID = re.compile(r"^[A-Z0-9]{4}$"), re.compile(r"^[a-f0-9]{32}$")


LINK = re.compile(r"(playlist|album|artist|track)[/:]([A-Za-z0-9]{22})")


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=12) as res:
        return res.geturl() + "\n" + res.read(3_000_000).decode("utf-8", "replace")


def norm(text):
    text = unicodedata.normalize("NFKD", text.lower())
    text = re.sub(r"\s*[(\[].*?[)\]]|\s+-\s+.*$", "", text) or text
    return "".join(c for c in text if c.isalnum())


def artist(name):
    return "a:" + norm(re.sub(r"^the\s+", "", name.strip(), flags=re.I))


PRIVATE = "This playlist is private. In Spotify, tap the three dots on the playlist, then Make public. Or type your top 5 artists here instead."


def read_playlist(link):
    """A public Spotify link or a typed list of artists in, song and artist keys out."""
    link = link.strip()
    if not re.search(r"https?:|spotify[.:]", link, re.I):
        names = [n.strip()[:50] for n in re.split(r"[,;\n]+", link)]
        items = {artist(n): [n] for n in names if norm(n)}
        if not items:
            raise ValueError("Paste a Spotify link, or type your top 5 artists.")
        return "", len(items), items
    found = re.search(r"https?://\S+", link)
    link = found.group(0) if found else link
    if "collection" in link:
        raise ValueError("Liked Songs cannot be shared. Use another playlist, or type your top 5 artists.")
    hit = LINK.search(link)
    if not hit and urlparse(link).hostname in ("spotify.link", "spotify.app.link"):
        hit = LINK.search(fetch(link))
    if not hit:
        raise ValueError("We cannot read that link. Try another one, or type your top 5 artists.")
    page = fetch("https://open.spotify.com/embed/%s/%s" % hit.groups())
    data = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    entity = (json.loads(data.group(1))["props"]["pageProps"].get("state") or {}).get("data", {}).get("entity") if data else None
    items, entity = {}, entity or {}
    tracks = entity.get("trackList") or []
    if hit.group(1) == "track" and entity:
        tracks = [{"title": entity.get("name"), "subtitle": ", ".join(a.get("name", "") for a in entity.get("artists") or [])}]
    for t in tracks:
        title, artists = t.get("title") or "", [a.strip() for a in (t.get("subtitle") or "").replace("\u00a0", " ").split(", ") if a.strip()]
        if title and artists and norm(title):
            items["s:" + norm(title) + "|" + norm(artists[0])] = [title[:70], artists[0][:50]]
            for a in artists:
                items.setdefault(artist(a), [a[:50]])
    if not items:
        raise ValueError(PRIVATE if hit.group(1) == "playlist" else "We could not open that link. Type your top 5 artists instead.")
    return str(entity.get("name") or "your playlist")[:60], sum(k[0] == "s" for k in items), items


def pair_up(room):
    """Join people on something exactly two people in the room have. Most in common first."""
    people, count = room["people"], {}
    for p in people.values():
        for k in p["items"]:
            count[k] = count.get(k, 0) + 1
    tried = {frozenset(m["ids"]) for m in room["pairs"]}
    busy = {i for m in room["pairs"] if m["state"] != "closed" for i in m["ids"]}
    free = [i for i in people if i not in busy]
    options = []
    for n, a in enumerate(free):
        for b in free[n + 1:]:
            only = [k for k in people[a]["items"] if count[k] == 2 and k in people[b]["items"]]
            if only and frozenset((a, b)) not in tried:
                best = sorted(only, key=lambda k: k[0] != "s")[0]  # a song beats an artist
                options.append((-len(only), n, a, b, people[a]["items"][best]))
    for _, _, a, b, what in sorted(options, key=lambda o: o[:2]):
        if a not in busy and b not in busy:
            busy |= {a, b}
            room["pairs"].append({"ids": [a, b], "what": what, "yes": [], "state": "asked"})
    room["rounds"] += 1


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
                cache[code] = room = {"key": key, "t": time.time(), "people": {}, "pairs": [], "rounds": 0}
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
                {"a": ids.index(m["ids"][0]), "b": ids.index(m["ids"][1]), "state": m["state"], "yes": len(m["yes"]),
                 **({"names": [people[i]["name"] for i in m["ids"]], "what": m["what"]} if m["state"] == "met" else {})}
                for m in room["pairs"] if all(i in people for i in m["ids"])]}
        if path in ("/go", "/wipe", "/guest"):
            if not host:
                return 403, {"error": "not your room"}
            if path == "/wipe":
                store.pop(code, None)
                cache.pop(code, None)
                return 200, {"ok": True}
            if path == "/guest":  # rehearsal only: a pretend person who shares songs with the first real one
                first = next(iter(people.values()), None)
                if first:
                    people[secrets.token_hex(16)] = {"name": "Test guest", "playlist": "", "songs": 3, "test": True, "items": dict([i for i in first["items"].items() ][:3])}
            else:
                pair_up(room)
            for m in room["pairs"]:  # the pretend person always says yes
                for i in m["ids"]:
                    if m["state"] == "asked" and people.get(i, {}).get("test") and i not in m["yes"]:
                        m["yes"].append(i)
            store[code] = room
            return 200, {"ok": True}
        me = str(d.get("id", ""))
        if not PID.match(me):
            return 400, {"error": "bad id"}
        if path == "/join":
            if me not in people and len(people) >= 400:
                return 400, {"error": "The room is full."}
            playlist, songs, items = d["_list"]
            people[me] = {"name": d["_name"], "playlist": playlist, "songs": songs, "items": items}
            store[code] = room
        if me not in people:
            return 404, {"error": "You are not in this room."}
        mine = [m for m in room["pairs"] if me in m["ids"]]
        m = mine[-1] if mine else None
        if path == "/leave":
            people.pop(me)
            for x in mine:
                x["state"] = "closed"
                x["yes"] = []
            store[code] = room
            return 200, {"ok": True}
        if path == "/say" and m and m["state"] == "asked" and me not in m["yes"]:
            if d.get("yes") is True:
                m["yes"].append(me)
                if len(m["yes"]) == 2:
                    m["state"] = "met"
            else:
                m["state"], m["yes"] = "closed", []
            store[code] = room
        out = {"n": len(people), "rounds": room["rounds"], "pair": None, **{k: people[me][k] for k in ("name", "playlist", "songs")}} if me in people else {}
        if m:
            other = next(i for i in m["ids"] if i != me)
            out["pair"] = {"what": m["what"], "state": m["state"], "said": me in m["yes"], "name": people[other]["name"] if m["state"] == "met" and other in people else None}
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
            if not isinstance(d, dict):
                return reply(400, {"error": "bad request"})
            if path == "/join":  # read Spotify before taking the lock, so one slow link does not hold up the room
                d["_name"] = str(d.get("name", "")).strip()[:24]
                if not d["_name"]:
                    return reply(400, {"error": "Add your name."})
                try:
                    d["_list"] = read_playlist(str(d.get("link", ""))[:500])
                except ValueError as err:
                    return reply(400, {"error": str(err)})
                except Exception as err:
                    print("playlist", type(err).__name__)
                    return reply(400, {"error": "Spotify did not answer. Try again, or type your top 5 artists."})
            with lock:
                code, body = act(path, d)
            return reply(code, body)
        except Exception as err:
            print("error", type(err).__name__)
            return reply(500, {"error": "Something broke. Try again."})

    return wsgi
