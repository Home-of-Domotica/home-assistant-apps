#!/usr/bin/env python3
"""Start de Koppelaar in Home Assistant. Doet wat op Debian install.sh en systemd doen: koppelen, als gewone gebruiker draaien, en opnieuw starten als het programma stopt.

Het programma zelf is hetzelfde als op Debian en werkt zichzelf bij via Monitoring; die nieuwe versie staat in /data en blijft dus staan.
"""
import base64
import hashlib
import hmac
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

import aanmelden

DATA = os.environ.get("KOPPELAAR_DATA", "/data")
OPTIONS, CONFIG, KEY = (os.path.join(DATA, n) for n in ("options.json", "koppelaar.json", "sleutel"))
MEMORY = "/dev/shm" if os.path.isdir("/dev/shm") else tempfile.gettempdir()
ADDRESS = "https://monitoring.hod-it.nl"     # voor een code zonder adres erin
PACK = "HOD1."
SECRET = ("pangolin_id", "pangolin_token")
USER = 1870
AGAIN = 5       # s: zo lang wachten voordat het programma opnieuw start
ONCE = "installatiecode"
PORT = 8090      # dashboard in huis, zoals in config.yaml; 0 = uit
SUPERVISOR = "172.30.32.2"  # vast adres van Home Assistant zelf; alleen dat mag het dashboard ophalen


