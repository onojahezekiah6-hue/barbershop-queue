#!/usr/bin/env python3
"""Barbershop virtual queue. Run: python3 server.py  (uses only the standard library)."""
import hashlib, hmac, json, os, secrets, sqlite3, threading, time
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).parent
STATIC = ROOT / "static"
DB_PATH = os.environ.get("QUEUE_DB", str(ROOT / "queue.db"))
BARBER_PIN = os.environ.get("BARBER_PIN", "1234")
WEBHOOK_SECRET = os.environ.get("WEBHOOK_SECRET", "change-me")  # for a payment gateway
PORT = int(os.environ.get("PORT", "8000"))
NO_SHOW_MINUTES = 10
BANK = {
    "bank": os.environ.get("BANK_NAME", "Example Bank"),
    "account_name": os.environ.get("ACCOUNT_NAME", "Fresh Cuts Barbershop"),
    "account_number": os.environ.get("ACCOUNT_NUMBER", "0123456789"),
}
STYLES = [("Low cut", 2000, 20), ("Fade", 3000, 30), ("Taper fade", 3500, 35),
          ("Beard trim", 1500, 15), ("Cut + beard", 4500, 45), ("Kids cut", 1500, 20)]

lock = threading.Lock()
barber_tokens = set()

def db():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    return c

