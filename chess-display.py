#!/usr/bin/env python3
"""Show a chess team score (e.g. 1.5 : 6.5) on a Divoom Pixoo 64.

Needs Python 3.8+ and nothing else. The Pixoo must be on the same network.

  python pixoo_chess.py 1.5 6.5                       show a score once
  python pixoo_chess.py 4 4 --a "Team A" --b "Team B" set the names too
  python pixoo_chess.py                               start the control page
                                                      (for phone and PC)
Options:
  --ip 192.168.1.50   the Pixoo's address, if it is not found automatically
  --color-a 00b4ff    colour of team A (hex)
  --color-b ff7800    colour of team B (hex)
  --port 8080         port of the control page

Address, names, colours and score are remembered in pixoo_chess.json.
"""
import argparse
import base64
import json
import os
import re
import socket
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pixoo_chess.json")
DEFAULTS = {"ip": "", "a": 0.0, "b": 0.0, "name_a": "TEAM A", "name_b": "TEAM B",
            "color_a": "00b4ff", "color_b": "ff7800"}
SIZE = 64

# ---------------------------------------------------------------- drawing

# 5x7 font: five columns per character, lowest bit = top row
FONT = {c: bytes.fromhex(h) for c, h in {
    "A": "7e1111117e", "B": "7f49494936", "C": "3e41414122", "D": "7f4141221c",
    "E": "7f49494941", "F": "7f09090901", "G": "3e4149497a", "H": "7f0808087f",
    "I": "00417f4100", "J": "2040413f01", "K": "7f08142241", "L": "7f40404040",
    "M": "7f020c027f", "N": "7f0408107f", "O": "3e4141413e", "P": "7f09090906",
    "Q": "3e4151215e", "R": "7f09192946", "S": "4649494931", "T": "01017f0101",
    "U": "3f4040403f", "V": "1f2040201f", "W": "3f4038403f", "X": "6314081463",
    "Y": "0708700807", "Z": "6151494543",
    "0": "3e5149453e", "1": "00427f4000", "2": "4261514946", "3": "2141454b31",
    "4": "1814127f10", "5": "2745454539", "6": "3c4a494930", "7": "0171090503",
    "8": "3649494936", "9": "064949291e",
    "-": "0008080800", ".": "0060600000", "&": "3649552250", "/": "2010080402",
    "'": "0005030000",
}.items()}
UMLAUTS = {"Ä": "A", "Ö": "O", "Ü": "U"}
SEGMENTS = {"0": "abcdef", "1": "bc", "2": "abdeg", "3": "abcdg", "4": "bcfg",
            "5": "acdfg", "6": "acdefg", "7": "abc", "8": "abcdefg", "9": "abcdfg"}


class Canvas:
    def __init__(self):
        self.px = bytearray(SIZE * SIZE * 3)

    def rect(self, x, y, w, h, color):
        for yy in range(max(y, 0), min(y + h, SIZE)):
            for xx in range(max(x, 0), min(x + w, SIZE)):
                i = (yy * SIZE + xx) * 3
                self.px[i:i + 3] = bytes(color)


def glyphs(text):
    """Return a list of (columns, has_umlaut_dots)."""
    out = []
    for ch in text.upper():
        if ch == " ":
            out.append((bytes(3), False))
        elif UMLAUTS.get(ch, ch) in FONT:
            cols = FONT[UMLAUTS.get(ch, ch)].strip(b"\0")
            out.append((cols, ch in UMLAUTS))
    return out


def draw_name(cv, text, y, color):
    gs = glyphs(text)
    width = lambda: sum(len(c) + 1 for c, _ in gs) - 1
    while gs and width() > SIZE - 2:
        gs.pop()
    x = (SIZE - width()) // 2
    for cols, dots in gs:
        for i, bits in enumerate(cols):
            for row in range(7):
                if bits >> row & 1:
                    cv.rect(x + i, y + row, 1, 1, color)
        if dots:
            cv.rect(x + 1, y - 2, 1, 1, color)
            cv.rect(x + 3, y - 2, 1, 1, color)
        x += len(cols) + 1


