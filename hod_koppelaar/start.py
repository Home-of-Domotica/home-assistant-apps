#!/usr/bin/env python3
"""Start de Koppelaar in Home Assistant. Doet wat op Debian install.sh en systemd doen: koppelen, als gewone gebruiker draaien, en opnieuw starten als het programma stopt.

Het programma zelf is hetzelfde als op Debian en werkt zichzelf bij via Monitoring; die nieuwe versie staat in /data en blijft dus staan.
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

import aanmelden
import hod_koppelaar as k

DATA = os.environ.get("KOPPELAAR_DATA", "/data")
OPTIONS, CONFIG = os.path.join(DATA, "options.json"), os.path.join(DATA, "koppelaar.json")
USER = 1870
AGAIN = 5       # s: zo lang wachten voordat het programma opnieuw start
ONCE = ("installatiecode", "koppelcode")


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
    """Een gebruikte code uit het scherm van Home Assistant halen. Lukt dat niet, dan is dat niet erg: used onthoudt hem."""
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        return
    body = json.dumps({"options": {key: v for key, v in options.items() if key not in ONCE}}).encode()
    try:
        urllib.request.urlopen(urllib.request.Request("http://supervisor/addons/self/options", body, {"Authorization": "Bearer " + token, "Content-Type": "application/json"}), timeout=15).close()
    except (OSError, ValueError) as exc:
        print("De gebruikte code staat nog bij Configuratie; die mag je daar weghalen (%s)" % exc)


def link(options):
    """De instellingen uit Home Assistant overnemen, en een nieuwe code één keer gebruiken."""
    old = read(CONFIG)
    new = {"url": str(options.get("adres") or old.get("url") or "").strip().rstrip("/")}
    for key in ("pangolin_id", "pangolin_token"):
        if options.get(key):
            new[key] = str(options[key]).strip()
    install, code = (str(options.get(key) or "").strip() for key in ONCE)
    used = old.get("used")
    if install and k.hashlib.sha256(install.encode()).hexdigest() != used:
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "nieuw.json")
            write(path, dict(new, install=install))
            try:
                aanmelden.main(path, CONFIG, DATA)
            except SystemExit as exc:
                if not old.get("code"):
                    raise
                print("%s\nDe Koppelaar gaat verder met de koppeling die er al was." % exc)
        used = k.hashlib.sha256(install.encode()).hexdigest()
    elif code and k.hashlib.sha256(code.encode()).hexdigest() != used:
        if old.get("code") and old["code"].partition(".")[0] != code.partition(".")[0]:
            aanmelden.set_aside(DATA)
        write(CONFIG, dict(old, code=code))
        used = k.hashlib.sha256(code.encode()).hexdigest()
    now = read(CONFIG)
    if not now.get("code"):
        raise SystemExit("Nog niet gekoppeld. Kies in het beheer van Monitoring, bij Koppelaar, voor Home Assistant en vul de installatiecode hier in bij Configuratie. Start de app daarna.")
    own = {key: v for key, v in now.items() if key not in ("url", "pangolin_id", "pangolin_token", "used")}
    write(CONFIG, dict(own, used=used, **new))
    if install or code:
        forget(options)


def own_files():
    """Alles in /data is van de gewone gebruiker, behalve de instellingen van Home Assistant zelf."""
    os.chmod(DATA, 0o711)
    for folder, folders, files in os.walk(DATA):
        for name in folders + files:
            path = os.path.join(folder, name)
            if path != OPTIONS and not os.path.islink(path):
                os.chown(path, USER, USER)
    os.chown(DATA, USER, USER)


def main():
    link(read(OPTIONS))
    root = os.getuid() == 0
    if root:
        own_files()
    child, ended = None, []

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
        child = subprocess.Popen([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "hod_koppelaar.py"), "run", "--config", CONFIG, "--data", DATA, "--status", os.path.join(DATA, "status.json")], env=env, umask=0o077, **who)
        if ended:  # gestopt terwijl het programma net startte
            child.terminate()
        child.wait()
        if not ended:
            print("NIET GESTART: het programma stopte (%s) en probeert het zo weer" % child.returncode if time.monotonic() - began < 10 else "Het programma stopte (%s) en start zo weer" % child.returncode)
            for _ in range(AGAIN * 10):
                if ended:
                    break
                time.sleep(.1)


if __name__ == "__main__":
    main()
