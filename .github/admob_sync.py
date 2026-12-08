#!/usr/bin/env python3
"""Holt die Tageseinnahmen von Handwritten aus der AdMob-Schnittstelle.

Nur Python-Standardbibliothek, keine Installation nötig.

  python3 admob_sync.py einrichten ~/Downloads/client_secret_....json
      Einmalig: liest die OAuth-Datei aus der Google Cloud Console ein und
      öffnet die Google-Anmeldung im Browser. Danach liegt ein Zugangsschlüssel
      (nur lesend, nur Berichte) in ~/Library/Application Support/Handwritten-AdMob/.

  python3 admob_sync.py abrufen [--tage 45]
      Gibt die Tageswerte der letzten Tage als JSON aus:
      {"through": "2026-12-07", "currency": "EUR", "days": {"2026-12-01": {"e": 0.42, "n": 55}, ...}}

  python3 admob_sync.py status
      Zeigt, ob die Einrichtung vollständig ist.

  python3 admob_sync.py github
      Hinterlegt den Zugang als verschlüsselte „Secrets“ im GitHub-Repository
      der öffentlichen Seite. Danach gleicht GitHub alle 15 Minuten selbst ab,
      auch wenn der Mac aus ist. Die Werte werden nicht angezeigt.

  python3 admob_sync.py zusammenfuehren data.json
      (läuft bei GitHub) Holt die letzten 45 Tage und schreibt sie in data.json.
      Zugang aus den Umgebungsvariablen ADMOB_CLIENT_ID, ADMOB_CLIENT_SECRET,
      ADMOB_REFRESH_TOKEN.

Die Zugangsdaten verlassen den Mac nie; sie gehen nur an Google.
"""
import base64
import datetime as dt
import hashlib
import http.server
import json
import os
import secrets
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
import webbrowser

DIR = os.path.expanduser("~/Library/Application Support/Handwritten-AdMob")
CLIENT = os.path.join(DIR, "client.json")
TOKEN = os.path.join(DIR, "token.json")
SCOPE = "https://www.googleapis.com/auth/admob.report"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://admob.googleapis.com/v1"
REPO = "huelsenfrucht-gif/handwritten-einnahmen"
ENV = ("ADMOB_CLIENT_ID", "ADMOB_CLIENT_SECRET", "ADMOB_REFRESH_TOKEN")


def _env():
    return all(os.environ.get(k) for k in ENV)


class Fehler(Exception):
    pass


def _write_private(path, data):
    os.makedirs(DIR, mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)


def _read(path):
    with open(path) as f:
        return json.load(f)


def _post(url, fields):
    req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode(), method="POST")
    return _send(req)


def _send(req):
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            msg = json.loads(body)
            msg = msg.get("error_description") or (msg.get("error") or {}).get("message") or body
        except ValueError:
            msg = body
        if isinstance(msg, dict):
            msg = json.dumps(msg)
        raise Fehler("Google antwortet mit Fehler %s: %s" % (e.code, str(msg)[:400]))
    except urllib.error.URLError as e:
        raise Fehler("Keine Verbindung zu Google: %s" % e.reason)


def _client():
    if _env():
        return {"client_id": os.environ["ADMOB_CLIENT_ID"], "client_secret": os.environ["ADMOB_CLIENT_SECRET"]}
    if not os.path.exists(CLIENT):
        raise Fehler("Noch nicht eingerichtet. Zuerst: python3 admob_sync.py einrichten <client_secret-Datei>")
    c = _read(CLIENT)
    c = c.get("installed") or c.get("web") or c
    if not c.get("client_id") or not c.get("client_secret"):
        raise Fehler("Die OAuth-Datei enthält keine client_id/client_secret. Bitte als Typ „Desktop-App“ anlegen.")
    return c


# ---------- Einrichten (Anmeldung im Browser) ----------