def init():
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS styles(id INTEGER PRIMARY KEY, name TEXT, price INTEGER, minutes INTEGER);
        CREATE TABLE IF NOT EXISTS tickets(
          id TEXT PRIMARY KEY, name TEXT, phone TEXT, style_id INTEGER,
          status TEXT, index_no INTEGER, notify_at INTEGER DEFAULT 3,
          payment_ref TEXT, created REAL, paid_at REAL, called_at REAL, done_at REAL,
          next_cut_days INTEGER, remind_on TEXT);
        """)
        if not c.execute("SELECT 1 FROM styles").fetchone():
            c.executemany("INSERT INTO styles(name,price,minutes) VALUES(?,?,?)", STYLES)
# statuses: awaiting_payment -> pending_confirm -> queued -> serving -> done ; also cancelled, no_show

def row(r): return dict(r) if r else None

def ahead_count(c, t):
    """People who must be served before this ticket (queued ahead + the one in the chair)."""
    return c.execute("SELECT COUNT(*) FROM tickets WHERE status IN ('queued','serving') AND index_no < ?",
                     (t["index_no"],)).fetchone()[0]

def wait_minutes(c, t):
    r = c.execute("""SELECT COALESCE(SUM(s.minutes),0) FROM tickets k JOIN styles s ON s.id=k.style_id
                     WHERE k.status IN ('queued','serving') AND k.index_no < ?""", (t["index_no"],)).fetchone()
    return r[0]

def public_ticket(c, t):
    s = row(c.execute("SELECT * FROM styles WHERE id=?", (t["style_id"],)).fetchone())
    out = {k: t[k] for k in ("id", "name", "status", "index_no", "notify_at", "next_cut_days", "remind_on")}
    out["style"] = s
    if t["status"] in ("queued", "serving"):
        out["ahead"] = ahead_count(c, t)
        out["wait_minutes"] = wait_minutes(c, t)
        out["notify_now"] = out["ahead"] <= t["notify_at"]
        out["your_turn"] = t["status"] == "serving" or out["ahead"] == 0
    if t["status"] == "awaiting_payment" or t["status"] == "pending_confirm":
        out["bank"] = BANK
        out["payment_ref"] = t["payment_ref"]
        out["amount"] = s["price"]
    out["reminder_due"] = bool(t["remind_on"] and t["remind_on"] <= date.today().isoformat())
    return out

def sweep_no_shows(c):
    """A customer whose turn has been called for NO_SHOW_MINUTES without the barber starting is skipped."""
    cutoff = time.time() - NO_SHOW_MINUTES * 60
    c.execute("UPDATE tickets SET status='no_show' WHERE status='queued' AND called_at IS NOT NULL AND called_at < ?", (cutoff,))
    # mark the front of the queue as 'called' so the grace timer starts
    first = c.execute("SELECT id FROM tickets WHERE status='queued' ORDER BY index_no LIMIT 1").fetchone()
    busy = c.execute("SELECT 1 FROM tickets WHERE status='serving'").fetchone()
    if first and not busy:
        c.execute("UPDATE tickets SET called_at=COALESCE(called_at,?) WHERE id=?", (time.time(), first["id"]))

def confirm_payment(c, tid):
    t = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
    if not t or t["status"] not in ("awaiting_payment", "pending_confirm"):
        return None
    nxt = (c.execute("SELECT COALESCE(MAX(index_no),0) FROM tickets").fetchone()[0]) + 1
    c.execute("UPDATE tickets SET status='queued', index_no=?, paid_at=? WHERE id=?", (nxt, time.time(), tid))
    return nxt

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def send(self, code, obj=None, ctype="application/json", raw=None):
        body = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        self.raw_body = raw
        try: return json.loads(raw or b"{}")
        except Exception: return {}

    def is_barber(self):
        return self.headers.get("X-Barber-Token") in barber_tokens

    def do_GET(self): self.route("GET")
    def do_POST(self): self.route("POST")

    def route(self, method):
        path = urlparse(self.path).path.rstrip("/") or "/"
        try:
            if not path.startswith("/api/"):
                return self.static(path)
            data = self.body() if method == "POST" else {}
            with lock, db() as c:
                sweep_no_shows(c)
                res = self.api(c, method, path.split("/")[2:], data)
            if res is None: return self.send(404, {"error": "not found"})
            code, obj = res if isinstance(res, tuple) else (200, res)
            self.send(code, obj)
        except Exception as e:
            self.send(500, {"error": str(e)})

    def static(self, path):
        name = {"/": "index.html", "/barber": "barber.html"}.get(path, path.lstrip("/"))
        f = (STATIC / name).resolve()
        if STATIC.resolve() not in f.parents or not f.is_file():
            return self.send(404, {"error": "not found"})
        types = {".html": "text/html", ".css": "text/css", ".js": "text/javascript"}
        self.send(200, ctype=types.get(f.suffix, "application/octet-stream") + "; charset=utf-8", raw=f.read_bytes())

    def api(self, c, m, p, d):
        # ---- public / customer ----
        if m == "GET" and p == ["styles"]:
            return {"styles": [dict(r) for r in c.execute("SELECT * FROM styles")], "no_show_minutes": NO_SHOW_MINUTES}
        if m == "POST" and p == ["tickets"]:
            name = (d.get("name") or "").strip()[:60]
            sid = d.get("style_id")
            if not name or not c.execute("SELECT 1 FROM styles WHERE id=?", (sid,)).fetchone():
                return 400, {"error": "name and valid style required"}
            tid = secrets.token_urlsafe(8)
            ref = "CUT-" + secrets.token_hex(3).upper()
            c.execute("INSERT INTO tickets(id,name,phone,style_id,status,payment_ref,created,notify_at) VALUES(?,?,?,?,?,?,?,?)",
                      (tid, name, (d.get("phone") or "")[:20], sid, "awaiting_payment", ref, time.time(), 3))
            return public_ticket(c, c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone())
        if len(p) >= 2 and p[0] == "tickets":
            t = c.execute("SELECT * FROM tickets WHERE id=?", (p[1],)).fetchone()
            if not t: return 404, {"error": "ticket not found"}
            act = p[2] if len(p) > 2 else None
            if m == "GET" and act is None:
                return public_ticket(c, t)
            if m == "POST" and act == "paid" and t["status"] == "awaiting_payment":
                c.execute("UPDATE tickets SET status='pending_confirm' WHERE id=?", (t["id"],))
            elif m == "POST" and act == "notify":
                n = d.get("ahead")
                if not isinstance(n, int) or not 0 <= n <= 50: return 400, {"error": "ahead must be 0-50"}
                c.execute("UPDATE tickets SET notify_at=? WHERE id=?", (n, t["id"]))
            elif m == "POST" and act == "cancel" and t["status"] in ("awaiting_payment", "pending_confirm", "queued"):
                c.execute("UPDATE tickets SET status='cancelled' WHERE id=?", (t["id"],))
            elif m == "POST" and act == "next-cut" and t["status"] == "done":
                days = d.get("days")
                if not isinstance(days, int) or not 1 <= days <= 120: return 400, {"error": "days must be 1-120"}
                c.execute("UPDATE tickets SET next_cut_days=?, remind_on=? WHERE id=?",
                          (days, (date.today() + timedelta(days=days)).isoformat(), t["id"]))
            elif m == "POST" and act == "rejoin" and t["status"] == "no_show":
                # already paid: back of the queue with a fresh index number
                nxt = c.execute("SELECT COALESCE(MAX(index_no),0)+1 FROM tickets").fetchone()[0]
                c.execute("UPDATE tickets SET status='queued', index_no=?, called_at=NULL WHERE id=?", (nxt, t["id"]))
            else:
                return 400, {"error": "action not allowed in current state"}
            return public_ticket(c, c.execute("SELECT * FROM tickets WHERE id=?", (t["id"],)).fetchone())
        # ---- payment gateway webhook (HMAC-SHA256 of raw body in X-Signature) ----
        if m == "POST" and p == ["webhook", "payment"]:
            sig = self.headers.get("X-Signature", "")
            good = hmac.new(WEBHOOK_SECRET.encode(), self.raw_body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, good): return 401, {"error": "bad signature"}
            t = c.execute("SELECT id FROM tickets WHERE payment_ref=?", (d.get("reference"),)).fetchone()
            if not t: return 404, {"error": "unknown reference"}
            return {"index_no": confirm_payment(c, t["id"])}
        # ---- barber ----
        if m == "POST" and p == ["barber", "login"]:
            if hmac.compare_digest(str(d.get("pin", "")), BARBER_PIN):
                tok = secrets.token_urlsafe(16); barber_tokens.add(tok)
                return {"token": tok}
            return 401, {"error": "wrong PIN"}
        if p and p[0] == "barber":
            if not self.is_barber(): return 401, {"error": "login required"}
            if m == "GET" and p == ["barber", "queue"]:
                q = lambda st, order: [dict(r) for r in c.execute(
                    f"""SELECT k.id,k.name,k.phone,k.status,k.index_no,k.payment_ref,k.remind_on,s.name AS style,s.price,s.minutes
                        FROM tickets k JOIN styles s ON s.id=k.style_id WHERE k.status IN ({st}) ORDER BY {order}""")]
                today = c.execute("SELECT COUNT(*), COALESCE(SUM(s.price),0) FROM tickets k JOIN styles s ON s.id=k.style_id "
                                  "WHERE k.status='done' AND date(k.done_at,'unixepoch','localtime')=date('now','localtime')").fetchone()
                return {"serving": q("'serving'", "k.index_no"), "queued": q("'queued'", "k.index_no"),
                        "pending": q("'pending_confirm','awaiting_payment'", "k.created"),
                        "no_show": q("'no_show'", "k.index_no DESC LIMIT 10"),
                        "reminders": [dict(r) for r in c.execute(
                            "SELECT name,phone,remind_on FROM tickets WHERE remind_on IS NOT NULL AND remind_on<=date('now','+3 day') ORDER BY remind_on LIMIT 20")],
                        "today": {"served": today[0], "revenue": today[1]}}
            if m == "POST" and len(p) == 3 and p[1] in ("confirm", "start", "done", "skip", "reject"):
                tid = p[2]
                t = c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone()
                if not t: return 404, {"error": "ticket not found"}
                if p[1] == "confirm":
                    if confirm_payment(c, tid) is None: return 400, {"error": "not awaiting payment"}
                elif p[1] == "reject" and t["status"] in ("awaiting_payment", "pending_confirm"):
                    c.execute("UPDATE tickets SET status='cancelled' WHERE id=?", (tid,))
                elif p[1] == "start" and t["status"] == "queued":
                    if c.execute("SELECT 1 FROM tickets WHERE status='serving'").fetchone():
                        return 400, {"error": "finish the current customer first"}
                    c.execute("UPDATE tickets SET status='serving' WHERE id=?", (tid,))
                elif p[1] == "done" and t["status"] in ("serving", "queued"):
                    c.execute("UPDATE tickets SET status='done', done_at=? WHERE id=?", (time.time(), tid))
                elif p[1] == "skip" and t["status"] in ("queued", "serving"):
                    c.execute("UPDATE tickets SET status='no_show' WHERE id=?", (tid,))
                else:
                    return 400, {"error": "action not allowed in current state"}
                return {"ok": True}
        return None

if __name__ == "__main__":
    init()
    print(f"Queue running on http://localhost:{PORT}  (barber: /barber, PIN {BARBER_PIN})")
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
