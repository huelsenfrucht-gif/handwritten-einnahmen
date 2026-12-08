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

  python3 admob_sync.py apple <AuthKey_….p8> <Issuer-ID> <Anbieter-Nr>
      Einmalig: prüft den App-Store-Connect-Schlüssel (Rolle „Verkauf und
      Berichte“) mit einem Abruf und hinterlegt ihn als Secrets bei GitHub.
      Danach kommen die Downloads je Tag mit in die öffentliche Seite.

  python3 admob_sync.py zusammenfuehren data.json
      (läuft bei GitHub) Holt die letzten 45 Tage und schreibt sie in data.json.
      Zugang aus den Umgebungsvariablen ADMOB_CLIENT_ID, ADMOB_CLIENT_SECRET,
      ADMOB_REFRESH_TOKEN.

Die Zugangsdaten verlassen den Mac nie; sie gehen nur an Google.
"""
import base64
import csv
import datetime as dt
import gzip
import io
import tempfile
import time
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
ASC_ENV = ("ASC_ISSUER_ID", "ASC_KEY_ID", "ASC_VENDOR", "ASC_PRIVATE_KEY")
ASC_API = "https://api.appstoreconnect.apple.com/v1/salesReports"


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


# ---------- Apple: Downloads aus den Verkaufsberichten ----------

def _b64(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _der_zu_roh(der):
    """ECDSA-Signatur von openssl (DER) in das JWT-Format r||s (je 32 Byte)."""
    i = 2 if der[1] < 0x80 else 2 + (der[1] & 0x7F)
    out = b""
    for _ in range(2):
        assert der[i] == 0x02
        n = der[i + 1]
        out += der[i + 2:i + 2 + n].lstrip(b"\x00").rjust(32, b"\x00")
        i += 2 + n
    return out


def _asc_token(issuer, key_id, key_pem):
    head = _b64(json.dumps({"alg": "ES256", "kid": key_id, "typ": "JWT"}).encode())
    now = int(time.time())
    body = _b64(json.dumps({"iss": issuer, "iat": now, "exp": now + 1100, "aud": "appstoreconnect-v1"}).encode())
    msg = (head + "." + body).encode()
    fd, path = tempfile.mkstemp(suffix=".p8")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(key_pem)
        p = subprocess.run(["openssl", "dgst", "-sha256", "-sign", path], input=msg,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    finally:
        os.remove(path)
    if p.returncode:
        raise Fehler("Der Apple-Schlüssel ließ sich nicht lesen (.p8-Datei prüfen).")
    return head + "." + body + "." + _b64(_der_zu_roh(p.stdout))


def _asc_tag(token, vendor, day):
    """Ein Tag aus dem Verkaufsbericht: Downloads, erneute Downloads, Updates, Länder. None = noch kein Bericht."""
    q = urllib.parse.urlencode({
        "filter[frequency]": "DAILY", "filter[reportType]": "SALES", "filter[reportSubType]": "SUMMARY",
        "filter[vendorNumber]": vendor, "filter[reportDate]": day, "filter[version]": "1_0"})
    req = urllib.request.Request(ASC_API + "?" + q)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/a-gzip")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        if e.code == 404 and "no sales" in text.lower():
            return {"d": 0, "r": 0, "u": 0}
        if e.code == 404:
            return None
        if e.code in (401, 403):
            raise Fehler("Apple lehnt den Schlüssel ab (%s). Rolle „Verkauf und Berichte“ und Issuer-ID prüfen." % e.code)
        raise Fehler("Apple antwortet mit Fehler %s: %s" % (e.code, text[:300]))
    except urllib.error.URLError as e:
        raise Fehler("Keine Verbindung zu Apple: %s" % e.reason)
    try:
        raw = gzip.decompress(raw)
    except OSError:
        pass
    out = {"d": 0, "r": 0, "u": 0, "c": {}}
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8", "replace")), delimiter="\t"):
        t = (row.get("Product Type Identifier") or "").strip()
        t = t[1:] if t.startswith("F") else t
        try:
            n = int(float(row.get("Units") or 0))
        except ValueError:
            continue
        if t[:1] == "1":
            out["d"] += n
            cc = (row.get("Country Code") or "").strip().upper()[:2]
            if cc:
                out["c"][cc] = out["c"].get(cc, 0) + n
        elif t[:1] == "3":
            out["r"] += n
        elif t[:1] == "7":
            out["u"] += n
    if not out["c"]:
        del out["c"]
    return out


def _asc_env():
    return all(os.environ.get(k) for k in ASC_ENV)


def apple_tage(bekannt, issuer, key_id, vendor, key_pem, tage=35):
    """Holt fehlende Tage (und die letzten 3 Tage neu). Gibt {Datum: Werte} zurück."""
    token = _asc_token(issuer, key_id, key_pem)
    heute = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=8)).date()  # Apple rechnet in Pacific Time
    neu = {}
    for k in range(1, tage + 1):
        d = (heute - dt.timedelta(days=k)).isoformat()
        if d in bekannt and k > 3:
            continue
        v = _asc_tag(token, vendor, d)
        if v is not None:
            neu[d] = v
    return neu


def zusammenfuehren(path, tage=45):
    """Schreibt die AdMob-Werte in data.json (Kosten bleiben). Gibt zurück, ob sich Tageswerte geändert haben."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    before = json.dumps([data.get("days"), data.get("apps")], sort_keys=True)
    jetzt = dt.datetime.now().astimezone().replace(microsecond=0).isoformat()
    if _env():
        try:
            r = abrufen(tage)
            days = dict(data.get("days") or {})
            days.update(r["days"])
            data["days"] = dict(sorted(days.items()))
            data["sync"] = {"at": jetzt, "through": r["through"]}
        except Fehler as e:
            print("::warning::AdMob-Abgleich fehlgeschlagen: %s" % e)
    if _asc_env():
        try:
            apps = dict(data.get("apps") or {})
            apps.update(apple_tage(apps, os.environ["ASC_ISSUER_ID"], os.environ["ASC_KEY_ID"],
                                   os.environ["ASC_VENDOR"], os.environ["ASC_PRIVATE_KEY"]))
            data["apps"] = dict(sorted(apps.items()))
            data["asc"] = {"at": jetzt, "through": max(apps) if apps else ""}
        except Fehler as e:
            print("::warning::Apple-Abgleich fehlgeschlagen: %s" % e)
    data["v"] = 1
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
    return json.dumps([data.get("days"), data.get("apps")], sort_keys=True) != before