def einrichten(path):
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        raise Fehler("Datei nicht gefunden: %s" % path)
    raw = _read(path)
    c = raw.get("installed") or raw.get("web")
    if not c:
        raise Fehler("Das ist keine OAuth-Datei aus der Google Cloud Console (Typ „Desktop-App“).")
    _write_private(CLIENT, raw)

    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    result = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if "code" not in q and "error" not in q:
                self.send_response(404)
                self.end_headers()
                return
            result.update({k: v[0] for k, v in q.items()})
            ok = "code" in q and q.get("state", [""])[0] == state
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            text = "Fertig. Du kannst dieses Fenster schließen." if ok else "Anmeldung abgebrochen."
            self.wfile.write(("<p style='font:20px sans-serif;margin:40px'>%s</p>" % text).encode("utf-8"))

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    redirect = "http://127.0.0.1:%d" % srv.server_port
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": c["client_id"], "redirect_uri": redirect, "response_type": "code",
        "scope": SCOPE, "access_type": "offline", "prompt": "consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    print("Im Browser öffnet sich die Google-Anmeldung. Falls nicht, diese Adresse öffnen:\n" + url + "\n")
    webbrowser.open(url)
    srv.timeout = 300
    t = threading.Thread(target=lambda: [srv.handle_request() for _ in range(5) if not result], daemon=True)
    t.start()
    t.join(300)
    srv.server_close()
    if result.get("state") != state or "code" not in result:
        raise Fehler("Anmeldung nicht abgeschlossen (%s)." % result.get("error", "keine Antwort"))
    tok = _post(TOKEN_URL, {
        "code": result["code"], "client_id": c["client_id"], "client_secret": c["client_secret"],
        "redirect_uri": redirect, "grant_type": "authorization_code", "code_verifier": verifier,
    })
    if not tok.get("refresh_token"):
        raise Fehler("Google hat keinen dauerhaften Schlüssel geliefert. Bitte einrichten erneut ausführen.")
    _write_private(TOKEN, {"refresh_token": tok["refresh_token"]})
    acc = konto(tok["access_token"])
    print("Verbunden mit AdMob-Konto %s (Währung %s)." % (acc.get("publisherId"), acc.get("currencyCode")))


# ---------- Abrufen ----------

def zugang():
    c = _client()
    if _env():
        refresh = os.environ["ADMOB_REFRESH_TOKEN"]
    elif not os.path.exists(TOKEN):
        raise Fehler("Noch nicht angemeldet. Zuerst: python3 admob_sync.py einrichten <client_secret-Datei>")
    else:
        refresh = _read(TOKEN)["refresh_token"]
    tok = _post(TOKEN_URL, {
        "refresh_token": refresh, "client_id": c["client_id"],
        "client_secret": c["client_secret"], "grant_type": "refresh_token",
    })
    return tok["access_token"]


