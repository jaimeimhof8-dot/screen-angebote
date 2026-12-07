"""Kleiner Server für die Angebots-Bildschirme.

Start:  python3 server.py            (Port 8765)
        PASSWORT=geheim python3 server.py   (Bearbeiten nur mit Passwort)

- /?screen=<name>        Anzeige für einen Bildschirm
- /bearbeiten.html       Bearbeiten-Seite
- GET  /api/angebote     Liste lesen
- POST /api/angebote     Liste speichern
- POST /api/bild         Bild hochladen (JSON: {name, daten: base64})
"""
import base64, json, os, re, subprocess, sys, threading, time
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ORDNER = os.path.dirname(os.path.abspath(__file__))
DATEI = os.path.join(ORDNER, "angebote.json")
BILDER = os.path.join(ORDNER, "bilder")
PASSWORT = os.environ.get("PASSWORT", "")
MAX_BILD = 8 * 1024 * 1024
SPERRE = threading.Lock()
# Was die Bearbeiten-Seite anzeigt: lokal → hochgeladen → online (oder fehler)
STATUS = {"stand": "ruhig", "meldung": "", "nummer": 0}


def pages_adresse():
    """https://github.com/NAME/REPO(.git) → https://NAME.github.io/REPO/angebote.json"""
    r = subprocess.run(["git", "remote", "get-url", "origin"], cwd=ORDNER, capture_output=True, text=True)
    m = re.search(r"github\.com[:/]([^/]+)/([^/.]+)", r.stdout)
    return f"https://{m.group(1).lower()}.github.io/{m.group(2)}/angebote.json" if m else None


def warte_bis_online(daten, nummer):
    """Fragt GitHub Pages ab, bis dort genau die gespeicherten Angebote stehen."""
    adresse = pages_adresse()
    if not adresse:
        return
    for _ in range(60):  # max. ca. 5 Minuten
        if STATUS["nummer"] != nummer:
            return  # inzwischen neu gespeichert
        try:
            with urllib.request.urlopen(f"{adresse}?t={time.time()}", timeout=10) as r:
                if json.loads(r.read().decode("utf-8")) == daten:
                    if STATUS["nummer"] == nummer:
                        STATUS.update(stand="online", meldung="Online ✓ – die Bildschirme zeigen es in max. 15 Sekunden")
                    return
        except Exception:
            pass
        time.sleep(5)
    if STATUS["nummer"] == nummer:
        STATUS.update(stand="fehler", meldung="GitHub braucht ungewöhnlich lange – bitte später nochmals Speichern drücken")


def speichern_und_veroeffentlichen(daten):
    STATUS["nummer"] += 1
    nummer = STATUS["nummer"]
    STATUS.update(stand="hochladen", meldung="Wird hochgeladen …")
    ok, meldung = veroeffentlichen()
    if not ok:
        STATUS.update(stand="fehler", meldung="Nur auf dem Mac gespeichert: " + meldung)
        return
    STATUS.update(stand="hochgeladen", meldung="Hochgeladen – warte, bis es online ist (meist unter 1 Minute) …")
    warte_bis_online(daten, nummer)


def veroeffentlichen():
    """Speichert die Änderung bei GitHub → Bildschirme holen sie von GitHub Pages."""
    if not os.path.isdir(os.path.join(ORDNER, ".git")):
        return False, "Kein GitHub-Ordner – nur lokal gespeichert"
    with SPERRE:
        def git(*args):
            return subprocess.run(["git", *args], cwd=ORDNER, capture_output=True, text=True, timeout=60)
        git("add", "-A")
        if git("diff", "--cached", "--quiet").returncode == 0:
            return True, "Nichts Neues"
        c = git("commit", "-m", "Angebote aktualisiert " + time.strftime("%Y-%m-%d %H:%M"))
        if c.returncode != 0:
            return False, "Commit fehlgeschlagen: " + c.stderr.strip()[-200:]
        p = git("push")
        if p.returncode != 0:
            return False, "Hochladen fehlgeschlagen (Internet?): " + p.stderr.strip()[-200:]
        return True, "Online veröffentlicht"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ORDNER, **kw)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def antwort(self, code, daten):
        body = json.dumps(daten).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0] == "/api/angebote":
            with open(DATEI, encoding="utf-8") as f:
                return self.antwort(200, json.load(f))
        if self.path.split("?")[0] == "/api/status":
            return self.antwort(200, STATUS)
        if self.path.split("?")[0].endswith(".py"):
            return self.send_error(404)
        return super().do_GET()

    def do_POST(self):
        if PASSWORT and self.headers.get("X-Passwort", "") != PASSWORT:
            return self.antwort(401, {"fehler": "Falsches Passwort"})
        laenge = int(self.headers.get("Content-Length", 0))
        if laenge > MAX_BILD * 2:
            return self.antwort(413, {"fehler": "Zu gross"})
        try:
            daten = json.loads(self.rfile.read(laenge))
        except ValueError:
            return self.antwort(400, {"fehler": "Ungültige Daten"})

        pfad = self.path.split("?")[0]
        if pfad == "/api/angebote":
            if not isinstance(daten.get("bildschirme"), dict):
                return self.antwort(400, {"fehler": "bildschirme fehlt"})
            tmp = DATEI + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(daten, f, ensure_ascii=False, indent=2)
            os.replace(tmp, DATEI)  # nie eine halbe Datei
            threading.Thread(target=speichern_und_veroeffentlichen, args=(daten,), daemon=True).start()
            return self.antwort(200, {"ok": True})

        if pfad == "/api/bild":
            try:
                roh = base64.b64decode(daten["daten"])
            except Exception:
                return self.antwort(400, {"fehler": "Bild unlesbar"})
            if len(roh) > MAX_BILD:
                return self.antwort(413, {"fehler": "Bild zu gross"})
            name = re.sub(r"[^a-z0-9]+", "-", str(daten.get("name", "bild")).lower()).strip("-")[:40] or "bild"
            datei = f"{name}-{int(time.time())}.jpg"
            os.makedirs(BILDER, exist_ok=True)
            with open(os.path.join(BILDER, datei), "wb") as f:
                f.write(roh)
            return self.antwort(200, {"pfad": "bilder/" + datei})

        return self.antwort(404, {"fehler": "Unbekannt"})


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    a = pages_adresse()
    STATUS["anzeige"] = a.rsplit("/", 1)[0] + "/" if a else ""
    print(f"Bearbeiten: http://localhost:{port}/bearbeiten.html  (Passwort {'an' if PASSWORT else 'aus'})")
    # nur vom eigenen Mac erreichbar – die Bildschirme lesen von GitHub Pages
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