def apple_einrichten(p8, issuer, vendor):
    p8 = os.path.expanduser(p8)
    if not os.path.exists(p8):
        raise Fehler("Datei nicht gefunden: %s" % p8)
    key_pem = open(p8).read()
    if "PRIVATE KEY" not in key_pem:
        raise Fehler("Das ist keine .p8-Schlüsseldatei von App Store Connect.")
    key_id = os.path.basename(p8).replace("AuthKey_", "").replace(".p8", "")
    gestern = apple_tage({}, issuer, key_id, vendor, key_pem, tage=2)
    print("Apple antwortet: %s" % (", ".join("%s: %d Downloads" % (d, v["d"]) for d, v in sorted(gestern.items())) or "Schlüssel gültig, Bericht für gestern noch nicht da"))
    _write_private(os.path.join(DIR, "apple.json"), {"issuer": issuer, "key_id": key_id, "vendor": vendor, "key": key_pem})
    for name, wert in (("ASC_ISSUER_ID", issuer), ("ASC_KEY_ID", key_id), ("ASC_VENDOR", vendor), ("ASC_PRIVATE_KEY", key_pem)):
        p = subprocess.run(["gh", "secret", "set", name, "-R", REPO], input=wert, text=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if p.returncode:
            raise Fehler("GitHub hat %s nicht gespeichert: %s" % (name, p.stderr.strip()[:300]))
    subprocess.run(["gh", "workflow", "run", "abgleich.yml", "-R", REPO], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("Apple-Schlüssel bei GitHub hinterlegt. Die Downloads erscheinen nach dem nächsten Abgleich.")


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
        elif len(argv) == 5 and argv[1] == "apple":
            apple_einrichten(argv[2], argv[3], argv[4])
        elif len(argv) == 3 and argv[1] == "zusammenfuehren":
            if not _env() and not _asc_env():
                print("::notice::Kein Zugang hinterlegt, Daten bleiben unverändert.")
                return 0
            # Fehler einzelner Quellen werden als Warnung gemeldet; die Seite wird trotzdem veröffentlicht
            changed = zusammenfuehren(argv[2])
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