def draw_digit(cv, d, x, y, w, h, t, color):
    mid = y + (h - t) // 2
    half = mid + t - y
    boxes = {"a": (x, y, w, t), "g": (x, mid, w, t), "d": (x, y + h - t, w, t),
             "f": (x, y, t, half), "b": (x + w - t, y, t, half),
             "e": (x, mid, t, y + h - mid), "c": (x + w - t, mid, t, y + h - mid)}
    for s in SEGMENTS[d]:
        cv.rect(*boxes[s], color)


def char_width(c, w, t):
    return 2 if c == "." else t if c == "1" else w


def score_width(text, w, t, gap):
    return sum(char_width(c, w, t) for c in text) + gap * (len(text) - 1)


def draw_score(cv, text, x, y, w, h, t, gap, color):
    for c in text:
        if c == ".":
            cv.rect(x, y + h - 2, 2, 2, color)
        else:
            draw_digit(cv, c, x, y, char_width(c, w, t), h, t, color)
        x += char_width(c, w, t) + gap


def render(state):
    """Return 64x64 RGB bytes."""
    cv = Canvas()
    ca, cb = (tuple(bytes.fromhex(state[k])) for k in ("color_a", "color_b"))
    a, b = "%.1f" % state["a"], "%.1f" % state["b"]
    # Largest digits that fit: (digit width, stroke, gap, space around colon)
    for w, t, gap, pad in ((9, 3, 2, 3), (7, 2, 2, 2), (6, 2, 1, 2)):
        wa, wb = score_width(a, w, t, gap), score_width(b, w, t, gap)
        total = wa + wb + 2 + 2 * pad
        if total <= SIZE:
            break
    y, h = 20, 24
    x = (SIZE - total) // 2
    draw_score(cv, a, x, y, w, h, t, gap, ca)
    colon = x + wa + pad
    cv.rect(colon, y + 7, 2, 2, (255, 255, 255))
    cv.rect(colon, y + 15, 2, 2, (255, 255, 255))
    draw_score(cv, b, colon + 2 + pad, y, w, h, t, gap, cb)
    draw_name(cv, state["name_a"], 6, ca)
    draw_name(cv, state["name_b"], 52, cb)
    return bytes(cv.px)


# ---------------------------------------------------------------- Pixoo

class PixooError(Exception):
    pass