def read(path):
    try:
        with open(path) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def write(path, d):
    with os.fdopen(os.open(path + ".nieuw", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
        json.dump(d, fh, indent=2)
    os.replace(path + ".nieuw", path)


def forget(options):
    """De gebruikte code uit het scherm van Home Assistant halen; het poortnummer blijft staan. Lukt dat niet, dan is dat niet erg: used onthoudt hem."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return
    try:
        urllib.request.urlopen(urllib.request.Request("http://supervisor/addons/self/options", json.dumps({"options": {key: v for key, v in options.items() if key != ONCE}}).encode(), {"Authorization": "Bearer " + token, "Content-Type": "application/json"}), timeout=15).close()
    except (OSError, ValueError) as exc:
        print("De gebruikte code staat nog bij Configuratie; die mag je daar weghalen (%s)" % exc)


def window():
    """Waar Home Assistant het dashboard komt halen: zijn eigen adres in het netwerk van de apps en de poort die hij koos. None = er is geen webinterface."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    for left in (2, 1, 0) if token else ():
        try:
            with urllib.request.urlopen(urllib.request.Request("http://supervisor/addons/self/info", headers={"Authorization": "Bearer " + token}), timeout=15) as r:
                d = json.loads(r.read().decode())["data"]
            return {"host": str(d["ip_address"]), "port": int(d["ingress_port"]), "from": SUPERVISOR} if d.get("ingress") and d.get("ingress_port") else None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if not left:
                print("De webinterface is er nu niet: Home Assistant gaf de gegevens niet (%s). Meten gaat gewoon door." % exc)
            else:
                time.sleep(3)
    return None


def _stream(key, salt, n):
    out = b""
    while len(out) < n:
        out += hmac.new(key, salt + (len(out) // 32).to_bytes(4, "big"), "sha256").digest()
    return out[:n]


def seal(key, data):
    """Onleesbaar maken, met een controle dat er niets aan veranderd is. Alleen de standaardbibliotheek; Monitoring doet hetzelfde (ems/installeren.py)."""
    salt = os.urandom(16)
    body = salt + bytes(x ^ y for x, y in zip(data, _stream(key, salt, len(data))))
    return base64.urlsafe_b64encode(body + hmac.new(key, b"heel" + body, "sha256").digest()[:16]).decode().rstrip("=")


def unseal(key, text):
    """-> wat erin zat, of None als de sleutel niet past of er iets veranderd is."""
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError:
        return None
    body, mark = raw[:-16], raw[-16:]
    if len(body) < 16 or not hmac.compare_digest(mark, hmac.new(key, b"heel" + body, "sha256").digest()[:16]):
        return None
    return bytes(x ^ y for x, y in zip(body[16:], _stream(key, body[:16], len(body) - 16)))


def unpack(code):
    """De installatiecode van Monitoring: adres, eenmalige code en de toegang door Pangolin in één stuk. -> {"url", "install", ...}

    De sleutel hiervan is niet geheim, dit programma is openbaar. De code is daarom zelf wat je geheim houdt: hij gaat naar één klant en verdwijnt na gebruik uit het scherm."""
    if not code.startswith(PACK):
        return {"url": ADDRESS, "install": code}
    d = unseal(hashlib.sha256(PACK.encode()).digest(), code[len(PACK):])
    if d is None:
        raise SystemExit("NIET GELUKT: de installatiecode is niet compleet. Kopieer hem opnieuw uit Monitoring.")
    return json.loads(d.decode())


def own_key():
    """De sleutel van deze Home Assistant. Hij gaat niet mee in een back-up, zie backup_exclude in config.yaml."""
    try:
        with open(KEY, "rb") as fh:
            key = fh.read()
        if len(key) == 32:
            return key
    except OSError:
        pass
    key = os.urandom(32)
    with os.fdopen(os.open(KEY, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as fh:
        fh.write(key)
    return key


def load():
    """De bewaarde koppeling, met de toegang door Pangolin weer leesbaar."""
    d = read(CONFIG)
    closed = d.pop("pangolin", None)
    if closed:
        open_ = unseal(own_key(), closed)
        if open_ is None:
            d["lost"] = True        # een teruggezette back-up: de sleutel zat er niet bij
        else:
            d.update(json.loads(open_.decode()))
    return d


def store(d):
    secret = {key: d[key] for key in SECRET if d.get(key)}
    keep = {key: v for key, v in d.items() if key not in SECRET + ("lost",)}
    write(CONFIG, dict(keep, pangolin=seal(own_key(), json.dumps(secret).encode())) if secret else keep)


def link(options):
    """Een nieuwe installatiecode één keer gebruiken. -> de koppeling"""
    now = load()
    install = "".join(str(options.get(ONCE) or "").split())
    mark = hashlib.sha256(install.encode()).hexdigest()
    if install and mark != now.get("used"):
        new = unpack(install)
        with tempfile.TemporaryDirectory(dir=MEMORY) as folder:
            path, config = os.path.join(folder, "nieuw.json"), os.path.join(folder, "koppelaar.json")
            write(path, new)
            write(config, now)
            try:
                aanmelden.main(path, config, DATA)
                now = read(config)
                now.pop("lost", None)
            except SystemExit as exc:
                if not now.get("code") or now.get("lost"):
                    raise
                print("%s\nDe Koppelaar gaat verder met de koppeling die er al was." % exc)
        now["used"] = mark
    if not now.get("code"):
        raise SystemExit("Nog niet gekoppeld. Kies in het beheer van Monitoring, bij Koppelaar, voor Home Assistant en vul de installatiecode hier in bij Configuratie. Start de app daarna.")
    if now.get("lost"):
        raise SystemExit("Deze app is teruggezet uit een back-up, en daar zit de toegang tot Monitoring om veiligheidsredenen niet in. Maak in het beheer van Monitoring een nieuwe installatiecode en vul die hier in bij Configuratie.")
    tidy = install or not now.get("clean")          # clean: tot 1.0.0 stonden de gegevens van Pangolin bij Configuratie
    now["clean"] = True
    store(now)
    if tidy:
        forget(dict({"poort": PORT}, **options))
    return now


def for_program(now, screen=None, port=0):
    """Het programma leest zijn instellingen uit een bestand. Dat staat in het geheugen, zodat de toegang nergens leesbaar op de schijf komt."""
    path = os.path.join(MEMORY, "hod-koppelaar-%d.json" % os.getpid())
    write(path, dict({key: v for key, v in now.items() if key not in ("used", "clean")}, **dict({"scherm": screen} if screen else {}, **({"poort": port} if port else {}))))
    if os.getuid() == 0:
        os.chown(path, USER, USER)
    return path


def own_files():
    """Alles in /data is van de gewone gebruiker, behalve de instellingen van Home Assistant zelf en de sleutel."""
    os.chmod(DATA, 0o711)
    for folder, folders, files in os.walk(DATA):
        for name in folders + files:
            path = os.path.join(folder, name)
            if path not in (OPTIONS, KEY) and not os.path.islink(path):
                os.chown(path, USER, USER)
    os.chown(DATA, USER, USER)


def main():
    options = read(OPTIONS)
    now = link(options)
    port = options.get("poort", PORT)
    port = port if isinstance(port, int) and 0 <= port < 65536 else 0
    root = os.getuid() == 0
    if root:
        own_files()
    child, config, ended, screen = None, "", [], window()

    def end(*_):
        ended.append(1)
        if child and child.poll() is None:
            child.terminate()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, end)
    env = {key: v for key, v in os.environ.items() if not key.startswith(("SUPERVISOR", "HASSIO"))}     # het programma heeft niets te zoeken in Home Assistant
    who = {"user": USER, "group": USER, "extra_groups": []} if root else {}
    while not ended:
        began = time.monotonic()
        config = for_program(now, screen, port)
        child = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "hod_koppelaar.py"), "run", "--config", config, "--data", DATA, "--status", os.path.join(DATA, "status.json")], env=env, umask=0o077, **who)
        if ended:  # gestopt terwijl het programma net startte
            child.terminate()
        child.wait()
        if not ended:
            print("NIET GESTART: het programma stopte (%s) en probeert het zo weer" % child.returncode if time.monotonic() - began < 10 else "Het programma stopte (%s) en start zo weer" % child.returncode)
            for _ in range(AGAIN * 10):
                if ended:
                    break
                time.sleep(.1)
    if config:
        os.unlink(config)


if __name__ == "__main__":
    main()