def _api(access, path, body=None):
    req = urllib.request.Request(API + path, method="POST" if body is not None else "GET",
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Authorization", "Bearer " + access)
    if body is not None:
        req.add_header("Content-Type", "application/json")
    return _send(req)


def konto(access):
    r = _api(access, "/accounts")
    accs = r.get("account") if isinstance(r, dict) else None
    if isinstance(accs, list) and accs:
        return accs[0]
    if isinstance(r, dict) and r.get("publisherId"):
        return r
    raise Fehler("Kein AdMob-Konto gefunden. Mit dem Google-Konto anmelden, das AdMob nutzt.")


def _d(d):
    return {"year": d.year, "month": d.month, "day": d.day}


def auswerten(stream, start, end):
    """Wandelt die Berichtsantwort in {Datum: {e, n}} um; Tage ohne Zeile werden 0 €."""
    days, cur = {}, "EUR"
    for msg in stream if isinstance(stream, list) else [stream]:
        if "header" in msg:
            cur = ((msg["header"].get("localizationSettings") or {}).get("currencyCode")) or cur
        row = msg.get("row")
        if not row:
            continue
        raw = row["dimensionValues"]["DATE"]["value"]
        day = "%s-%s-%s" % (raw[:4], raw[4:6], raw[6:8])
        mv = row.get("metricValues", {})
        e = int(mv.get("ESTIMATED_EARNINGS", {}).get("microsValue", 0) or 0) / 1e6
        n = int(mv.get("IMPRESSIONS", {}).get("integerValue", 0) or 0)
        days[day] = {"e": round(e, 4), "n": n}
    if days:
        d = dt.date.fromisoformat(min(days))
        while d <= end:
            days.setdefault(d.isoformat(), {"e": 0, "n": 0})
            d += dt.timedelta(days=1)
    return {"through": end.isoformat(), "currency": cur, "days": dict(sorted(days.items()))}


def abrufen(tage=45):
    access = zugang()
    acc = konto(access)
    end = dt.date.today()  # der laufende Tag ist vorläufig und wird beim nächsten Abruf überschrieben
    start = end - dt.timedelta(days=max(1, tage) - 1)
    stream = _api(access, "/accounts/%s/networkReport:generate" % acc["publisherId"], {"reportSpec": {
        "dateRange": {"startDate": _d(start), "endDate": _d(end)},
        "dimensions": ["DATE"],
        "metrics": ["ESTIMATED_EARNINGS", "IMPRESSIONS"],
        "localizationSettings": {"currencyCode": "EUR", "languageCode": "de-DE"},
    }})
    return auswerten(stream, start, end)


def zusammenfuehren(path, tage=45):
    """Schreibt die AdMob-Werte in data.json (Kosten bleiben). Gibt zurück, ob sich Tageswerte geändert haben."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    r = abrufen(tage)
    days = dict(data.get("days") or {})
    before = json.dumps(days, sort_keys=True)
    days.update(r["days"])
    data["days"] = dict(sorted(days.items()))
    data["v"] = 1
    data["sync"] = {"at": dt.datetime.now().astimezone().replace(microsecond=0).isoformat(), "through": r["through"]}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
    return json.dumps(data["days"], sort_keys=True) != before


def github():
    c = _client()
    if not os.path.exists(TOKEN):
        raise Fehler("Noch nicht angemeldet. Zuerst: python3 admob_sync.py einrichten <client_secret-Datei>")
    werte = {"ADMOB_CLIENT_ID": c["client_id"], "ADMOB_CLIENT_SECRET": c["client_secret"],
             "ADMOB_REFRESH_TOKEN": _read(TOKEN)["refresh_token"]}
    for name, wert in werte.items():
        try:
            p = subprocess.run(["gh", "secret", "set", name, "-R", REPO], input=wert, text=True,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        except FileNotFoundError:
            raise Fehler("Das Programm „gh“ (GitHub) fehlt auf diesem Mac.")
        if p.returncode:
            raise Fehler("GitHub hat %s nicht gespeichert: %s" % (name, p.stderr.strip()[:300]))
    subprocess.run(["gh", "workflow", "run", "abgleich.yml", "-R", REPO], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("Zugang bei GitHub hinterlegt. Die öffentliche Seite gleicht ab jetzt alle 15 Minuten mit AdMob ab.")


def main(argv):
    try:
        if len(argv) >= 3 and argv[1] == "einrichten":
            # bei mehreren passenden Downloads die neueste Datei nehmen
            einrichten(max(argv[2:], key=lambda f: os.path.getmtime(f) if os.path.exists(f) else 0))
        elif len(argv) >= 2 and argv[1] == "abrufen":
            tage = int(argv[3]) if len(argv) == 4 and argv[2] == "--tage" else 45
            print(json.dumps(abrufen(tage), ensure_ascii=False))
        elif len(argv) == 2 and argv[1] == "github":
            github()
        elif len(argv) == 3 and argv[1] == "zusammenfuehren":
            if not _env():
                print("::notice::Kein AdMob-Zugang hinterlegt, Daten bleiben unverändert.")
                return 0
            try:
                changed = zusammenfuehren(argv[2])
            except Fehler as e:
                # alte Zahlen bleiben stehen, die Seite wird trotzdem veröffentlicht
                print("::warning::AdMob-Abgleich fehlgeschlagen: %s" % e)
                return 0
            out = os.environ.get("GITHUB_OUTPUT")
            if out:
                with open(out, "a") as f:
                    f.write("changed=%s\n" % ("true" if changed else "false"))
            print("Abgeglichen, Tageswerte %s." % ("geändert" if changed else "unverändert"))
        elif len(argv) == 2 and argv[1] == "status":
            print("OAuth-Datei: %s" % ("ja" if os.path.exists(CLIENT) else "fehlt"))
            print("Angemeldet: %s" % ("ja" if os.path.exists(TOKEN) else "nein"))
        else:
            print(__doc__)
            return 2
    except Fehler as e:
        print("Fehler: %s" % e, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