def post_json(url, body, timeout, use_proxy=False):
    handlers = [] if use_proxy else [urllib.request.ProxyHandler({})]
    req = urllib.request.Request(url, json.dumps(body).encode(),
                                 {"Content-Type": "application/json"})
    with urllib.request.build_opener(*handlers).open(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def discover():
    """Ask Divoom's server which devices are on this network."""
    try:
        r = post_json("https://app.divoom-gz.com/Device/ReturnSameLANDevice", {}, 8, True)
        return [d["DevicePrivateIP"] for d in r.get("DeviceList") or []
                if d.get("DevicePrivateIP")]
    except (OSError, ValueError, KeyError):
        return []


class Pixoo:
    # Newer devices listen on port 9000, older ones on port 80
    ENDPOINTS = ("http://%s:9000/divoom_api", "http://%s:80/post")

    def __init__(self):
        self.url = None
        self.ip = None
        self.lock = threading.Lock()

    def command(self, url, body, timeout=10):
        r = post_json(url, body, timeout)
        code = r.get("ReturnCode", r.get("error_code"))
        if code != 0:
            raise PixooError("The Pixoo rejected %s: %s" % (body["Command"], r))

    def connect(self, ip):
        rejected = None
        for candidate in ([ip] if ip else discover()):
            for pattern in self.ENDPOINTS:
                url = pattern % candidate
                try:
                    self.command(url, {"Command": "Channel/GetIndex"}, 3)
                except PixooError as e:
                    rejected = e
                except (OSError, ValueError):
                    pass
                else:
                    self.url, self.ip = url, candidate
                    return
        if rejected:
            raise rejected
        raise PixooError("No answer from the Pixoo%s. Check that it is on the same "
                         "network, or give its address with --ip." % (" at " + ip if ip else ""))

    def show(self, state):
        with self.lock:
            if not self.url or (state["ip"] and state["ip"] != self.ip):
                self.connect(state["ip"])
            try:
                self.command(self.url, {"Command": "Draw/ResetHttpGifId"})
                self.command(self.url, {
                    "Command": "Draw/SendHttpGif", "PicNum": 1, "PicWidth": SIZE,
                    "PicOffset": 0, "PicID": 1, "PicSpeed": 1000,
                    "PicData": base64.b64encode(render(state)).decode()})
            except (OSError, ValueError) as e:
                self.url = None
                raise PixooError("Lost the connection to the Pixoo: %s" % e)
            state["ip"] = self.ip


# ---------------------------------------------------------------- state

def parse_score(value):
    text = str(value).strip().replace(",", ".").replace("½", ".5")
    if not re.fullmatch(r"\d{0,2}(\.[05]?)?", text) or text in ("", "."):
        raise ValueError("A score must be 0 to 99.5 in half-point steps, not %r" % value)
    return float(text)


def parse_color(value):
    text = str(value).strip().lstrip("#").lower()
    if not re.fullmatch(r"[0-9a-f]{6}", text):
        raise ValueError("A colour must look like 00b4ff, not %r" % value)
    return text


PARSERS = {"a": parse_score, "b": parse_score, "color_a": parse_color, "color_b": parse_color,
           "name_a": lambda v: str(v)[:30], "name_b": lambda v: str(v)[:30]}


def load_state():
    state = dict(DEFAULTS)
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            state.update({k: v for k, v in json.load(f).items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    return state


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


# ---------------------------------------------------------------- control page

PAGE = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Chess score</title>
<style>
*{box-sizing:border-box}
body{font:18px system-ui,sans-serif;background:#16181d;color:#f2f2f2;margin:0 auto;padding:16px;max-width:460px}
canvas{display:block;width:100%;max-width:300px;margin:0 auto 16px;image-rendering:pixelated;border-radius:8px}
.r{display:grid;grid-template-columns:1fr 1fr 1fr;gap:10px;margin-bottom:10px}.two{grid-template-columns:1fr 1fr}
button,input{font:inherit;color:inherit;width:100%;min-height:52px;border-radius:10px;border:1px solid #565c68;background:#2a2e37;padding:8px}
button{font-weight:600;cursor:pointer}button:active{background:#454b58}
label{font-size:14px;color:#c3c8d2}input[type=color]{padding:4px}
#m{min-height:1.5em;text-align:center;margin:12px 0}
</style></head><body>
<canvas id="c" width="64" height="64" role="img" aria-label="Preview of the display"></canvas>
<div class="r"><button id="wa">A wins</button><button id="dr">Draw</button><button id="wb">B wins</button></div>
<div class="r two"><button id="un">Undo</button><button id="re">Send again</button></div>
<div id="m" role="status"></div>
<form id="f"><div class="r two">
<label>Name A<input id="name_a" maxlength="30"></label><label>Name B<input id="name_b" maxlength="30"></label>
<label>Score A<input id="a" inputmode="decimal"></label><label>Score B<input id="b" inputmode="decimal"></label>
<label>Colour A<input id="color_a" type="color"></label><label>Colour B<input id="color_b" type="color"></label>
</div><button>Apply</button></form>
<script>
const $=i=>document.getElementById(i),F=['name_a','name_b','a','b','color_a','color_b'];
function draw(r){
  const p=atob(r.pixels),x=$('c').getContext('2d'),d=x.createImageData(64,64);
  for(let i=0;i<4096;i++){for(let j=0;j<3;j++)d.data[i*4+j]=p.charCodeAt(i*3+j);d.data[i*4+3]=255}
  x.putImageData(d,0,0);
  for(const k of F)$(k).value=k.startsWith('color')?'#'+r.state[k]:k.length==1?r.state[k].toFixed(1):r.state[k];
  $('wa').textContent='+1 '+(r.state.name_a||'A');$('wb').textContent='+1 '+(r.state.name_b||'B');
}
async function send(b){
  $('m').textContent='Sending\\u2026';
  try{
    const r=await(await fetch('/api',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)})).json();
    if(r.state)draw(r);$('m').textContent=r.error||'On the display';
  }catch(e){$('m').textContent='The script on the PC does not answer.'}
}
$('wa').onclick=()=>send({add:[1,0]});$('wb').onclick=()=>send({add:[0,1]});$('dr').onclick=()=>send({add:[.5,.5]});
$('un').onclick=()=>send({undo:1});$('re').onclick=()=>send({});
$('f').onsubmit=e=>{e.preventDefault();send({set:Object.fromEntries(F.map(k=>[k,$(k).value]))})};
fetch('/api').then(r=>r.json()).then(draw);
</script></body></html>"""


def make_handler(state, pixoo):
    history, lock = [], threading.Lock()

    def change(body):
        """Apply one request to the state; return a snapshot."""
        with lock:
            before = {k: state[k] for k in PARSERS}
            new = dict(before)
            if body.get("undo"):
                if history:
                    new = history.pop()
            else:
                for k, v in (body.get("set") or {}).items():
                    if k in PARSERS:
                        new[k] = PARSERS[k](v)
                if body.get("add"):
                    da, db = body["add"]
                    new["a"] = parse_score(new["a"] + da)
                    new["b"] = parse_score(new["b"] + db)
                if new != before:
                    history.append(before)
            state.update(new)
            save_state(state)
            return dict(state)

    class Handler(BaseHTTPRequestHandler):
        def reply(self, data, ctype="application/json", code=200):
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def reply_state(self, snap, error=None):
            self.reply(json.dumps({"state": snap, "error": error,
                                   "pixels": base64.b64encode(render(snap)).decode()}).encode())

        def do_GET(self):
            if self.path == "/":
                self.reply(PAGE.encode(), "text/html")
            elif self.path == "/api":
                self.reply_state(dict(state))
            else:
                self.reply(b"{}", code=404)

        def do_POST(self):
            if self.path != "/api" or "json" not in self.headers.get("Content-Type", ""):
                return self.reply(b"{}", code=400)
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                snap = change(body)
            except (ValueError, TypeError, AttributeError) as e:
                return self.reply_state(dict(state), str(e))
            error = None
            try:
                pixoo.show(snap)
                with lock:
                    state["ip"] = snap["ip"]
                    save_state(state)
            except PixooError as e:
                error = str(e)
            self.reply_state(snap, error)

        def log_message(self, *args):
            pass

    return Handler


def lan_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("192.0.2.1", 9))  # sends nothing, only picks the network card
            return s.getsockname()[0]
        except OSError:
            return "localhost"


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("score", nargs="*", help="score of team A and team B")
    for flag in ("--a", "--b", "--color-a", "--color-b", "--ip"):
        p.add_argument(flag)
    p.add_argument("--port", type=int, default=8080)
    args = p.parse_args()
    if len(args.score) not in (0, 2):
        p.error("give two scores, e.g. 1.5 6.5, or none to start the control page")

    state = load_state()
    wanted = {"name_a": args.a, "name_b": args.b,
              "color_a": args.color_a, "color_b": args.color_b}
    if args.score:
        wanted["a"], wanted["b"] = args.score
    try:
        state.update({k: PARSERS[k](v) for k, v in wanted.items() if v is not None})
    except ValueError as e:
        p.error(str(e))
    if args.ip:
        state["ip"] = args.ip
    pixoo = Pixoo()
    error = None
    try:
        pixoo.show(state)
        print("On the display (%s): %.1f : %.1f" % (state["ip"], state["a"], state["b"]))
    except PixooError as e:
        error = str(e)
        print(error, file=sys.stderr)
    save_state(state)
    if args.score:
        sys.exit(1 if error else 0)

    server = ThreadingHTTPServer(("", args.port), make_handler(state, pixoo))
    print("Control page on this device: http://localhost:%d" % args.port)
    print("On a phone in the same Wi-Fi: http://%s:%d" % (lan_ip(), args.port))
    print("Stop with Ctrl+C")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()