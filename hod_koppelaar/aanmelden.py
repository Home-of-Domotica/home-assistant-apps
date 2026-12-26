#!/usr/bin/env python3
"""Hoort bij installeren.sh: wisselt de eenmalige installatiecode bij Monitoring in voor de koppelcode en bewaart de instellingen.

Net als het programma zelf: alleen de standaardbibliotheek, vanaf Python 3.4.
"""
import http.client
import json
import os
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

import hod_koppelaar as k


def ask(new):
    u = urlsplit(new["url"])
    tls = u.scheme == "https"
    port = u.port or (443 if tls else 80)
    headers = {"X-Installatiecode": new["install"], "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "hod-koppelaar/" + k.VERSION}
    if new.get("pangolin_token"):
        headers.update({"P-Access-Token-Id": new["pangolin_id"], "P-Access-Token": new["pangolin_token"]})
    if tls:
        conn = http.client.HTTPSConnection(u.hostname, port, timeout=60, context=k.trusted())
    else:  # onversleuteld alleen binnen het eigen netwerk of een VPN, net als bij het versturen
        k.private_address(u.hostname, port)
        conn = http.client.HTTPConnection(u.hostname, port, timeout=60)
    try:
        conn.request("POST", u.path.rstrip("/") + "/koppel/aanmelden", json.dumps({"host": socket.gethostname()}).encode("utf-8"), headers)
        r = conn.getresponse()
        raw = r.read(65536)
    finally:
        conn.close()
    try:
        answer = k.loads(raw)
    except ValueError:
        answer = None
    if r.status == 200 and isinstance(answer, dict) and answer.get("code"):
        return answer
    if isinstance(answer, dict) and answer.get("error"):
        raise k.Failed(answer["error"])
    raise k.Failed("Monitoring gaf geen bruikbaar antwoord (HTTP %d). Houdt Pangolin deze computer tegen?" % r.status)


def set_aside(data):
    """Metingen en apparaten van een vorige klant mogen niet bij de nieuwe terechtkomen."""
    try:
        subprocess.call(["systemctl", "stop", "hod-koppelaar"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:  # geen systemd: in Home Assistant draait het programma op dit moment niet (homeassistant/start.py)
        pass
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for end in ("", "-wal", "-shm"):
        path = os.path.join(data, "cache.sqlite" + end)
        if os.path.exists(path):
            os.rename(path, os.path.join(data, "vorige-klant-%s.sqlite%s" % (stamp, end)))


def main(settings, config=k.CONFIG, data=k.DATA):
    with open(settings) as fh:
        new = json.load(fh)
    old = {}
    if os.path.exists(config):
        try:
            with open(config) as fh:
                old = json.load(fh)
        except ValueError:
            pass
    try:
        answer = ask(new)
    except Exception as exc:
        raise SystemExit("\nNIET GELUKT: %s" % k.explain(exc))
    if old.get("code") and old["code"].partition(".")[0] != answer["code"].partition(".")[0]:
        set_aside(data)
    keep = dict((key, v) for key, v in old.items() if key not in ("url", "code", "pangolin_id", "pangolin_token"))
    keep.update(url=new["url"], code=answer["code"])
    if new.get("pangolin_token"):
        keep.update(pangolin_id=new["pangolin_id"], pangolin_token=new["pangolin_token"])
    with os.fdopen(os.open(config + ".nieuw", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
        json.dump(keep, fh, indent=2)
    os.replace(config + ".nieuw", config)  # install.sh zet de rechten goed
    print("Gekoppeld aan %s" % answer.get("name", "Monitoring"))


if __name__ == "__main__":
    main(*sys.argv[1:])
