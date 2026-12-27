#!/usr/bin/env python3
"""Koppelaar: leest bij de klant de energiemeters uit en stuurt de metingen naar Monitoring.

Werkt zonder extra pakketten vanaf Python 3.4 (Debian 8). Gebruik dus geen f-strings, async of nieuwere functies.

  hod_koppelaar.py instellen   adres van Monitoring, koppelcode en eventueel de Pangolin-sleutel opgeven
  hod_koppelaar.py run         uitlezen en versturen (zo start de service)
  hod_koppelaar.py status      verbinding en opslag bekijken

Welke apparaten uitgelezen worden bepaalt Monitoring. De Koppelaar bewaart die lijst, zodat hij na een stroomstoring ook zonder
internet meteen weer meet.

Opslag bij een storing: met verbinding gaat elke 2 s een pakketje rechtstreeks naar Monitoring. Lukt dat niet, dan gaat het naar
een database op schijf, en daarna elke 30 s een nieuw pakketje. Een pakketje verdwijnt pas als Monitoring heeft bevestigd dat
het verwerkt is. Is de verbinding terug, dan gaat eerst het oudste weg, dus altijd op volgorde. Is de opslag vol, dan
vervallen de oudste metingen.

Bijwerken op afstand: Monitoring stuurt een nieuwe versie mee, die in <data>/programma/ komt. Dit geïnstalleerde bestand blijft
staan en start de nieuwste versie (zie Programs). Een versie die drie keer niet start of geen contact krijgt met Monitoring
valt terug op de vorige. Elke versie moet daarom "versie", "run --direct" en Programs.confirm blijven kennen.
"""
from __future__ import print_function

import argparse
import base64
import binascii
import collections
import concurrent.futures
import getpass
import hashlib
import html
import http.client
import http.server
import ipaddress
import json
import logging
import os
import re
import select
import shutil
import signal
import socket
import socketserver
import sqlite3
import ssl
import struct
import subprocess
import sys
import threading
import time
import zlib
from urllib.parse import urlsplit

VERSION = "2.7.0"
NEEDS_EMS = "6.5.0"  # oudste Monitoring waar deze versie bij hoort; een oudere biedt hem niet aan (leest ems/koppelaar.py)
CONFIG = "/etc/hod-koppelaar.json"
DATA = "/var/lib/hod-koppelaar"
STATUS = "/run/hod-koppelaar/status.json"

SEND_EVERY = 2          # s tussen twee pakketjes met verbinding
FAST_EVERY = 0.5        # s, als er in Monitoring iemand meekijkt met de KNX-bus en er telegrammen zijn
HEARTBEAT = 5           # s: zo vaak in elk geval een bericht, ook zonder metingen; zo komen nieuwe apparaten door
STORE_EVERY = 30        # s tussen twee pakketjes naar schijf zonder verbinding; bij stroomuitval raakt hooguit dit kwijt
OFFLINE_EVERY = 10      # s tussen twee metingen zonder verbinding (Monitoring kan een andere waarde opgeven)
RETRY = (2, 5, 10, 20, 30)  # s wachten na een mislukte poging
DEVICE_TIMEOUT = 4      # s
SERVER_TIMEOUT = 30     # s: Monitoring verwerkt oude metingen voordat het antwoordt
MAX_CHUNK = 2000        # metingen per pakketje
MAX_SEND = 300 * 1024   # bytes per keer nasturen
MAX_SEND_CHUNKS = 40
MAX_ANSWER = 256 * 1024
KEEP_FREE = 200 * 1024 ** 2  # zoveel schijfruimte blijft vrij
MOVE_BACK = 900         # s: zo lang geen contact op een nieuw adres, dan het adres uit de instellingen weer proberen
CLOCK_STEP = 2          # s: kleinere verschillen met de klok van Monitoring negeren
CLOUD = ("monitoringapi.solaredge.com",)  # de enige adressen buiten het eigen netwerk die uitgelezen mogen worden

SCAN_ADDRESSES = 1024   # zoveel adressen per netwerk zoekt hij hooguit af (een /22)
SCAN_SOCKETS = 128      # verbindingen tegelijk; rustig genoeg voor een router of wifi-punt
SCAN_WAIT = 2.0         # s: een slapend wifi-apparaat antwoordt soms pas op de tweede poging, na een seconde
SCAN_BODY = 16 * 1024
SCAN_TOTAL = 500 * 1024

STATS_EVERY = 10        # s tussen twee metingen van dit apparaat zelf (processor, geheugen, schijf, netwerk)
STATS_OFFLINE = 60      # s: idem zonder verbinding met Monitoring, om de opslag te sparen
TOP_EVERY = 30          # s tussen twee keer kijken welke programma's het druk hebben
TOP_COUNT = 8           # zoveel programma's gaan mee
CHECK_EVERY = 30        # s tussen twee keer nakijken of de router en het internet antwoorden; als er iets weg is CHECK_AGAIN
CHECK_AGAIN = 10
INTERNET = (("1.1.1.1", 443), ("9.9.9.9", 443), ("8.8.8.8", 443))  # Cloudflare, Quad9 en Google: antwoordt er een, dan is er internet. Er wordt alleen verbonden, niets verstuurd
MACHINE_EVERY = 86400   # s tussen twee keer kijken naar updates van Linux en de toestand van de machine
SCRIPTS = re.compile(r"(python|node|java|perl|ruby|php|bash|sh|dash)[\d.]*$")  # van deze programma's zegt de naam van het script meer
KNX_EVERY = 2           # s tussen twee metingen met KNX-waarden; van elk groepsadres gaat de laatste waarde mee
KNX_QUIET = 10          # s: zo vaak in elk geval, ook als er op de bus niets verandert
KNX_PAUSE = 0.1         # s tussen twee leesverzoeken: de bus niet overspoelen
KNX_RETRY = 5           # s: opnieuw verbinden, bij herhaling steeds later (tot een minuut)
KNX_CONFIRM = 3         # s: zo lang mag de bevestiging van een verstuurd bericht duren
KNX_PING = 4            # s: zo lang mag een apparaat op de bus over zijn antwoord doen
KNX_ROWS = 500          # telegrammen per meting voor het KNX-logboek
WEB_PORTS = (80, 443)   # een webpagina of bestand van een apparaat doorgeven: alleen hier, en nooit van de Koppelaar zelf
WEB_LOCAL = False
WEB_PART = 1000 * 1000  # bytes per stuk, onverpakt (Monitoring neemt hooguit 1 MiB); elk stuk wacht tot Monitoring het vorige heeft
WEB_PACKED = 400 * 1024 # ingepakt groter dan dit: in tweeën, want ook een heel bericht mag hooguit 1 MiB zijn
WEB_TOTAL = 512 * 1024 ** 2
WEB_AHEAD = 32 * 1024 ** 2  # bytes die klaar mogen staan voor Monitoring: het apparaat hoeft dan niet te wachten, want een Gira S1 breekt het dan af
WEB_CALM = 5            # s: zo lang hooguit wachten als de KNX-interface niet antwoordt
WEB_TIMEOUT = 20        # s zonder antwoord van het apparaat
WEB_IDLE = 120          # s zonder dat Monitoring een stuk ophaalt: stoppen
CALL_WORKERS = 4        # verzoeken aan apparaten tegelijk, op de lijn met Monitoring
CALL_TIMEOUT = 30       # s: langer mag geen enkel verzoek duren
CALL_TOTAL = 24 * 1024 ** 2  # bytes die een apparaat mag antwoorden
CALL_PACKED = 700 * 1024     # en ingepakt: een heel bericht aan Monitoring mag hooguit 1 MiB zijn
REMOTE_PORTS = (80, 81, 443, 1880, 3000, 5000, 5001, 7443, 9000, 9090, 9443, 10443)  # webpagina's van apparaten op afstand: deze poorten, en 8000 tot en met 8999
PAGE_TLS = (443, 5001, 7443, 8443, 9443, 10443)  # poorten waar een webpagina meestal versleuteld is
PAGE_PORTS = PAGE_TLS + (80, 81, 1880, 3000, 5000, 8000, 8008, 8080, 8081, 8088, 8123, 8888, 9000, 9090)  # hier zoekt hij naar webpagina's; allemaal ook op afstand te openen
PAGE_BODY = 64 * 1024
REMOTE_LONGEST = 3900   # s: langer blijft zo'n verbinding nooit open, wat Monitoring ook vraagt
REMOTE_IDLE = 960       # s zonder dat er iets gevraagd wordt
REMOTE_COUNT = 3        # zoveel tegelijk
REMOTE_STREAMS = 24     # verzoeken tegelijk per verbinding
REMOTE_BODY = 32 * 1024 ** 2  # bytes die iemand naar het apparaat mag sturen, bijvoorbeeld een bestand
REMOTE_PART = 32 * 1024
LINE_TIMEOUT = 40       # s: zo lang houdt Monitoring de lijn hooguit open (25 s), met wat speling
KNX_WATCH = 2           # s: hetzelfde, terwijl er een bestand wordt opgehaald; de KNX-interface is vaak datzelfde apparaat
KNX_LAG = 2             # s: duurt een antwoord langer, dan heeft de interface het te druk
KNX_ALIVE = 60          # s: zo vaak vragen of de interface er nog is

COPY_FILE = re.compile(r"(ems-backup-\d{8}-\d{6}-(?:dagelijks|handmatig)\.zip)\.[0-9a-f]{8}\.kopie$")  # versleutelde back-up van Monitoring
COPY_FREE = 500 * 1024 ** 2  # zoveel schijfruimte blijft vrij naast de kopieën
COPY_PART = 512 * 1024  # bytes per stuk
COPY_PAUSE = 0.02       # s tussen twee stukken
COPY_EVERY = 60         # s: zo vaak kijken of er iets te doen is, en zo lang wachten na een fout

PROGRAM = "hod_koppelaar.py"
SIGNED, SIGNATURE = (PROGRAM, "ca.pem"), "handtekening"
FILES = SIGNED + (SIGNATURE,)
SIGNERS = (0xe9c5b0fc5ef6f52772597c44a65c23e24005948a7cd83815daa11d3b72ca25f203a54e26f3d5d76de58d56fee86031eaeb28b784637ac031390a160a520f0ac1f57a2ed2edc5b9e2ee2a7d0fa7077937c9e0bb4e47b1c541f76d8aeec7ab6ec47f17709f0c3cd542c5bd4d2bc2efc94527ab4fa172ef6b8c462a32c89ee1b33b8055ce0ea3220c8a96f30eb190304b1db5177f1e98a6ccb60c261f55acce1da6067056f80b275fc3b4613c425129108da7a630dd3b063404bdc564cc6b2c3b2e6eb0a2e1878f3d1e226ed4ce4df7c75872e4672cc305e53fcfb6613b56edde474aac4e97253a8862e43f91999f00c9784e7eb3828d350385fbe47cdf2494548f5b1fac5f6eceb9e5782bd780c784b1eccfbbc4319832b2ba7f742637d2fef865c6971650e4c77f84bf9f1550ae4f1258f77fba15ad5cc6dcf7229e46ac7397f5a142d32ffb66cb86fab1ae3725ab35bb1d274a8679c93ccf1869a22e749202268db1ef336694daa3bbcc8a8aa8df43bee21b7723ae8aa3b8771c703698e7a4f9,)  # openbare sleutels (RSA, e = 65537) waarmee een versie op afstand ondertekend moet zijn, zie ondertekenen.py
START_TRIES = 3         # zo vaak mag een nieuwe versie starten zonder dat hij contact krijgt
PROBATION = 600         # s: heeft een nieuwe versie dan nog geen contact gehad, dan terug naar de vorige
REBOOT_UNIT = "/etc/systemd/system/hod-koppelaar-herstart.path"  # laat systemd de Koppelaar herstarten; dit programma is geen root

log = logging.getLogger("koppelaar")


class Failed(Exception):
    """Mislukt met een tekst die voor de gebruiker bedoeld is."""


class Later(Failed):
    """Mislukt, maar later kan het wel lukken: Monitoring herstart bijvoorbeeld."""


def loads(raw):
    return json.loads(raw.decode("utf-8"))


def dumps(obj):
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


def explain(exc):
    if isinstance(exc, Failed):
        return str(exc)
    if isinstance(exc, socket.timeout):
        return "geen antwoord op tijd"
    return "%s: %s" % (type(exc).__name__, exc) if str(exc) else type(exc).__name__


# ---------------------------------------------------------------------- versies
def version_of(text):
    m = re.search(r'^VERSION = "(\d+(?:\.\d+)*)"', text, re.M)
    return tuple(int(x) for x in m.group(1).split(".")) if m else ()


def signed_text(files):
    """Wat er ondertekend wordt: de inhoud van alle bestanden waar iets in uitgevoerd of vertrouwd wordt."""
    return ("hod-koppelaar\n" + "".join("%s %s\n" % (n, hashlib.sha256(files[n]).hexdigest()) for n in SIGNED)).encode("ascii")


def check_signature(files):
    """RSA met SHA-256 (PKCS #1 v1.5). Het hele blok wordt vergeleken en niets ontleed: dan is er ook niets na te maken. Failed als het niet klopt."""
    try:
        raw = base64.b64decode(files[SIGNATURE].strip())
    except (KeyError, ValueError):
        raw = b""
    for n in SIGNERS:
        size = (n.bit_length() + 7) // 8
        value = int.from_bytes(raw, "big")
        if len(raw) == size and value < n:
            tail = binascii.unhexlify("3031300d060960864801650304020105000420") + hashlib.sha256(signed_text(files)).digest()
            if pow(value, 65537, n).to_bytes(size, "big") == b"\x00\x01" + b"\xff" * (size - len(tail) - 3) + b"\x00" + tail:
                return
    raise Failed("is niet ondertekend door Home of Domotica")


class Programs(object):
    """Versies die op afstand zijn binnengekomen, elk in een eigen map met de hash als naam."""

    def __init__(self, data):
        self.folder = os.path.join(data, "programma")
        self.path = os.path.join(self.folder, "stand.json")
        try:
            with open(self.path) as fh:
                self.state = json.load(fh)
        except (IOError, OSError, ValueError):
            self.state = {}

    def save(self, **changes):
        self.state.update(changes)
        if not os.path.isdir(self.folder):
            os.makedirs(self.folder, 0o700)
        with open(self.path + ".nieuw", "w") as fh:
            json.dump(self.state, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(self.path + ".nieuw", self.path)

    def program(self, digest):
        return os.path.join(self.folder, digest, PROGRAM)

    def _usable(self, digest):
        """Onbeschadigd, ondertekend en nieuwer dan het geïnstalleerde bestand."""
        files = {}
        try:
            for name in FILES:
                with open(os.path.join(self.folder, digest, name), "rb") as fh:
                    files[name] = fh.read()
            check_signature(files)
        except (IOError, OSError, Failed) as exc:
            log.error("nieuwe versie niet gebruikt: %s", exc)
            return False
        raw = files[PROGRAM]
        return hashlib.sha256(raw).hexdigest() == digest and version_of(raw.decode("utf-8", "replace")) > version_of('VERSION = "%s"' % VERSION)

    def choose(self):
        """Het programma dat moet draaien, of None voor het geïnstalleerde bestand."""
        s = self.state
        if s.get("current") and not s.get("ok") and s.get("tries", 0) >= START_TRIES:
            self.give_up("startte niet goed")
        if not s.get("current") or not self._usable(s["current"]):
            return None
        if not s.get("ok"):
            self.save(tries=s.get("tries", 0) + 1)
        return self.program(s["current"])

    def give_up(self, reason):
        log.error("nieuwe versie %s, terug naar de vorige", reason)
        self.save(current=self.state.get("previous"), previous=None, ok=True, tries=0, error=reason)

    def on_trial(self):
        return bool(self.state.get("current")) and not self.state.get("ok")

    def confirm(self):
        """Contact met Monitoring: deze versie is goed. Alleen de vorige blijft bewaard."""
        self.save(ok=True, tries=0, error=None)
        for name in os.listdir(self.folder):
            if name not in (self.state["current"], self.state.get("previous")) and os.path.isdir(os.path.join(self.folder, name)):
                shutil.rmtree(os.path.join(self.folder, name), ignore_errors=True)

    def install(self, files):
        """Nieuwe versie klaarzetten voor de volgende start, na een proef of hij hier wel start."""
        raw = {name: base64.b64decode(files[name].encode("ascii")) for name in FILES if name in files}
        check_signature(raw)  # vóór er iets van op schijf komt of uitgevoerd wordt
        digest = hashlib.sha256(raw[PROGRAM]).hexdigest()
        if version_of(raw[PROGRAM].decode("utf-8")) <= version_of('VERSION = "%s"' % VERSION):
            raise Failed("is niet nieuwer dan %s" % VERSION)
        target = os.path.join(self.folder, digest)
        shutil.rmtree(target, ignore_errors=True)
        os.makedirs(target, 0o700)
        for name in FILES:
            with open(os.path.join(target, name), "wb") as fh:
                fh.write(raw[name])
                fh.flush()
                os.fsync(fh.fileno())
        try:
            out = subprocess.check_output([sys.executable, self.program(digest), "versie"], stderr=subprocess.STDOUT, timeout=60)
        except subprocess.CalledProcessError as exc:
            raise Failed("werkt niet op deze Koppelaar: %s" % exc.output.decode("utf-8", "replace").strip()[-150:])
        except subprocess.TimeoutExpired:
            raise Failed("werkt niet op deze Koppelaar: geen antwoord")
        good = self.state.get("current") if self.state.get("ok") else self.state.get("previous")
        self.save(current=digest, previous=good if good != digest else None, ok=False, tries=0, error=None)
        return out.decode("utf-8", "replace").strip()


# ---------------------------------------------------------------------- opslag
class Cache(object):
    """Pakketjes die nog weg moeten, in SQLite. Overleeft een herstart en stroomuitval."""

    def __init__(self, folder, max_bytes):
        self.folder, self.max_bytes = folder, max_bytes
        self.path = os.path.join(folder, "cache.sqlite")
        self.lock = threading.RLock()
        try:
            self._open()
        except sqlite3.OperationalError:  # in gebruik of niet te openen: niet hetzelfde als kapot
            raise
        except sqlite3.DatabaseError as exc:  # beschadigd: bewaren voor onderzoek en opnieuw beginnen, meten gaat voor
            broken = "%s.kapot-%d" % (self.path, time.time())
            log.error("opslag is beschadigd (%s); verder met een lege opslag, de oude staat in %s", exc, broken)
            self.db.close()
            for end in ("", "-wal", "-shm"):
                if os.path.exists(self.path + end):
                    os.rename(self.path + end, broken + end)
            self._open()

    def _open(self):
        os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))  # er staan ook tokens in
        self.db = db = sqlite3.connect(self.path, check_same_thread=False, timeout=30)
        db.execute("PRAGMA auto_vacuum=INCREMENTAL")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")  # pas verder als het echt op schijf staat
        if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("quick_check")
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            # run = hoeveelste start van dit programma; shift = verschil met de klok van Monitoring in die run
            db.execute("CREATE TABLE IF NOT EXISTS runs (run INTEGER PRIMARY KEY, shift REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS chunks (run INTEGER NOT NULL, n INTEGER NOT NULL, first REAL NOT NULL, "
                       "last REAL NOT NULL, records INTEGER NOT NULL, data BLOB NOT NULL, PRIMARY KEY (run, n))")
        self.id = self.get("id")
        if not self.id:
            self.id = binascii.hexlify(os.urandom(8)).decode("ascii")
            self.set("id", self.id)
        self.count, self.bytes = db.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(data)), 0) FROM chunks").fetchone()
        self.lost = self.get("lost", 0)

    def close(self):
        with self.lock:
            self.db.close()

    def get(self, key, default=None):
        with self.lock:
            row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key, value):
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(value)))

    def new_run(self):
        with self.lock, self.db:
            run = max(self.db.execute("SELECT COALESCE(MAX(run), 0) FROM runs").fetchone()[0],
                      self.db.execute("SELECT COALESCE(MAX(run), 0) FROM chunks").fetchone()[0]) + 1
            self.db.execute("DELETE FROM runs WHERE run NOT IN (SELECT run FROM chunks)")
            self.db.execute("INSERT INTO runs VALUES (?,0)", (run,))
        return run

    def set_shift(self, run, shift):
        with self.lock, self.db:
            self.db.execute("UPDATE runs SET shift=? WHERE run=?", (shift, run))

    def shift(self, run):
        with self.lock:
            row = self.db.execute("SELECT shift FROM runs WHERE run=?", (run,)).fetchone()
        return row[0] if row else 0.0

    def newest(self):
        """Tijd van de laatste bewaarde meting, volgens de klok van Monitoring."""
        with self.lock:
            return self.db.execute("SELECT MAX(c.last + COALESCE(r.shift, 0)) FROM chunks c LEFT JOIN runs r ON r.run=c.run").fetchone()[0]

    def oldest(self):
        with self.lock:
            return self.db.execute("SELECT MIN(c.first + COALESCE(r.shift, 0)) FROM chunks c LEFT JOIN runs r ON r.run=c.run").fetchone()[0]

    def put(self, chunk):
        with self.lock:
            size = len(chunk["data"])
            while self.count and self.bytes + size > self.max_bytes:
                self._drop_oldest()
            if self.count and shutil.disk_usage(self.folder).free < KEEP_FREE + size and self._spare() < 2 * size + 65536:
                self._drop_oldest()  # het bestand groeit dan niet: de vrijgekomen ruimte wordt eerst opgemaakt
            for attempt in (1, 2):
                try:
                    with self.db:
                        self.db.execute("INSERT OR REPLACE INTO chunks VALUES (?,?,?,?,?,?)", (
                            chunk["run"], chunk["n"], chunk["first"], chunk["last"], chunk["records"], sqlite3.Binary(chunk["data"])))
                    break
                except sqlite3.OperationalError as exc:  # schijf toch vol
                    if attempt == 2 or not self.count:
                        raise
                    log.error("opslaan mislukt (%s); de oudste metingen vervallen", exc)
                    self._drop_oldest()
            self.count += 1
            self.bytes += size

    def _spare(self):
        """Vrije ruimte binnen het bestand."""
        return self.db.execute("PRAGMA freelist_count").fetchone()[0] * self.db.execute("PRAGMA page_size").fetchone()[0]

    def _drop_oldest(self):
        """Het oudste procent wissen, zodat dit niet bij elk pakketje nodig is."""
        rows = self.db.execute("SELECT run, n, records, LENGTH(data) FROM chunks ORDER BY run, n LIMIT ?", (self.count // 100 + 1,)).fetchall()
        if not rows:
            return
        with self.db:
            self.db.executemany("DELETE FROM chunks WHERE run=? AND n=?", [r[:2] for r in rows])
            self.lost += sum(r[2] for r in rows)
            self.db.execute("INSERT OR REPLACE INTO meta VALUES ('lost',?)", (json.dumps(self.lost),))
        self.count -= len(rows)
        self.bytes -= sum(r[3] for r in rows)
        log.warning("opslag vol: %d oude metingen vervallen (in totaal %d)", sum(r[2] for r in rows), self.lost)

    def batch(self):
        """De oudste pakketjes, zoveel als er in één keer weg mogen."""
        out, size = [], 0
        with self.lock:
            for run, n, first, last, records, data in self.db.execute(
                    "SELECT run, n, first, last, records, data FROM chunks ORDER BY run, n LIMIT ?", (MAX_SEND_CHUNKS,)):
                if out and size + len(data) > MAX_SEND:
                    break
                out.append({"run": run, "n": n, "first": first, "last": last, "records": records, "data": bytes(data)})
                size += len(data)
        return out

    def done(self, run, n):
        """Alles tot en met dit pakketje is door Monitoring verwerkt."""
        with self.lock:
            with self.db:
                self.db.execute("DELETE FROM chunks WHERE run<? OR (run=? AND n<=?)", (run, run, n))
            self.count, self.bytes = self.db.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(data)), 0) FROM chunks").fetchone()
            if not self.count:
                self.db.execute("PRAGMA incremental_vacuum").fetchall()
                self.db.commit()


# ---------------------------------------------------------------------- klok
class Clock(object):
    """Tijd die niet verspringt als de systeemklok wordt gelijkgezet. Het verschil met Monitoring (shift) gaat apart mee, zodat ook
    metingen van vóór het eerste contact op de goede tijd komen: een Raspberry Pi heeft na stroomuitval een verkeerde klok."""

    def __init__(self, cache):
        self.cache, self.run = cache, cache.new_run()
        start, newest = time.time(), cache.newest()
        self.guessed = bool(newest) and start < newest
        if self.guessed:  # klok loopt achter: in elk geval na wat er al ligt
            log.warning("de klok van deze Koppelaar loopt achter; de juiste tijd volgt zodra er verbinding is")
            start = newest + 60
        self.zero = start - time.monotonic()
        self.shift, self.synced = 0.0, False

    def now(self):
        return self.zero + time.monotonic()

    def _set(self, shift):
        if abs(shift - self.shift) > CLOCK_STEP:
            self.shift = shift
            self.cache.set_shift(self.run, shift)

    def server_time(self, ts, sent, received):
        self.synced = True
        self._set(ts - (sent + received) / 2)

    def check(self):
        """Nog geen contact gehad: volgen als het systeem zijn klok gelijkzet (NTP)."""
        if not self.synced and not (self.guessed and time.time() < self.now()):
            self._set(time.time() - self.now())


# ---------------------------------------------------------------------- apparaten uitlezen
def private_address(host, port):
    """IP-adres van een apparaat. Alleen het eigen netwerk: de Koppelaar is geen doorgeefluik naar elders."""
    addresses = [a[4][0] for a in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)]
    for a in addresses:
        ip = ipaddress.ip_address(a.split("%")[0])
        if ip.is_private or ip.is_link_local or ip.is_loopback:
            return a
    raise Failed("%s ligt niet in het eigen netwerk" % host)


def trusted(extra=None):
    """Controleert certificaten. Zelf opgeven: vóór Python 3.4.3 (Debian 8) doet http.client dat niet uit zichzelf."""
    context = ssl.create_default_context()
    extra = extra or os.path.join(os.path.dirname(os.path.abspath(__file__)), "ca.pem")
    if os.path.exists(extra):  # Debian 8 kent de nieuwere uitgevers van certificaten niet
        context.load_verify_locations(extra)
    return context


def device_tls():
    """Voor apparaten in huis: de nieuwste TLS die beide kennen, zonder controle, want ze hebben een zelfondertekend certificaat."""
    if hasattr(ssl, "PROTOCOL_TLS_CLIENT"):  # Python 3.6 en nieuwer; SSL 2 en 3 staan daar al uit
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
    else:                                    # een oude computer, zoals een Cloud Key: die kent alleen deze schrijfwijze, en een nieuwe Python schrapt hem ooit
        context = ssl.SSLContext(ssl.PROTOCOL_SSLv23)
        context.options |= ssl.OP_NO_SSLv2 | ssl.OP_NO_SSLv3
    context.verify_mode = ssl.CERT_NONE
    return context


def authorization(challenge, password, path, count, method="GET"):
    """Antwoord op een 401 van een Shelly: Basic bij de eerste generatie, Digest daarna. De gebruiker heet altijd admin."""
    scheme, _, rest = challenge.strip().partition(" ")
    if scheme.lower() == "basic":
        return "Basic " + base64.b64encode(("admin:" + password).encode("utf-8")).decode("ascii")
    if scheme.lower() != "digest":
        raise Failed("onbekende manier van inloggen")
    given = dict((k.lower(), a or b) for k, a, b in re.findall(r'(\w+)=(?:"([^"]*)"|([^\s,]+))', rest))
    realm, nonce, algorithm = given.get("realm", ""), given.get("nonce", ""), given.get("algorithm", "MD5")
    make = hashlib.sha256 if algorithm.upper() == "SHA-256" else hashlib.md5

    def digest(*parts):
        return make(":".join(parts).encode("utf-8")).hexdigest()
    nc, cnonce = "%08x" % count, binascii.hexlify(os.urandom(8)).decode("ascii")
    response = digest(digest("admin", realm, password), nonce, nc, cnonce, "auth", digest(method, path))
    return ('Digest username="admin", realm="%s", nonce="%s", uri="%s", algorithm=%s, response="%s", qop=auth, nc=%s, cnonce="%s"'
            % (realm, nonce, path, algorithm, response, nc, cnonce))


class Http(object):
    """Open verbinding met één apparaat; HomeWizard-meters kunnen er maar een paar tegelijk aan."""

    def __init__(self):
        self.conn, self.key = None, None
        self.challenge, self.count = None, 0  # hiermee gaat de volgende keer het wachtwoord meteen mee
        self.got, self.sent = 0, 0  # bytes van en naar het apparaat, zonder TLS en TCP
        self.insecure = device_tls()

    def close(self):
        if self.conn:
            self.conn.close()
        self.conn = None

    def get(self, url, headers, password=None):
        u = urlsplit(url)
        path = u.path + ("?" + u.query if u.query else "")
        for attempt in (1, 2):
            own = dict(headers)
            if password and self.challenge:
                self.count += 1
                own["Authorization"] = authorization(self.challenge, password, path, self.count)
            status, body, challenge = self.fetch(url, own)
            if status != 401 or not password or not challenge or attempt == 2:
                break
            self.challenge, self.count = challenge, 0
        if status != 200:
            raise Failed("wachtwoord klopt niet" if status == 401 and password else "HTTP %d" % status)
        try:
            return loads(body)
        except ValueError:
            raise Failed("geen geldig antwoord")

    def fetch(self, url, headers):
        """-> (HTTP-status, inhoud, gevraagde manier van inloggen)"""
        u = urlsplit(url)
        if u.scheme not in ("http", "https"):
            raise Failed("onbekend adres")
        key, path = (u.scheme, u.netloc), u.path + ("?" + u.query if u.query else "")
        if key != self.key:
            self.close()
            self.key = key
        for fresh in ((False, True) if self.conn else (True,)):
            if fresh:
                self.close()
                port = u.port or (443 if u.scheme == "https" else 80)
                if u.hostname in CLOUD and u.scheme == "https":
                    self.conn = http.client.HTTPSConnection(u.hostname, port, timeout=20, context=trusted())
                elif u.scheme == "https":
                    self.conn = http.client.HTTPSConnection(private_address(u.hostname, port), port, timeout=DEVICE_TIMEOUT, context=self.insecure)
                else:
                    self.conn = http.client.HTTPConnection(private_address(u.hostname, port), port, timeout=DEVICE_TIMEOUT)
            try:
                self.conn.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
                head = dict({"Host": u.netloc, "Accept": "application/json", "User-Agent": "hod-koppelaar"}, **headers)
                for k, v in head.items():
                    self.conn.putheader(k, v)
                self.conn.endheaders()
                self.sent += len(path) + 17 + sum(len(k) + len(v) + 4 for k, v in head.items())
                r = self.conn.getresponse()
                body = r.read(MAX_ANSWER + 1)
                self.got += len(body) + 19 + sum(len(k) + len(v) + 4 for k, v in r.getheaders())
                break
            except (http.client.HTTPException, OSError):
                self.close()
                if fresh:
                    raise
        if len(body) > MAX_ANSWER:
            self.close()
            raise Failed("antwoord te groot")
        return r.status, body, r.getheader("WWW-Authenticate")


def ask_battery(q):
    """Eén verzoek van Monitoring aan een HomeWizard-batterij, om een token te maken. Alleen in het eigen netwerk en alleen deze adressen."""
    u = urlsplit("https://" + str(q["host"]))
    if q["method"] not in ("GET", "POST", "DELETE") or q["path"] not in ("/api", "/api/user"):
        raise Failed("onbekend verzoek")
    port = u.port or 443
    conn = http.client.HTTPSConnection(private_address(u.hostname, port), port, timeout=DEVICE_TIMEOUT, context=Http().insecure)
    try:
        body = None if q.get("body") is None else dumps(q["body"])
        conn.request(q["method"], q["path"], body, dict({"Content-Type": "application/json", "Accept": "application/json"}, **(q.get("headers") or {})))
        r = conn.getresponse()
        raw = r.read(MAX_ANSWER)
    finally:
        conn.close()
    try:
        return {"status": r.status, "body": loads(raw)}
    except ValueError:
        return {"status": r.status, "body": None}


def old_tls():
    """Zoals Http.insecure, maar ook voor een ouder apparaat dat alleen oude versleuteling kent."""
    context = device_tls()
    try:
        context.set_ciphers("DEFAULT:@SECLEVEL=0")
        context.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED  # SSL 2 en 3 staan al uit bij options
    except (ssl.SSLError, AttributeError, ValueError):  # oude OpenSSL of Python: die kan het al
        pass
    return context


def ask_device_for(q):
    """Eén verzoek van Monitoring aan een apparaat in het eigen netwerk, bijvoorbeeld een stopcontact schakelen. -> het antwoord zoals Monitoring het krijgt"""
    tls = bool(q.get("tls"))
    u, path, method = urlsplit("//" + str(q["host"])), str(q["path"]), q["method"]
    port = u.port or (443 if tls else 80)
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE") or not re.match(r"/[!-~]*$", path) or port not in WEB_PORTS or not u.hostname:
        raise Failed("onbekend verzoek")
    address = private_address(u.hostname, port)
    if not WEB_LOCAL and (ipaddress.ip_address(address.split("%")[0]).is_loopback or address in own_addresses()):
        raise Failed("dit is het adres van de Koppelaar zelf")
    seconds = max(1, min(CALL_TIMEOUT, float(q.get("timeout") or DEVICE_TIMEOUT)))
    conn = (http.client.HTTPSConnection(address, port, timeout=seconds, context=Http().insecure) if tls else http.client.HTTPConnection(address, port, timeout=seconds))
    try:
        body = None if q.get("body") is None else str(q["body"]).encode("utf-8")
        headers, password = dict({"Host": u.netloc, "User-Agent": "hod-koppelaar"}, **(q.get("headers") or {})), q.get("password")
        for attempt in (1, 2):
            conn.request(method, path, body, headers)
            r = conn.getresponse()
            raw = r.read(CALL_TOTAL + 1)
            challenge = r.getheader("WWW-Authenticate")
            if r.status != 401 or not password or not challenge or attempt == 2:
                break
            headers["Authorization"] = authorization(challenge, password, path, 1, method)
    finally:
        conn.close()
    out = {"status": r.status, "headers": [list(h) for h in r.getheaders()][:60]}
    if raw:
        packed = raw if r.getheader("Content-Encoding") else zlib.compress(raw, 1)
        if len(raw) > CALL_TOTAL or len(packed) > CALL_PACKED:
            raise Failed("antwoord te groot")
        out.update(data=base64.b64encode(packed).decode("ascii"), z=packed is not raw)
    return out


class Line(threading.Thread):
    """Een tweede verbinding met Monitoring die open blijft staan. Monitoring antwoordt zodra er iets te doen is: een verzoek aan een apparaat, of een
    seintje om meteen een gewoon bericht te sturen. Staat alleen open als Monitoring daar in een gewoon bericht om vroeg (on)."""

    def __init__(self, app):
        threading.Thread.__init__(self, name="lijn", daemon=True)
        self.app, self.server, self.on = app, Server(app.cfg), threading.Event()
        self.lock, self.done, self.busy, self.known = threading.Condition(), [], set(), collections.deque(maxlen=200)
        self.workers = concurrent.futures.ThreadPoolExecutor(CALL_WORKERS)
        self.server.headers["X-Lijn"] = "1"

    def run(self):
        while not self.app.stop.is_set():
            if not self.on.wait(1):
                continue
            try:
                self.turn()
            except Exception as exc:
                log.debug("lijn met Monitoring: %s", explain(exc))
                self.on.clear()  # het eerstvolgende gewone bericht zet hem weer aan
        self.server.close()
        self.workers.shutdown(wait=False)

    def turn(self):
        with self.lock:
            if self.busy and not self.done:  # de uitslag van een verzoek gaat met het volgende bericht mee
                self.lock.wait(.5)
            done, have = list(self.done), sorted(self.busy | set(d["id"] for d in self.done))
        size = 0
        for i, d in enumerate(done):  # samen hooguit wat er in één bericht past
            size += len(d.get("data") or "")
            if i and size > CALL_PACKED:
                done = done[:i]
                break
        answer = self.server.post(dumps({"done": done, "have": have}), LINE_TIMEOUT)
        with self.lock:
            del self.done[:len(done)]
        if answer.get("off"):
            self.on.clear()
        if answer.get("wake"):
            self.app.hurry.set()
        for q in answer.get("calls") or ():
            if q["id"] not in self.known:
                self.known.append(q["id"])
                with self.lock:
                    self.busy.add(q["id"])
                self.workers.submit(self.work, q)

    def work(self, q):
        try:
            out = self.app.open_remote(q) if "remote" in q else ask_device_for(q)
        except Exception as exc:
            out = {"error": explain(exc)[:200]}
        with self.lock:
            self.busy.discard(q["id"])
            self.done.append(dict(out, id=q["id"]))
            self.lock.notify_all()


# ---------------------------------------------------------------------- webpagina van een apparaat op afstand
class WebSocket(object):
    """De kant van de klant van een WebSocket (RFC 6455), naar Monitoring of naar een apparaat."""

    def __init__(self, sock, host, path, headers, limit=4 * 1024 ** 2):
        self.sock, self.limit, self.lock, self.closed = sock, limit, threading.Lock(), False
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        head = dict(headers, Host=host, Upgrade="websocket", Connection="Upgrade")
        head.update({"Sec-WebSocket-Key": key, "Sec-WebSocket-Version": "13"})
        for k, v in head.items():
            if re.search(r"[\r\n]", "%s%s" % (k, v)):
                raise Failed("onbekend verzoek")
        sock.sendall(("GET %s HTTP/1.1\r\n%s\r\n" % (path, "".join("%s: %s\r\n" % x for x in head.items()))).encode("utf-8"))
        self.file = sock.makefile("rb")
        first, self.headers = self.file.readline(4096).split(None, 2), []
        while True:
            line = self.file.readline(16384)
            if line in (b"\r\n", b"\n", b"") or len(self.headers) > 100:
                break
            k, _, v = line.decode("latin-1").partition(":")
            self.headers.append([k.strip(), v.strip()])
        self.status = int(first[1]) if len(first) > 1 and first[1].isdigit() else 0
        wanted = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()).decode("ascii")
        if self.status != 101 or not any(k.lower() == "sec-websocket-accept" and v == wanted for k, v in self.headers):
            raise Failed("geen WebSocket (HTTP %d)" % self.status)

    def send(self, data, code=2):
        size, mask = len(data), os.urandom(4)
        head = struct.pack(">BB", 0x80 | code, 0x80 | size) if size < 126 else struct.pack(">BBH", 0x80 | code, 0xFE, size) if size < 65536 else struct.pack(">BBQ", 0x80 | code, 0xFF, size)
        if size:  # in één keer: per byte is dit in Python honderd keer zo traag
            long = (mask * (size // 4 + 1))[:size]
            data = (int.from_bytes(data, "big") ^ int.from_bytes(long, "big")).to_bytes(size, "big")
        with self.lock:
            self.sock.sendall(head + mask + data)

    def _exactly(self, n):
        out = self.file.read(n)
        if len(out) < n:
            raise Failed("de verbinding werd verbroken")
        return out

    def receive(self):
        """-> (1 = tekst of 2 = bytes, inhoud); None als de ander afsluit"""
        kind, out = None, b""
        while True:
            a, b = struct.unpack(">BB", self._exactly(2))
            size = b & 0x7F
            if size > 125:
                size = struct.unpack(">H" if size == 126 else ">Q", self._exactly(2 if size == 126 else 8))[0]
            if b & 0x80 or size + len(out) > self.limit:
                raise Failed("onleesbaar bericht")
            data, code = self._exactly(size), a & 0x0F
            if code == 8:
                return None
            if code == 9:
                self.send(data, 10)
            elif code in (0, 1, 2):
                kind, out = code or kind, out + data
                if a & 0x80:
                    return kind, out

    def close(self):
        if not self.closed:
            self.closed = True
            try:
                self.send(b"\x03\xe8", 8)
            except (OSError, ValueError):
                pass
        try:
            self.sock.shutdown(socket.SHUT_RDWR)  # maakt ook de thread wakker die nog op een bericht wacht
        except OSError:
            pass
        self.sock.close()


class Remote(threading.Thread):
    """De webpagina van één apparaat voor iemand die in Monitoring is ingelogd. Er gaat een eigen verbinding naar Monitoring, met daarop alle verzoeken door elkaar:
    berichten van 4 bytes nummer, 1 byte soort en de inhoud. De Koppelaar bewaakt zelf het adres, de poort en de tijd; Monitoring kan daar niet van afwijken.

    van Monitoring: 1 verzoek (JSON), 2 inhoud, 3 einde van de inhoud, 4 afbreken, 5 en 6 WebSocket-bericht (tekst, bytes)
    naar Monitoring: 1 status en koppen (JSON), 2 inhoud, 3 klaar, 4 mislukt (tekst), 5 en 6 WebSocket-bericht"""

    def __init__(self, app, q):
        threading.Thread.__init__(self, name="op afstand", daemon=True)
        self.app, self.id, self.host = app, str(q["remote"]), str(q["host"])
        if not re.match(r"[0-9a-zA-Z_-]{20,100}$", self.id) or not re.match(r"[0-9A-Za-z.-]{1,100}$", self.host):
            raise Failed("onbekend verzoek")
        self.check(int(q["port"]))
        self.end = time.monotonic() + max(60, min(REMOTE_LONGEST, float(q.get("seconds") or 0)))
        self.used, self.ems, self.streams, self.idle, self.lock = time.monotonic(), None, {}, [], threading.Lock()

    def check(self, port):
        """-> IP-adres; alleen een ander apparaat in het eigen netwerk"""
        if port not in REMOTE_PORTS and not 8000 <= port <= 8999 and not WEB_LOCAL:
            raise Failed("poort %d is niet toegestaan" % port)
        address = private_address(self.host, port)
        ip = ipaddress.ip_address(address.split("%")[0])
        if not WEB_LOCAL and (ip.is_loopback or ip.is_link_local or ip.is_multicast or address in own_addresses()):
            raise Failed("dit is het adres van de Koppelaar zelf")
        return address

    def connect(self):
        cfg = self.app.cfg
        server = Server(cfg)
        if not server.tls:
            private_address(server.host, server.port)
        sock = socket.create_connection((server.host, server.port), SERVER_TIMEOUT)
        try:
            if server.tls:
                sock = server.context.wrap_socket(sock, server_hostname=server.host)
            headers = dict((k, v) for k, v in server.headers.items() if k != "Content-Type")
            self.ems = WebSocket(sock, "%s:%d" % (server.host, server.port) if server.port not in (80, 443) else server.host, server.path, dict(headers, **{"X-Op-Afstand": self.id}))
        except Exception:
            sock.close()
            raise
        sock.settimeout(None)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)

    def give(self, n, kind, data=b""):
        self.ems.send(struct.pack(">IB", n, kind) + (data if isinstance(data, bytes) else dumps(data)))

    def run(self):
        log.info("op afstand: %s geopend", self.host)
        threading.Thread(target=self.watch, name="op afstand, tijd", daemon=True).start()
        try:
            while True:
                got = self.ems.receive()
                if got is None:
                    break
                n, kind = struct.unpack(">IB", got[1][:5])
                data, stream = got[1][5:], self.streams.get(n)
                if kind == 1 and stream is None:
                    self.used = time.monotonic()
                    self.start_stream(n, loads(data))
                elif stream is not None:
                    self.used = time.monotonic()
                    stream.take(kind, data)
        except Exception as exc:
            log.debug("op afstand: %s", explain(exc))
        self.shut()
        log.info("op afstand: %s gesloten", self.host)

    def watch(self):
        """Na de afgesproken tijd, of als er niets meer gebeurt, gaat hij dicht. Ook als Monitoring dat vergeet."""
        while not self.ems.closed and not self.app.stop.wait(1):
            if time.monotonic() > self.end or time.monotonic() - self.used > REMOTE_IDLE:
                break
        self.shut()

    def shut(self):
        self.ems.close()
        for s in list(self.streams.values()):
            s.stop()
        with self.lock:
            idle, self.idle = self.idle, []
        for _, conn in idle:
            conn.close()

    def start_stream(self, n, q):
        if len(self.streams) >= REMOTE_STREAMS:
            self.give(n, 4, b"te veel verzoeken tegelijk")
            return
        s = self.streams[n] = Stream(self, n, q)
        s.start()

    def take_conn(self, key):
        """Een verbinding met het apparaat die nog open staat, of None."""
        with self.lock:
            for i, (k, conn) in enumerate(self.idle):
                if k == key:
                    return self.idle.pop(i)[1]
        return None

    def keep_conn(self, key, conn):
        with self.lock:
            if len(self.idle) < 4 and not self.ems.closed:
                self.idle.append((key, conn))
                return
        conn.close()


class Stream(threading.Thread):
    """Eén verzoek van de browser aan het apparaat, of één WebSocket."""

    def __init__(self, remote, n, q):
        threading.Thread.__init__(self, name="op afstand %d" % n, daemon=True)
        self.remote, self.n, self.q = remote, n, q
        self.body, self.size, self.ready, self.halt = [], 0, threading.Event(), threading.Event()
        self.ws, self.conn = None, None

    def take(self, kind, data):
        if kind == 2:
            self.size += len(data)
            if self.size > REMOTE_BODY:
                self.halt.set()
            else:
                self.body.append(data)
        elif kind == 4:
            self.stop()
        elif kind in (5, 6) and self.ws:
            try:
                self.ws.send(data, kind - 4)
            except (OSError, Failed):
                self.stop()
        if kind == 3 or self.halt.is_set():
            self.ready.set()

    def stop(self):
        self.halt.set()
        self.ready.set()
        if self.ws:
            self.ws.close()
        elif self.conn and self.conn.sock:
            try:
                self.conn.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def run(self):
        try:
            q = self.q
            tls, port, path = bool(q.get("tls")), int(q["port"]), str(q["path"])
            if q["method"] not in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS") or not re.match(r"/[!-~]*$", path):
                raise Failed("onbekend verzoek")
            address = self.remote.check(port)
            headers = [(str(k), str(v)) for k, v in q.get("headers") or ()]
            if any(re.search(r"[\r\n]", k + v) for k, v in headers):
                raise Failed("onbekend verzoek")
            if q.get("ws"):
                self.follow(address, port, tls, path, headers)
            else:
                self.fetch(address, port, tls, q["method"], path, headers)
            self.remote.give(self.n, 3)
        except Exception as exc:
            if not self.remote.ems.closed:
                try:
                    self.remote.give(self.n, 4, explain(exc)[:200].encode("utf-8"))
                except (OSError, Failed):
                    pass
        finally:
            self.remote.streams.pop(self.n, None)

    def fetch(self, address, port, tls, method, path, headers):
        if not self.ready.wait(60) or self.halt.is_set():
            raise Failed("afgebroken")
        body, key = b"".join(self.body) or None, (tls, port)
        old = self.remote.take_conn(key) if method in ("GET", "HEAD") else None
        for conn in ((old, None) if old else (None,)):
            self.conn = conn or (http.client.HTTPSConnection(address, port, timeout=DEVICE_TIMEOUT * 5, context=old_tls()) if tls else http.client.HTTPConnection(address, port, timeout=DEVICE_TIMEOUT * 5))
            try:
                self.conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
                for k, v in headers:
                    self.conn.putheader(k, v)
                if body is not None or method in ("POST", "PUT", "PATCH"):
                    self.conn.putheader("Content-Length", str(len(body or b"")))
                self.conn.endheaders(body)
                r = self.conn.getresponse()
                break
            except (http.client.HTTPException, OSError):
                self.conn.close()
                if conn is None or self.halt.is_set():  # een bewaarde verbinding kan inmiddels dicht zijn: nog een keer
                    raise
        keep = False
        try:
            self.remote.give(self.n, 1, {"status": r.status, "headers": [list(h) for h in r.getheaders()][:100]})
            while not self.halt.is_set():
                part = r.read(REMOTE_PART)
                if not part:
                    keep = not r.length and not r.will_close
                    if r.length:
                        raise Failed("het antwoord is niet compleet")
                    break
                self.remote.used = time.monotonic()
                self.remote.give(self.n, 2, part)
        finally:
            if keep:
                self.remote.keep_conn(key, self.conn)
            else:
                self.conn.close()

    def follow(self, address, port, tls, path, headers):
        sock = socket.create_connection((address, port), DEVICE_TIMEOUT * 2)
        try:
            if tls:
                sock = old_tls().wrap_socket(sock)
            head = dict(headers)
            self.ws = WebSocket(sock, head.pop("Host", address), path, head)
        except Exception:
            sock.close()
            raise
        sock.settimeout(None)
        self.remote.give(self.n, 1, {"status": 101, "headers": [h for h in self.ws.headers if h[0].lower() == "sec-websocket-protocol"]})
        try:
            while not self.halt.is_set():
                got = self.ws.receive()
                if got is None:
                    break
                self.remote.give(self.n, 4 + got[0], got[1])
        finally:
            self.ws.close()


class Web(threading.Thread):
    """Eén pagina of bestand van een apparaat in het eigen netwerk ophalen, omdat Monitoring erom vraagt. Gaat in stukken naar Monitoring:
    ze wachten ingepakt in het geheugen, zodat een trage verbinding met Monitoring het apparaat niet ophoudt. Wat er gevraagd wordt bepaalt Monitoring."""

    def __init__(self, q, busy=lambda: False):
        threading.Thread.__init__(self, name="web", daemon=True)
        self.id, self.q, self.halt, self.busy = q["id"], q, threading.Event(), busy  # busy = de KNX-interface heeft het te druk
        self.lock, self.parts, self.n, self.size = threading.Condition(), collections.deque(), 0, 0  # size = bytes in parts

    def part(self):
        """Het oudste stuk dat Monitoring nog niet heeft; komt terug tot Monitoring zegt dat het binnen is."""
        with self.lock:
            return self.parts[0] if self.parts else None

    def got(self, n):
        with self.lock:
            while self.parts and self.parts[0]["n"] <= n:
                self.size -= len(self.parts.popleft().get("data") or "")
            self.lock.notify_all()

    def give(self, **part):
        end = time.monotonic() + WEB_IDLE
        with self.lock:
            while self.size > WEB_AHEAD and not self.halt.is_set():
                if time.monotonic() > end:
                    raise Failed("Monitoring haalt niets meer op")
                self.lock.wait(1)
            self.n += 1
            self.parts.append(dict(part, id=self.id, n=self.n))
            self.size += len(part["data"])

    def run(self):
        try:
            self.work()
        except Exception as exc:
            with self.lock:  # past er altijd bij
                self.n += 1
                self.parts.append({"id": self.id, "n": self.n, "last": True, "error": explain(exc)[:200]})

    def rest(self):
        """De KNX-verbinding gaat voor: antwoordt de interface niet, dan even wachten."""
        end = time.monotonic() + WEB_CALM
        while self.busy() and time.monotonic() < end and not self.halt.wait(0.1):
            pass

    def work(self):
        q = self.q
        tls, port = bool(q.get("tls")), int(q.get("port") or (443 if q.get("tls") else 80))
        if q["method"] not in ("GET", "POST") or not str(q["path"]).startswith("/") or port not in WEB_PORTS:
            raise Failed("onbekend verzoek")
        address = private_address(str(q["host"]), port)
        if not WEB_LOCAL and (ipaddress.ip_address(address.split("%")[0]).is_loopback or address in own_addresses()):
            raise Failed("dit is het adres van de Koppelaar zelf")
        conn = (http.client.HTTPSConnection(address, port, timeout=WEB_TIMEOUT, context=old_tls()) if tls
                else http.client.HTTPConnection(address, port, timeout=WEB_TIMEOUT))
        try:
            body = q.get("body")
            conn.request(q["method"], str(q["path"]), None if body is None else body.encode("utf-8"), dict({"User-Agent": "hod-koppelaar"}, **(q.get("headers") or {})))
            r = conn.getresponse()
            info, total = {"status": r.status, "headers": [list(h) for h in r.getheaders()][:60]}, 0
            last, broken = False, None
            while not last and not self.halt.is_set():
                raw = b""
                while not last and len(raw) < WEB_PART:
                    try:
                        more = r.read(WEB_PART - len(raw))
                    except Exception as exc:  # wat er al was gaat nog mee: Monitoring kan dan daar verder
                        more, broken = b"", exc
                    raw, last = raw + more, not more
                total += len(raw)
                if total > WEB_TOTAL:
                    raise Failed("bestand te groot")
                if last and r.length and not broken:  # http.client meldt een afgebroken bestand niet als er om een aantal bytes gevraagd wordt
                    broken = Failed("bestand niet compleet")
                packed = [zlib.compress(raw, 4)]
                if len(packed[0]) > WEB_PACKED:
                    half = len(raw) // 2
                    packed = [zlib.compress(raw[:half], 4), zlib.compress(raw[half:], 4)]
                while packed:
                    data = packed.pop(0)
                    self.give(data=base64.b64encode(data).decode("ascii"), last=last and not broken and not packed, **info)
                    info = {}
                if broken:
                    raise broken
                self.rest()
        finally:
            conn.close()


class Denied(Failed):
    """De omvormer kent dit register niet; de verbinding zelf is goed."""


class Modbus(object):
    """SolarEdge via Modbus TCP, alleen lezen. De omvormer staat één verbinding toe; die blijft open."""

    def __init__(self):
        self.sock, self.tid, self.once = None, 0, {}
        self.rows, self.deaf = None, set()  # rows = de rij blokken van deze omvormer; deaf = registers die hij niet kent
        self.got, self.sent = 0, 0

    def close(self):
        if self.sock:
            self.sock.close()
        self.sock, self.once, self.rows = None, {}, None

    def _exactly(self, n):
        out = b""
        while len(out) < n:
            part = self.sock.recv(n - len(out))
            if not part:
                raise Failed("verbinding verbroken")
            out += part
        self.got += n
        return out

    def _ask(self, r, addr, count):
        if self.sock is None:
            self.sock = socket.create_connection((private_address(r["host"], r["port"]), int(r["port"])), 10)
        self.tid = (self.tid + 1) & 0xFFFF
        self.sock.sendall(struct.pack(">HHHBBHH", self.tid, 0, 6, int(r["unit"]), 3, addr, count))
        self.sent += 12
        tid, _, _, _, code, n = struct.unpack(">HHHBBB", self._exactly(9))
        if code & 0x80 and tid == self.tid:
            raise Denied("Modbus-fout %d" % n)
        data = self._exactly(n)
        if tid != self.tid:
            raise Failed("Modbus-antwoord hoort bij ander verzoek")
        return list(struct.unpack(">%dH" % (n // 2), data))

    def read(self, r):
        addr, count = r["modbus"]
        if r.get("once") and addr in self.once:
            return self.once[addr]
        for attempt in (1, 2):
            try:
                regs = self._ask(r, addr, count)
                break
            except (OSError, Failed):
                self.close()
                if attempt == 2:
                    raise
        if r.get("once"):
            self.once[addr] = regs
        return regs

    def blocks(self, r):
        """De blokken achter het gewone deel, en losse registers. Welke Monitoring wil staat in r["blocks"]; wat deze omvormer niet heeft blijft weg."""
        want, out = r["blocks"], {"models": {}, "registers": {}}
        try:
            if self.rows is None:
                rows, addr = [], 40002
                while len(rows) < 40:
                    kind, size = self._ask(r, addr, 2)
                    if kind == 0xFFFF or not size:
                        break
                    rows.append((kind, size, addr))
                    addr += size + 2
                self.rows = rows
            for kind, size, addr in self.rows:
                if kind in want["models"]:
                    out["models"].setdefault(str(kind), []).append(self._ask(r, addr, min(size + 2, 125)))
            for item in want["registers"]:  # [adres, aantal] of [adres, aantal, toets]: alleen als er op "toets" iets staat
                addr, count = item[:2]
                if addr in self.deaf or len(item) > 2 and (out["registers"].get(str(item[2])) or [0])[0] in (0, 255, 0xFFFF):
                    continue
                try:
                    out["registers"][str(addr)] = self._ask(r, addr, count)
                except Denied:
                    self.deaf.add(addr)
        except (OSError, Failed):
            self.close()  # de volgende meting begint met een nieuwe verbinding
            raise
        return out


def logger_frame(serial):
    """De vraag om de actuele waarden aan de wifi-module van een omvormer (Trannergy, Omnik), met het serienummer van die module erin."""
    number = struct.pack("<I", int(serial))
    body = b"\x02\x40\x30" + number + number + b"\x01\x00"
    return b"\x68" + body + struct.pack("B", sum(bytearray(body)) & 255) + b"\x16"


def logger_modbus(serial, ask):
    """De vraag aan een nieuwere module (Solarman V5): een leesverzoek voor de omvormer erachter, met het serienummer van de module eromheen. Alleen functie 3 en 4: dat zijn de twee
    die niets kunnen veranderen."""
    function, address, count = int(ask["function"]), int(ask["address"]), int(ask["count"])
    if function not in (3, 4) or not 0 <= address < 65536 or not 1 <= count <= 125:
        raise Failed("onbekend verzoek")
    inner = struct.pack(">BBHH", int(ask.get("unit", 1)) & 255, function, address, count)
    crc = 0xFFFF
    for b in bytearray(inner):
        crc ^= b
        for _ in range(8):
            crc = crc >> 1 ^ 0xA001 if crc & 1 else crc >> 1
    payload = b"\x02" + b"\0" * 14 + inner + struct.pack("<H", crc)
    body = struct.pack("<H", len(payload)) + b"\x10\x45\x01\x00" + struct.pack("<I", int(serial)) + payload
    return b"\xa5" + body + struct.pack("B", sum(bytearray(body)) & 255) + b"\x15"


def logger_complete(data):
    """Zijn alle berichten in dit antwoord compleet? Elk begint met 0x68 (of 0xA5 bij een nieuwere module) en zijn lengte; wat er achteraan aan 0xFF staat is vulling."""
    data, at = bytearray(data), 0
    while at < len(data):
        if data[at] == 0xA5:
            if at + 2 >= len(data):
                return False
            at += 13 + data[at + 1] + data[at + 2] * 256
            continue
        if data[at] != 0x68:
            return True
        if at + 1 >= len(data):
            return False
        at += 1 + data[at + 1] + 12 + 1
    return 0 < at <= len(data)


class Logger(object):
    """De wifi-module in een omvormer van Trannergy of Omnik, alleen lezen. Op zijn webpagina staat het serienummer van de module; daarmee geeft hij op een andere poort
    de actuele waarden. Welke pagina's, welke stukken daaruit en welke van de twee soorten vragen bepaalt Monitoring. Lukt het een niet, dan is het ander genoeg."""

    def __init__(self):
        self.http, self.path, self.values, self.at, self.serial, self.pause = Http(), None, {}, None, None, 0
        self.own_got, self.own_sent, self.missed, self.live, self.reached = 0, 0, 0, None, False

    @property
    def got(self):
        return self.http.got + self.own_got

    @property
    def sent(self):
        return self.http.sent + self.own_sent

    def close(self):
        self.http.close()

    def read(self, r):
        now, error, frame = time.monotonic(), None, None
        self.serial = r.get("serial") or self.serial
        fresh = not self.serial  # nog geen serienummer: dat komt van de pagina, en dan is de module even druk
        if self.serial and now >= self.pause:
            frame, error = self._live(r)
        if self.at is None or now - self.at >= r.get("every", 60):
            try:
                self.values, self.at = self._page(r), now
                error = error if frame is None else None
            except (OSError, http.client.HTTPException, Failed) as exc:
                self.values, self.at, error = {}, None, exc
            finally:
                self.http.close()  # de module kan maar een paar verbindingen aan
            self.serial = r.get("serial") or self.values.get("module") or self.serial
        if not self.values and frame is None:
            raise error or Failed("geen bruikbaar antwoord")
        return {"values": self.values, "frame": frame, "module": self.serial, "live": "nog niet gevraagd" if fresh else self.live}

    def _live(self, r):
        """De actuele waarden, met elke soort vraag die Monitoring opgeeft tot er een antwoord komt. Blijft het stil, dan steeds minder vaak proberen."""
        error = None
        if not re.match(r"\d{1,10}$", str(self.serial)) or int(self.serial) >= 1 << 32:
            return None, None
        for ask in r.get("asks") or [{}]:
            try:
                frame = self._ask(r, logger_modbus(self.serial, ask) if ask.get("function") else logger_frame(self.serial))
                self.missed, self.live = 0, None
                return frame, None
            except (OSError, Failed) as exc:
                error = error or exc
                if not self.reached:  # er luistert niets, of hij staat uit
                    break
        self.missed += 1
        self.live = explain(error)[:200]
        self.pause = time.monotonic() + (min(3600, 300 * self.missed) if self.values else 30)
        return None, error

    def _page(self, r):
        wrong = None
        for path in ([self.path] if self.path else r["paths"]):
            try:
                status, body, _ = self.http.fetch("http://%s%s" % (r["host"], path), dict(r.get("headers") or {}, Accept="*/*"))
            except http.client.BadStatusLine as exc:
                if exc.line in ("", "''"):  # helemaal geen antwoord: hij hing op
                    raise
                # een pagina die er niet is geeft soms iets zonder HTTP-kop
                wrong = Failed("op zijn webpagina staan geen waarden van een omvormer")
                self.http.close()
                continue
            if status == 401:
                raise Failed("gebruikersnaam of wachtwoord klopt niet")
            text, found = body.decode("latin-1") if status == 200 else "", {}
            for name, pattern in r["take"].items():
                m = re.search(pattern, text)
                if m:
                    found[name] = m.group(1).strip()[:200]
            if any(name in found for name in r["must"]):
                self.path = path
                return found
            wrong = Failed("HTTP %d" % status if status != 200 else "op zijn webpagina staan geen waarden van een omvormer")
        self.path = None
        raise wrong

    def _ask(self, r, ask):
        port, out = int(r.get("port", 8899)), b""
        wait = max(1, min(15, r.get("wait") or DEVICE_TIMEOUT))
        end = time.monotonic() + wait
        self.reached = False
        sock = socket.create_connection((private_address(r["host"].partition(":")[0], port), port), DEVICE_TIMEOUT)
        self.reached = True
        try:
            sock.settimeout(wait)
            sock.sendall(ask)
            self.own_sent += len(ask)
            while not logger_complete(out) and len(out) < 2048:
                if time.monotonic() > end:
                    raise Failed("geen antwoord op tijd")
                part = sock.recv(1024)
                if not part:
                    break
                out += part
        finally:
            sock.close()
        self.own_got += len(out)
        if not out:
            raise Failed("leeg antwoord")
        return binascii.hexlify(out).decode("ascii")


# ====================================================================== RSCP
RSCP_PORT, RSCP_WAIT, RSCP_PAUSE = 5033, 5, 300     # s: wachten op antwoord; rust na een geweigerde inlog, anders zet de centrale het account misschien op slot
RSCP_BLOCK = 32
# Alleen deze nummers mogen gevraagd worden. Ze lezen allemaal iets uit; wat er niet bij staat (instellen, schakelen) weigert dit programma zelf, wie er ook om vraagt.
RSCP_READ = frozenset(
    list(range(0x01000001, 0x0100000A)) + [0x0100001F, 0x01000020, 0x01000073]                     # vermogens, laadniveau, laadpaal, noodstroom
    + [0x03040000, 0x03040001] + [0x03000000 + i for i in (1, 2, 3, 8, 0x0A, 0x0B, 0x0C, 0x0D, 0x0F, 0x16, 0x17)]        # batterij
    + [0x02040000, 0x02040001, 0x020DC001, 0x020DC002, 0x020DC003]                                  # strengen van de zonnepanelen
    + [0x0A000001, 0x0A000019])                                                                     # serienummer en firmware
RSCP_FIXED = {1: "?", 2: "b", 3: "B", 4: "h", 5: "H", 6: "i", 7: "I", 8: "q", 9: "Q", 10: "f", 11: "d", 12: "I"}


def _rijndael_tables():
    power, x = [], 1
    for _ in range(255):
        power.append(x)
        x ^= x << 1 ^ (0x11B if x & 0x80 else 0)
    log = dict((v, i) for i, v in enumerate(power))
    times = lambda a, b: power[(log[a] + log[b]) % 255] if a and b else 0
    box = []
    for i in range(256):
        b = power[(255 - log[i]) % 255] if i else 0
        box.append(b ^ (b << 1 | b >> 7) & 255 ^ (b << 2 | b >> 6) & 255 ^ (b << 3 | b >> 5) & 255 ^ (b << 4 | b >> 4) & 255 ^ 0x63)
    back = [0] * 256
    for i, v in enumerate(box):
        back[v] = i
    turn = lambda t: [t] + [[(w >> 8 * n | w << 32 - 8 * n) & 0xFFFFFFFF for w in t] for n in (1, 2, 3)]
    lock = turn([times(s, 2) << 24 | s << 16 | s << 8 | times(s, 3) for s in box])
    mix = [times(v, 14) << 24 | times(v, 9) << 16 | times(v, 13) << 8 | times(v, 11) for v in range(256)]
    return box, back, lock, turn([mix[s] for s in back]), turn(mix), [power[log[2] * n % 255] for n in range(15)]


class Rijndael(object):
    """Rijndael met een sleutel en blokken van 32 bytes, in CBC: elk blok hangt aan het vorige, ook over berichten heen."""
    tables = None

    def __init__(self, key):
        if Rijndael.tables is None:
            Rijndael.tables = _rijndael_tables()
        box, _, _, _, mix, rounds = self.tables
        w = list(struct.unpack(">8I", key))
        word = lambda v: box[v >> 24] << 24 | box[v >> 16 & 255] << 16 | box[v >> 8 & 255] << 8 | box[v & 255]
        for i in range(8, 120):
            t = w[i - 1]
            if i % 8 == 0:
                t = word((t << 8 | t >> 24) & 0xFFFFFFFF) ^ rounds[i // 8 - 1] << 24
            elif i % 8 == 4:
                t = word(t)
            w.append(w[i - 8] ^ t)
        self.keys = [w[i:i + 8] for i in range(0, 120, 8)]
        self.back = [self.keys[14]] + [[mix[0][v >> 24] ^ mix[1][v >> 16 & 255] ^ mix[2][v >> 8 & 255] ^ mix[3][v & 255] for v in k] for k in self.keys[13:0:-1]] + [self.keys[0]]
        self.sent = self.got = b"\xff" * RSCP_BLOCK

    def _block(self, data, keys, t, box, a, b, c):
        s = [x ^ k for x, k in zip(struct.unpack(">8I", data), keys[0])]
        t0, t1, t2, t3 = t
        for k in keys[1:14]:
            s = [t0[s[i] >> 24] ^ t1[s[i + a & 7] >> 16 & 255] ^ t2[s[i + b & 7] >> 8 & 255] ^ t3[s[i + c & 7] & 255] ^ k[i] for i in range(8)]
        return struct.pack(">8I", *[(box[s[i] >> 24] << 24 | box[s[i + a & 7] >> 16 & 255] << 16 | box[s[i + b & 7] >> 8 & 255] << 8 | box[s[i + c & 7] & 255]) ^ keys[14][i] for i in range(8)])

    def encrypt(self, data):
        out, data = [], data + b"\0" * (-len(data) % RSCP_BLOCK)
        for at in range(0, len(data), RSCP_BLOCK):
            mixed = bytes(bytearray(x ^ y for x, y in zip(bytearray(data[at:at + RSCP_BLOCK]), bytearray(self.sent))))
            self.sent = self._block(mixed, self.keys, self.tables[2], self.tables[0], 1, 3, 4)
            out.append(self.sent)
        return b"".join(out)

    def decrypt(self, data):
        out = []
        for at in range(0, len(data), RSCP_BLOCK):
            block = data[at:at + RSCP_BLOCK]
            out.append(bytes(bytearray(x ^ y for x, y in zip(bytearray(self._block(block, self.back, self.tables[3], self.tables[1], 7, 5, 4)), bytearray(self.got)))))
            self.got = block
        return b"".join(out)


def rscp_pack(items):
    """[[nummer, soort, waarde], ...] -> bytes. Soort 0 = een vraag zonder waarde, 13 = tekst, 14 = een lijst van hetzelfde."""
    out = b""
    for tag, kind, value in items:
        data = b"" if kind == 0 else rscp_pack(value) if kind == 14 else value.encode("utf-8") if kind == 13 else struct.pack("<" + RSCP_FIXED[kind], value)
        out += struct.pack("<IBH", tag, kind, len(data)) + data
    return out


def rscp_unpack(data, deep=0):
    out, at = [], 0
    while at + 7 <= len(data) and len(out) < 500:
        tag, kind, size = struct.unpack("<IBH", data[at:at + 7])
        raw, at = data[at + 7:at + 7 + size], at + 7 + size
        if len(raw) < size:
            raise Failed("het antwoord van de centrale is niet compleet")
        if kind == 14:
            value = rscp_unpack(raw, deep + 1) if deep < 6 else None
        elif kind == 13:
            value = raw.split(b"\0")[0].decode("utf-8", "replace")[:200]
        elif kind == 255:
            value = struct.unpack("<I", raw)[0] if size == 4 else 0
        elif kind in RSCP_FIXED and struct.calcsize("<" + RSCP_FIXED[kind]) == size:
            value = struct.unpack("<" + RSCP_FIXED[kind], raw)[0]
            value = None if value != value or value in (float("inf"), float("-inf")) else value
        else:
            value = None
        out.append([tag, kind, value])
    return out


def rscp_frame(data, now):
    head = b"\xe3\xdc\x00\x11" + struct.pack("<qIH", int(now), int(now % 1 * 1e9), len(data)) + data
    return head + struct.pack("<I", zlib.crc32(head) & 0xFFFFFFFF)


def rscp_checked(items):
    """Alleen vragen die iets lezen."""
    for tag, kind, value in items:
        if tag not in RSCP_READ or kind not in (0, 5, 14):
            raise Failed("onbekend verzoek")
        if kind == 14:
            rscp_checked(value)
    return items


class Rscp(object):
    """Een centrale van E3/DC of Hager via RSCP. De verbinding blijft open; een geweigerde inlog wordt pas na een tijdje opnieuw geprobeerd."""

    def __init__(self, resolve):
        self.resolve, self.sock, self.box, self.who = resolve, None, None, None
        self.got, self.sent, self.pause, self.why = 0, 0, 0, None

    def close(self):
        if self.sock:
            self.sock.close()
        self.sock = self.box = None

    def read(self, r):
        """r = {"host", "port", "user", "password", "key", "ask": [[nummer, soort, waarde], ...]} -> het antwoord in dezelfde vorm"""
        ask, who = rscp_checked(r["ask"]), (r["host"], r.get("port"), r["user"], r["password"], r["key"])
        if who != self.who:
            self.close()
            self.who, self.pause = who, 0
        if time.monotonic() < self.pause:
            raise Failed(self.why)
        try:
            if self.sock is None:
                self._login(r)
            return self._ask(ask)
        except Exception:
            self.close()
            raise

    def _refused(self, why):
        self.pause, self.why = time.monotonic() + RSCP_PAUSE, why
        return Failed(why)

    def _login(self, r):
        port, key = int(r.get("port") or RSCP_PORT), r["key"].encode("utf-8")
        if not key or len(key) > RSCP_BLOCK:
            raise Failed("het RSCP-wachtwoord is leeg of te lang")
        self.sock = socket.create_connection((self.resolve(r["host"], port), port), RSCP_WAIT)
        self.sock.settimeout(RSCP_WAIT)
        self.box = Rijndael(key + b"\xff" * (RSCP_BLOCK - len(key)))
        try:
            got = self._ask([[1, 14, [[2, 13, r["user"]], [3, 13, r["password"]]]]])
        except (Failed, ConnectionError):       # met een verkeerde sleutel is het voor de centrale onzin: hij hangt op
            raise self._refused("de centrale verbreekt de verbinding: het RSCP-wachtwoord klopt waarschijnlijk niet")
        level = next((v for tag, kind, v in got if tag == 0x00800001 and kind != 255), None)
        if not level:
            raise self._refused("de centrale weigert de inlog: controleer het e-mailadres en het wachtwoord van E3/DC")

    def _ask(self, items):
        data = self.box.encrypt(rscp_frame(rscp_pack(items), time.time()))
        self.sock.sendall(data)
        self.sent += len(data)
        end, plain, need = time.monotonic() + RSCP_WAIT, b"", None
        while need is None or len(plain) < need:
            block = b""
            while len(block) < RSCP_BLOCK:
                if time.monotonic() > end:
                    raise Failed("geen antwoord op tijd")
                part = self.sock.recv(RSCP_BLOCK - len(block))
                if not part:
                    raise Failed("de centrale verbrak de verbinding")
                block += part
            self.got += RSCP_BLOCK
            plain += self.box.decrypt(block)
            if need is None:
                if plain[:2] != b"\xe3\xdc":
                    raise Failed("onleesbaar antwoord van de centrale")
                size, crc = struct.unpack("<H", plain[16:18])[0], bytearray(plain)[3] & 0x10
                need = 18 + size + (4 if crc else 0)
        if crc and struct.unpack("<I", plain[need - 4:need])[0] != zlib.crc32(plain[:need - 4]) & 0xFFFFFFFF:
            raise Failed("het antwoord van de centrale is beschadigd")
        return rscp_unpack(plain[18:18 + size])
# ====================================================================== einde RSCP


# ---------------------------------------------------------------------- zoeken naar apparaten
def own_address():
    """Eigen adres in het netwerk. Er wordt niets verstuurd: UDP kiest alleen een route."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 9))
        return ipaddress.ip_address(s.getsockname()[0])
    except OSError:
        return None
    finally:
        s.close()


def own_addresses():
    """Alle eigen IPv4-adressen; leeg als dat niet te zien is."""
    out = set([str(own_address())])
    try:
        out.update(re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", subprocess.check_output(["ip", "-4", "-o", "addr"], stderr=subprocess.STDOUT, timeout=10).decode("utf-8", "replace")))
    except (OSError, subprocess.SubprocessError):
        pass
    return out


def networks(asked=None):
    """De netwerken om af te zoeken: het gevraagde, of alle waar deze Koppelaar zelf in zit."""
    if asked:
        net = ipaddress.ip_network(str(asked), strict=False)
        if net.version != 4 or not net.is_private or net.num_addresses > SCAN_ADDRESSES:
            raise Failed("%s is geen eigen netwerk of te groot om af te zoeken" % net)
        return [net]
    own, out = own_address(), []
    around = own and ipaddress.ip_network("%s/24" % own, strict=False)
    try:
        with open("/proc/net/route") as fh:
            routes = [line.split() for line in fh][1:]
    except (IOError, OSError):  # geen Linux
        routes = []
    for r in routes:
        if r[2] != "00000000" or r[7] in ("00000000", "FFFFFFFF") or re.match(r"docker|hassio|br-|veth|virbr|lxc|tun|wg", r[0]):
            continue
        net = ipaddress.ip_network("%s/%s" % tuple(socket.inet_ntoa(struct.pack("=L", int(x, 16))) for x in (r[1], r[7])), strict=False)
        if net.num_addresses > SCAN_ADDRESSES:  # te groot: alleen de buurt van de Koppelaar
            net = around if own and own in net else None
        if net is not None and net.is_private and not net.is_link_local and net not in out:
            out.append(net)
    if not out and around is not None and around.is_private:
        out.append(around)
    if not out:
        raise Failed("geen eigen netwerk gevonden")
    return out[:4]


def open_ports(todo, halt, note=lambda: None):
    """Op welke van deze (adres, poort) iets luistert -> {adres: [poorten]}. note = na elke groep adressen"""
    found = {}
    for at in range(0, len(todo), SCAN_SOCKETS):
        waiting, end = {}, time.monotonic() + SCAN_WAIT
        try:
            for ip, port in todo[at:at + SCAN_SOCKETS]:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                waiting[s] = (ip, port)
                s.setblocking(False)
                s.connect_ex((ip, port))
            while waiting and time.monotonic() < end and not halt.is_set():
                _, ready, broken = select.select([], list(waiting), list(waiting), max(0, end - time.monotonic()))
                for s in set(ready + broken):
                    ip, port = waiting.pop(s)
                    if s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR) == 0:
                        found.setdefault(ip, []).append(port)
                    s.close()
        finally:
            for s in waiting:
                s.close()
        note()
        if halt.is_set():
            break
    return found


def names_of(addresses, seconds=8):
    """{adres: naam} volgens de router. Wie niet op tijd antwoordt blijft zonder naam."""
    todo, out = collections.deque(addresses), {}

    def work():
        while todo:
            try:
                ip = todo.popleft()
                out[ip] = socket.gethostbyaddr(ip)[0][:60]
            except (IndexError, OSError, UnicodeError):
                pass
    threads = [threading.Thread(target=work, name="namen", daemon=True) for _ in range(16)]
    for t in threads:
        t.start()
    end = time.monotonic() + seconds
    for t in threads:
        t.join(max(0, end - time.monotonic()))
    todo.clear()
    return dict(out)


def ask_device(ip, ports, probes, halt):
    """De vragen van Monitoring stellen tot er een herkenbaar antwoord komt -> {nummer van de vraag: {"status", "body"}}"""
    http_, answers = Http(), {}

    def good(i):
        return answers.get(i, {}).get("status") == 200 and answers[i]["body"] is not None
    for i, p in enumerate(probes):
        after = p.get("after")
        if halt.is_set() or p["port"] not in ports or (any(good(j) for j in answers) if after is None else not good(after)):
            continue
        if p.get("only") and bool(isinstance(answers[after]["body"], dict) and answers[after]["body"].get(p["only"][0])) != p["only"][1]:
            continue
        try:
            if "modbus" in p:
                modbus = Modbus()
                try:
                    answers[i] = {"status": 200, "body": modbus.read({"host": ip, "port": p["port"], "unit": p.get("unit", 1), "modbus": p["modbus"]})}
                finally:
                    modbus.close()
                continue
            status, raw, _ = http_.fetch("%s://%s:%d%s" % ("https" if p.get("tls") else "http", ip, p["port"], p["path"]), p.get("headers") or {})
            try:
                body = loads(raw) if len(raw) <= SCAN_BODY else None
            except ValueError:
                body = None
            answers[i] = {"status": status, "body": body if isinstance(body, dict) else None}
        except Exception as exc:  # geen apparaat dat wij zoeken
            log.debug("zoeken, %s: %s", ip, explain(exc))
    http_.close()
    return answers


def neighbours(path="/proc/net/arp"):
    """{adres: MAC-adres} van alles in het eigen netwerk waar deze computer net mee sprak. Daaraan herkent Monitoring een apparaat dat een ander adres kreeg."""
    try:
        with open(path, encoding="ascii", errors="replace") as fh:
            rows = [line.split() for line in fh][1:]
    except (IOError, OSError):
        return {}
    return dict((r[0], r[3].lower()) for r in rows if len(r) >= 6 and r[2] != "0x0" and r[3] != "00:00:00:00:00:00")


def page_at(ip, port):
    """Staat hier een webpagina voor een mens? -> [adres, poort, https, titel] van waar hij na doorsturen uitkomt, of None"""
    context, path = Http().insecure, "/"
    order = [True, False] if port in PAGE_TLS else [False, True]
    for tls in order:
        for _ in range(4):
            conn = (http.client.HTTPSConnection(ip, port, timeout=DEVICE_TIMEOUT, context=context) if tls else http.client.HTTPConnection(ip, port, timeout=DEVICE_TIMEOUT))
            try:
                conn.request("GET", path, headers={"Accept": "text/html,*/*;q=0.5", "User-Agent": "Mozilla/5.0 (hod-koppelaar)"})
                r = conn.getresponse()
                kind, go, body = (r.getheader("Content-Type") or "").lower(), r.getheader("Location"), r.read(PAGE_BODY)
            except (OSError, http.client.HTTPException, ValueError):
                break  # misschien wel met, of zonder, versleuteling
            finally:
                conn.close()
            if r.status in (301, 302, 303, 307, 308) and go:
                u = urlsplit(go)
                if u.netloc and u.hostname != ip or u.scheme not in ("", "http", "https"):
                    return None
                try:
                    if u.netloc:
                        tls, port = u.scheme == "https", u.port or (443 if u.scheme == "https" else 80)
                except ValueError:
                    return None
                path = (u.path if u.path.startswith("/") else "/" + u.path) + ("?" + u.query if u.query else "")
                if not re.match(r"/[!-~]*$", path) or port not in REMOTE_PORTS and not 8000 <= port <= 8999 and not WEB_LOCAL:
                    return None
                continue
            if r.status == 400 and not tls and b"https" in body.lower():
                break
            if not (r.status in (200, 403) and "html" in kind or r.status == 401 and ("html" in kind or r.getheader("WWW-Authenticate"))):
                return None
            m = re.search(r"<title[^>]*>(.*?)</title", body.decode("utf-8", "replace"), re.S | re.I)
            return [ip, port, tls, " ".join(html.unescape(m.group(1)).split())[:80] if m else ""]
    return None


def find_pages(hosts, halt):
    """Webpagina's van apparaten die er zijn -> [[adres, poort, https, titel], ...]. Vraagt alleen de startpagina op en logt nergens in."""
    mine = own_addresses()
    hosts = [ip for ip in hosts if ip not in mine or WEB_LOCAL]
    found = open_ports([(ip, port) for port in PAGE_PORTS for ip in hosts], halt)
    out = {}
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for x in pool.map(lambda a: None if halt.is_set() else page_at(*a), [(ip, port) for ip in hosts for port in sorted(found.get(ip, ()))]):
            if x:
                out[x[0], x[1]] = x
    # dezelfde pagina met en zonder versleuteling is er één
    both = set((x[0], x[3]) for x in out.values() if x[2])
    return [x for _, x in sorted(out.items()) if x[2] or (x[0], x[3]) not in both][:300]


def scan(q, busy, halt):
    """Zoekt in het eigen netwerk naar apparaten. Wat er gevraagd wordt en wat een antwoord betekent bepaalt Monitoring.
    busy = (adres, poort) van omvormers die al worden uitgelezen: die laten maar één verbinding toe."""
    nets, probes = networks(q.get("network")), q["probes"]
    hosts = []
    for net in nets:
        hosts += [str(ip) for ip in (net if net.prefixlen > 30 else list(net)[1:-1])]
    ports = sorted(set(int(p["port"]) for p in probes))
    around = {}  # alles wat er in het eigen netwerk antwoordde, ook zonder open poort: {adres: MAC-adres}
    found = open_ports([(ip, port) for port in ports for ip in hosts if (ip, port) not in busy], halt, lambda: around.update(neighbours()))
    always = set(p["port"] for p in probes if p.get("keep"))
    out, size = [], 0
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        jobs = [(ip, pool.submit(ask_device, ip, found[ip], probes, halt)) for ip in hosts if ip in found]
        for ip, job in jobs:
            answers = job.result()
            if not always & set(found[ip]) and not any(a["body"] is not None or a["status"] in (401, 403) for a in answers.values()):
                continue
            item = {"ip": ip, "ports": found[ip], "answers": dict((str(i), a) for i, a in answers.items())}
            size += len(dumps(item))
            if size > SCAN_TOTAL:
                break
            out.append(item)
    if q.get("knx"):
        out += [{"ip": ip, "ports": [], "answers": {}, "knx": x} for ip, x in sorted(knx_search(hosts, halt).items())][:20]
    macs = neighbours()
    for item in out:
        if item["ip"] in macs:
            item["mac"] = macs[item["ip"]]
    log.info("zoeken in %s: %d adressen antwoorden", ", ".join(map(str, nets)), len(found))
    answer = {"networks": [str(n) for n in nets], "devices": out}
    if q.get("pages"):  # alleen waar apparaten op afstand te openen zijn
        around.update(macs)
        answer["pages"] = find_pages(sorted(set(found) | set(ip for ip in around if any(ipaddress.ip_address(ip) in n for n in nets))), halt)
    if q.get("seen"):  # alleen als Monitoring nieuwe apparaten in het netwerk moet melden
        around.update(macs)
        mine = sorted((ip, mac) for ip, mac in around.items() if any(ipaddress.ip_address(ip) in n for n in nets))[:SCAN_ADDRESSES]
        names = names_of([ip for ip, mac in mine if not int(mac[:2], 16) & 2])
        answer["seen"] = [[ip, mac, names.get(ip, "")] for ip, mac in mine]
    return answer


class Reader(threading.Thread):
    """Leest één apparaat uit in zijn eigen tempo; een traag apparaat houdt de rest niet op."""

    def __init__(self, dev, app):
        threading.Thread.__init__(self, name=dev["name"], daemon=True)
        self.dev, self.app, self.halt = dev, app, threading.Event()
        self.http, self.modbus, self.logger, self.rscp, self.kept, self.ok = Http(), Modbus(), Logger(), Rscp(private_address), {}, None

    def run(self):
        while not self.halt.is_set():
            start = time.monotonic()
            try:
                self.app.box.add(self.read())
            except Exception:
                log.exception("%s: onverwachte fout", self.name)
            wait = float(self.dev["interval"])
            if self.app.offline:
                wait = max(wait, self.app.offline_every)
            self.halt.wait(max(0.5, wait - (time.monotonic() - start)))
        self.http.close()
        self.modbus.close()
        self.logger.close()
        self.rscp.close()

    def traffic(self):
        every = (self.http, self.modbus, self.logger, self.rscp)
        return sum(x.got for x in every), sum(x.sent for x in every)

    def read(self):
        start, record = time.monotonic(), {"d": self.dev["id"]}
        got, sent = self.traffic()
        try:
            answers = []
            for i, r in enumerate(self.dev["requests"]):
                answers.append(self.answer(i, r, answers))
            record["r"] = answers
            self.note(True, "")
        except Exception as exc:  # hoort bij de meting: Monitoring laat zien dat dit apparaat niet antwoordt
            record.pop("r", None)
            record["e"] = explain(exc)[:200]
            self.note(False, record["e"])
        record["t"] = round(self.app.clock.now(), 1)
        record["ms"] = int((time.monotonic() - start) * 1000)
        after = self.traffic()
        record["b"] = [after[0] - got, after[1] - sent]
        return record

    def answer(self, i, r, earlier):
        if "modbus" in r:
            return self.modbus.read(r)
        if "logger" in r:
            return self.logger.read(r["logger"])
        if r.get("only"):  # [nummer van een eerder verzoek, veld, wel of niet gevuld]
            n, key, wanted = r["only"]
            if bool(isinstance(earlier[n], dict) and earlier[n].get(key)) != wanted:
                return None
        at, value = self.kept.get(i, (None, None))
        if at is not None and time.monotonic() - at < r.get("every", 0):
            return value
        try:
            value = self.modbus.blocks(r) if "blocks" in r else self.rscp.read(r["rscp"]) if "rscp" in r else self.http.get(r["url"], r.get("headers") or {}, r.get("password"))
        except Exception:
            if not r.get("optional"):
                raise
            value = None
        self.kept[i] = (time.monotonic(), value)
        return value

    def note(self, ok, error):
        if ok != self.ok:
            log.info("%s: %s", self.name, "wordt uitgelezen" if ok else "geen antwoord (%s)" % error)
        self.ok = ok


# ---------------------------------------------------------------------- KNX
KNX_PORT = 3671
KNX_GROUP = "224.0.23.12"
KNX_STATUS = {0x22: "de interface kent dit soort verbinding niet", 0x23: "de interface staat deze verbinding niet toe",
              0x24: "alle verbindingen van de interface zijn bezet"}


def knx_frame(service, body):
    return struct.pack(">BBHH", 6, 0x10, service, 6 + len(body)) + body


def knx_endpoint(address=None, protocol=1):
    """HPAI: waar het antwoord heen moet."""
    host, port = address or ("0.0.0.0", 0)
    return struct.pack(">BB4sH", 8, protocol, socket.inet_aton(host), port)


def knx_parse(data):
    """-> (soort bericht, inhoud) of None"""
    if len(data) < 6 or data[0] != 6 or data[1] != 0x10:
        return None
    service, size = struct.unpack(">HH", data[2:6])
    return (service, data[6:size]) if 6 <= size <= len(data) else None


def knx_telegram(cemi):
    """Een groepstelegram -> (bron, groepsadres, soort, inhoud); ander busverkeer -> None. Soort: 0 opvragen, 1 antwoord, 2 schrijven, 3 beveiligd.
    Inhoud is een getal van hooguit 6 bits, hex, of None."""
    if len(cemi) < 2 or cemi[0] not in (0x29, 0x2E):  # van de bus, of de bevestiging van wat zelf verstuurd is
        return None
    p = 2 + cemi[1]
    if len(cemi) < p + 9 or not cemi[p + 1] & 0x80:  # geen groepsadres
        return None
    source, target, size = struct.unpack(">HHB", cemi[p + 2:p + 7])
    data = cemi[p + 7:p + 8 + size]
    if size < 1 or len(data) != size + 1 or not target:
        return None
    apci = (data[0] & 3) << 8 | data[1]
    if apci == 0x3F1:
        return source, target, 3, None
    kind = {0: 0, 0x40: 1, 0x80: 2}.get(apci & 0x3C0)
    if kind is None or data[0] & 0xFC:
        return None
    return source, target, kind, None if not kind else data[1] & 0x3F if size == 1 else binascii.hexlify(data[2:]).decode("ascii")


def knx_personal(cemi):
    """Een bericht tussen twee apparaten -> (bron, doel, inhoud, niet bevestigd); ander busverkeer -> None."""
    if len(cemi) < 2 or cemi[0] not in (0x29, 0x2E):
        return None
    p = 2 + cemi[1]
    if len(cemi) < p + 8 or cemi[p + 1] & 0x80:
        return None
    source, target, size = struct.unpack(">HHB", cemi[p + 2:p + 7])
    return source, target, cemi[p + 7:p + 8 + size], cemi[p] & 1


def knx_search(hosts, halt):
    """KNX/IP-interfaces zoeken: iedereen tegelijk vragen, en elk adres apart voor als multicast niet doorkomt."""
    found, s = {}, socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    own = own_address()
    try:
        s.bind((str(own) if own else "", 0))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 4)
        me = knx_endpoint((str(own) if own else "0.0.0.0", s.getsockname()[1]))

        def listen(seconds):
            end = time.monotonic() + seconds
            while not halt.is_set():
                if not select.select([s], [], [], max(0, end - time.monotonic()))[0]:
                    return
                try:
                    data, sender = s.recvfrom(2048)
                except OSError:  # daar luistert niets
                    continue
                service, body = knx_parse(data) or (None, b"")
                if service == 0x0202 and len(body) > 8:  # antwoord met het adres erin
                    found[sender[0]] = {"port": struct.unpack(">H", body[6:8])[0] or KNX_PORT, "dibs": body[8:]}
                elif service == 0x0204 and sender[0] not in found:
                    found[sender[0]] = {"port": sender[1], "dibs": body}
        for i, (host, service) in enumerate([(KNX_GROUP, 0x0201)] + [(h, 0x0203) for h in hosts] + [(KNX_GROUP, 0x0201)]):
            try:
                s.sendto(knx_frame(service, me), (host, KNX_PORT))
            except OSError:
                pass
            if i % 32 == 31:
                listen(0.1)
        listen(3)
    finally:
        s.close()
    return dict((ip, {"port": x["port"], "dibs": binascii.hexlify(x["dibs"][:512]).decode("ascii")}) for ip, x in found.items())


class Knx(threading.Thread):
    """Luistert mee op de KNX-bus via een KNX/IP-interface (tunnel) of -router. Welke groepsadressen ertoe doen bepaalt Monitoring, en dat vertaalt
    de waarden ook. Met "log" gaat elk telegram mee voor het KNX-logboek. Schrijven op de bus kan alleen met "write", en dan alleen wat Monitoring
    op dat moment vraagt; uit zichzelf vraagt dit programma alleen waarden op. Ook op verzoek: kijken of apparaten er nog zijn, zie check."""

    def __init__(self, cfg, app):
        threading.Thread.__init__(self, name="KNX", daemon=True)
        self.cfg, self.app, self.halt = cfg, app, threading.Event()
        self.addresses = set(int(a) for a in cfg["addresses"])
        self.routing, self.tcp = cfg.get("connection") == "routing", cfg.get("connection") == "tunneling_tcp"
        self.values, self.ok, self.error, self.told, self.changed = {}, None, None, None, False
        self.sock, self.asked, self.lost = None, None, 0  # asked = wanneer gevraagd is of de interface er nog is
        self.log, self.todo, self.known, self.current = [], collections.deque(), collections.deque(maxlen=200), None
        self.pings, self.ping, self.next_ping, self.own = collections.deque(), None, 0, None
        self.forget()

    # ---- opdrachten van Monitoring
    def order(self, o):
        """Een bericht voor de bus. Hetzelfde verzoek komt terug tot Monitoring de uitslag heeft."""
        if o["id"] in self.known:
            return
        self.known.append(o["id"])
        if o.get("kind") == "ping":
            wanted = o.get("ia")
            if not isinstance(wanted, list) or not 0 < len(wanted) <= 50 or not all(isinstance(a, int) and 0 < a < 65536 for a in wanted):
                return self.finish(o["id"], "onbekend verzoek")
            if self.ok is not True:
                return self.finish(o["id"], self.error or "geen verbinding met de KNX-interface")
            return self.pings.append({"id": o["id"], "ia": wanted, "r": []})
        data = o.get("data")
        fits = isinstance(data, int) and 0 <= data < 64 or bool(re.match(r"([0-9a-f]{2}){1,14}$", str(data)))
        if o.get("kind") not in (0, 2) or not fits or not 0 < int(o["ga"]) < 65536:
            return self.finish(o["id"], "onbekend verzoek")
        if o["kind"] == 2 and not self.cfg.get("write"):
            return self.finish(o["id"], "sturen staat uit")
        if self.ok is not True:
            return self.finish(o["id"], self.error or "geen verbinding met de KNX-interface")
        self.todo.append(o)

    def finish(self, number, error=None, result=None):
        self.app.knx_done.append({"id": number, "e": error, "r": result})

    def drop(self, error):
        """Wat nog niet weg is komt er niet meer van."""
        if self.current:
            self.finish(self.current[0], error)
            self.current = None
        while self.todo:
            self.finish(self.todo.popleft()["id"], error)
        self.ping = None
        while self.pings:
            self.finish(self.pings.popleft()["id"], error)

    # ---- doet een apparaat het nog
    def check(self, now):
        """Vraagt een apparaat wat het is en hangt weer op, zoals ETS een adres controleert. Er wordt niets gelezen of geschreven dat de
        installatie verandert. Eén apparaat tegelijk. Uitslag: 0 geen antwoord, 1 hangt meteen op, 2 antwoord."""
        job, p = self.pings[0], self.ping
        if p is None:
            if now < self.next_ping:
                return
            address = job["ia"][len(job["r"])]
            p = self.ping = {"ia": address, "send": [b"\x80", b"\x43\x00"], "got": 0, "end": now + KNX_PING, "over": False}  # verbinden, wat ben je
            if address == self.own:
                p.update(send=[], got=1, over=True)
        if not p["over"] and now > p["end"]:
            p.update(send=[b"\x81"], over=True)  # ophangen
        if p["send"]:
            if not self.sent and now >= self.next_ping:
                part = p["send"].pop(0)
                self.put(p["ia"], 0x60, 0xB0, part)
                self.next_ping = now + KNX_PAUSE
        elif p["over"]:
            job["r"].append(p["got"])
            self.ping = None
            if len(job["r"]) == len(job["ia"]):
                self.pings.popleft()
                self.finish(job["id"], None, job["r"])

    def answered(self, cemi):
        """Zegt het apparaat dat aan de beurt is iets terug?"""
        got, p = knx_personal(cemi), self.ping
        if not got or not p or p["over"]:
            return
        source, target, part, failed = got
        if cemi[0] == 0x2E:
            if target == p["ia"] and failed:  # niemand op de bus nam het aan
                p.update(send=[], over=True)
        elif source == p["ia"] and part and (not self.routing or target == 0xFFFA):
            if part[0] == 0x81:
                p.update(send=[], got=max(1, p["got"]), over=True)
            elif part[0] & 0xC0 == 0x40:  # het antwoord: bevestigen en ophangen
                p.update(send=[struct.pack(">B", 0xC2 | part[0] & 0x3C), b"\x81"], got=2, over=True)
            elif part[0] & 0xC0 == 0xC0:
                p["got"] = 2

    def forget(self):
        self.channel, self.seq_in, self.seq_out, self.sent, self.buffer, self.queue = None, 0, 0, None, b"", collections.deque()

    def busy(self):
        """Antwoordt de interface niet, of is de verbinding net weg?"""
        now, asked = time.monotonic(), self.asked
        return self.ok is False and now - self.lost < WEB_CALM or asked is not None and now - asked > KNX_LAG

    # ---- metingen
    def note(self, ok, error=None):
        if (ok, error) != (self.ok, self.error):
            log.info("KNX: %s", "verbonden" if ok else "geen verbinding (%s)" % error)
            self.changed = True
        if self.ok and not ok:
            self.lost = time.monotonic()
        self.ok, self.error = ok, error

    def report(self):
        """Een meting met de laatste waarde per groepsadres. Ook zonder waarden af en toe: dan weet Monitoring dat er niets veranderde."""
        now, app = time.monotonic(), self.app
        every = app.offline_every if app.offline else FAST_EVERY if app.fast and self.log else KNX_EVERY if self.values or self.log else KNX_QUIET
        if self.ok is None or not (self.changed or self.told is None or now - self.told >= every):
            return
        self.told, self.changed = now, False
        values, self.values = self.values, {}
        t, rows, self.log = round(app.clock.now(), 1), self.log, []
        record = {"t": t, "knx": self.ok, "e": self.error, "k": sorted(values.items())}
        for i in range(0, max(1, len(rows)), KNX_ROWS):
            if rows:
                record["x"] = [[int(round((x[0] - t) * 1000))] + list(x[1:]) for x in rows[i:i + KNX_ROWS]]
            app.box.add(record)
            record = dict(record, k=[])

    # ---- verbinding
    def run(self):
        wait = KNX_RETRY
        while not self.halt.is_set():
            start = time.monotonic()
            try:
                self.connect()
                self.note(True)
                self.listen()
            except Exception as exc:
                self.note(False, explain(exc)[:200])
            self.disconnect()
            self.drop(self.error or "de verbinding met de KNX-interface werd verbroken")
            wait = KNX_RETRY if time.monotonic() - start > 120 else min(wait * 2, 60)
            while not self.halt.wait(0.5) and time.monotonic() - start < wait:
                self.report()
        if self.ok:
            self.report()

    def connect(self):
        self.forget()
        if self.routing:
            group = self.cfg.get("group") or KNX_GROUP
            if not ipaddress.ip_address(group).is_multicast:
                raise Failed("%s is geen multicast-adres" % group)
            self.peers, self.control = None, (group, KNX_PORT)
            self.sock = s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", KNX_PORT))
            own = own_address()
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton(group) + socket.inet_aton(str(own) if own else "0.0.0.0"))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 16)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 0)
            return
        host, port = self.cfg.get("host"), int(self.cfg.get("port") or KNX_PORT)
        if not host or self.cfg.get("connection") == "automatic":
            found = knx_search([host] if host else [], self.halt)
            if not found:
                raise Failed("geen KNX-interface gevonden in het netwerk")
            host = host if host in found else sorted(found)[0]
            port = found[host]["port"]
        address = private_address(host, port)
        self.peers, self.control = {address}, (address, port)
        if self.tcp:
            self.sock = socket.create_connection(self.control, DEVICE_TIMEOUT)
            me = knx_endpoint(None, 2)
        else:
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                probe.connect(self.control)  # verstuurt niets; zo is bekend via welk eigen adres dit gaat
                own = probe.getsockname()[0]
            finally:
                probe.close()
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.bind((own, 0))
            me = knx_endpoint(self.sock.getsockname())
        self.me, self.data = me, self.control
        self.send(0x0205, me + me + b"\x04\x04\x02\x00")
        body = self.expect(0x0206, 10)
        self.own = struct.unpack(">H", body[12:14])[0] if len(body) >= 14 else None
        if len(body) < 2 or body[1]:
            code = body[1] if len(body) > 1 else 0
            raise Failed("de KNX-interface weigert: %s" % KNX_STATUS.get(code, "code 0x%02x" % code))
        self.channel = body[0]
        if not self.tcp and len(body) >= 10:  # berichten kunnen naar een ander adres moeten dan het aanmelden
            ip, other = socket.inet_ntoa(body[4:8]), struct.unpack(">H", body[8:10])[0]
            self.data = (ip if ipaddress.ip_address(ip).is_private and ip != "0.0.0.0" else address, other or port)
            self.peers.add(self.data[0])

    def disconnect(self):
        if self.sock is None:
            return
        try:
            if self.channel is not None:  # anders houdt de interface deze plek nog minuten bezet
                self.send(0x0209, struct.pack(">BB", self.channel, 0) + self.me)
                self.expect(0x020A, 1)
        except Exception:
            pass
        self.sock.close()
        self.sock = self.channel = None

    def send(self, service, body, data=False):
        if self.tcp:
            self.sock.sendall(knx_frame(service, body))
        else:
            self.sock.sendto(knx_frame(service, body), self.data if data else self.control)

    def receive(self, seconds):
        """Het volgende bericht, of None als er niets komt."""
        if self.queue:
            return self.queue.popleft()
        if not select.select([self.sock], [], [], seconds)[0]:
            return None
        if not self.tcp:
            data, sender = self.sock.recvfrom(2048)
            return knx_parse(data) if self.peers is None or sender[0] in self.peers else None
        data = self.sock.recv(4096)
        if not data:
            raise Failed("de KNX-interface verbrak de verbinding")
        self.buffer += data
        while len(self.buffer) >= 6:
            size = struct.unpack(">H", self.buffer[4:6])[0]
            if self.buffer[:2] != b"\x06\x10" or not 6 <= size <= 2048:
                raise Failed("onbegrijpelijk antwoord; is dit een KNX-interface?")
            if len(self.buffer) < size:
                break
            self.queue.append(knx_parse(self.buffer[:size]))
            self.buffer = self.buffer[size:]
        return self.queue.popleft() if self.queue else None

    def expect(self, service, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            got = self.receive(min(0.5, max(0, end - time.monotonic())))
            if got and got[0] == service:
                return got[1]
            self.report()
        raise Failed("geen antwoord van de KNX-interface")

    # ---- meeluisteren
    def listen(self):
        reads = collections.deque(sorted(self.addresses) if self.cfg.get("read") else [])
        now = time.monotonic()
        self.alive, self.asked, tries, next_read = now, None, 0, now
        while not self.halt.is_set():
            got = self.receive(0.05 if reads or self.sent or self.todo or self.pings or self.app.fast else 0.5)
            if got:
                self.handle(*got)
            self.report()
            now = time.monotonic()
            if self.sent and now - self.sent[2] > 1:  # niet bevestigd: één keer opnieuw
                if self.sent[3]:
                    raise Failed("de KNX-interface antwoordt niet meer")
                self.send(0x0420, self.sent[1], True)
                self.sent = (self.sent[0], self.sent[1], now, True)
            if self.current and now - self.current[2] > KNX_CONFIRM:
                self.finish(self.current[0], "geen bevestiging van de KNX-interface")
                self.current = None
            if self.todo and not self.sent and not self.current:
                o = self.todo.popleft()
                self.current = (o["id"], o["ga"], now)
                self.transmit(o["ga"], o["kind"], o.get("data"))
                if self.routing:  # daar komt geen bevestiging op
                    self.finish(o["id"])
                    self.current = None
            elif reads and not self.sent and now >= next_read:
                self.transmit(reads.popleft())
                next_read = now + KNX_PAUSE
            elif self.pings:
                self.check(now)
            if self.routing:
                continue
            if self.asked is not None and self.alive >= self.asked:
                self.asked, tries = None, 0
            if now - (self.alive if self.asked is None else self.asked) > (10 if self.asked is not None else KNX_WATCH if self.app.web else KNX_ALIVE):
                if tries == 3:
                    raise Failed("de KNX-interface antwoordt niet meer")
                self.asked, tries = now, tries + 1
                self.send(0x0207, struct.pack(">BB", self.channel, 0) + self.me)

    def handle(self, service, body):
        if self.routing:
            if service == 0x0530:
                self.telegram(body)
            return
        if len(body) < 2 or (body[1] if service in (0x0420, 0x0421) else body[0]) != self.channel:
            return
        if service == 0x0420 and len(body) > 4:
            if not self.tcp:
                if body[2] not in (self.seq_in, (self.seq_in - 1) & 255):
                    return
                self.send(0x0421, struct.pack(">BBBB", 4, self.channel, body[2], 0), True)
                if body[2] != self.seq_in:  # herhaald, omdat onze bevestiging zoekraakte
                    return
                self.seq_in = (self.seq_in + 1) & 255
            self.telegram(body[4:])
        elif service == 0x0421 and self.sent and body[2] == self.sent[0]:
            if len(body) > 3 and body[3]:
                raise Failed("de KNX-interface weigert een bericht (code 0x%02x)" % body[3])
            self.sent = None
        elif service == 0x0208:
            if body[1]:
                raise Failed("de KNX-interface kent de verbinding niet meer")
            self.alive = time.monotonic()
        elif service == 0x0209:
            self.send(0x020A, struct.pack(">BB", self.channel, 0))
            self.channel = None
            raise Failed("de KNX-interface verbrak de verbinding")

    def telegram(self, cemi):
        got = knx_telegram(cemi)
        if not got:
            return self.answered(cemi)
        source, target, kind, value = got
        own = cemi[0] == 0x2E
        if own and self.current and target == self.current[1]:
            self.finish(self.current[0], "niemand op de bus bevestigde het bericht" if cemi[2 + cemi[1]] & 1 else None)
            self.current = None
        if not own and kind in (1, 2) and target in self.addresses:
            self.values[target] = value
        self.note_telegram(source, target, kind, value)

    def note_telegram(self, *telegram):
        """Voor het KNX-logboek. Zonder internet houdt dat de helft van de opslag vrij voor de metingen."""
        app = self.app
        if self.cfg.get("log") and len(self.log) < 20000 and not (app.offline and app.cache.bytes > app.cache.max_bytes / 2):
            self.log.append((app.clock.now(),) + telegram)

    def transmit(self, address, kind=0, data=0):
        """Zet een bericht op de bus: standaard een leesverzoek. Schrijven gebeurt alleen op verzoek van Monitoring, zie order."""
        body = struct.pack(">BB", 0, 0x80 | data if isinstance(data, int) else 0x80) + (b"" if isinstance(data, int) else binascii.unhexlify(data)) if kind == 2 else b"\0\0"
        if self.routing:
            self.note_telegram(0xFFFA, address, kind, data if kind == 2 else None)
        self.put(address, 0xE0, 0xBC, body)

    def put(self, address, target, control, body):
        """target: 0xE0 voor een groepsadres, 0x60 voor één apparaat."""
        cemi = struct.pack(">BBBBHHB", 0x29 if self.routing else 0x11, 0, control, target, 0xFFFA if self.routing else 0, address, len(body) - 1) + body
        if self.routing:
            return self.send(0x0530, cemi)
        body = struct.pack(">BBBB", 4, self.channel, self.seq_out, 0) + cemi
        self.send(0x0420, body, True)
        if not self.tcp:
            self.sent = (self.seq_out, body, time.monotonic(), False)
        self.seq_out = (self.seq_out + 1) & 255


class Box(object):
    """Metingen die nog in een pakketje moeten."""

    def __init__(self):
        self.lock, self.records = threading.Lock(), collections.deque()

    def add(self, record):
        with self.lock:
            self.records.append(record)

    def age(self, now):
        with self.lock:
            return now - self.records[0]["t"] if self.records else 0

    def full(self):
        return len(self.records) >= MAX_CHUNK

    def take(self):
        with self.lock:
            return [self.records.popleft() for _ in range(min(len(self.records), MAX_CHUNK))]


# ---------------------------------------------------------------------- het apparaat zelf
class Top(object):
    """Welke programma's de processor en het geheugen gebruiken. Alleen de naam: in de rest van een opdrachtregel kan een wachtwoord staan."""

    def __init__(self, text, root="/"):
        self.text, self.root, self.old, self.at, self.names = text, root, {}, None, {}
        try:
            self.tick, self.page = os.sysconf("SC_CLK_TCK"), os.sysconf("SC_PAGE_SIZE")
        except (AttributeError, ValueError):  # geen Linux
            self.tick, self.page = 100, 4096

    def name(self, pid, comm):
        line = self.text("proc", pid, "cmdline").split("\0")
        if not line[0]:
            return "Linux zelf"  # onderdelen van de kernel hebben geen opdrachtregel
        if SCRIPTS.match(comm):
            for x in line[1:]:
                if x and not x.startswith("-") and "=" not in x and (("/" in x and not x.endswith("/")) or re.search(r"\.(py|js|jar|pl|rb|php|sh)$", x)):
                    return ("%s (%s)" % (os.path.basename(x), comm))[:40]
        return comm[:40]

    def read(self):
        """-> [[naam, % van de hele processor, MB], ...], de drukste eerst; leeg de eerste keer"""
        now, new, names, sums = time.monotonic(), {}, {}, {}
        try:
            pids = [p for p in os.listdir(os.path.join(self.root, "proc")) if p.isdigit()]
        except OSError:
            return []
        for pid in pids:
            head, _, rest = self.text("proc", pid, "stat").rpartition(")")
            f = rest.split()
            if len(f) < 22:  # net gestopt
                continue
            key = (pid, f[19])  # een nummer wordt hergebruikt, met een andere starttijd
            new[key] = int(f[11]) + int(f[12])
            names[key] = self.names.get(key) or self.name(pid, head.partition("(")[2])
            if self.at is not None:
                x = sums.setdefault(names[key], [0, 0])
                x[0] += max(0, new[key] - self.old.get(key, 0 if self.old else new[key]))
                x[1] += int(f[21]) * self.page
        before, self.old, self.at, self.names = self.at, new, now, names
        if before is None or now - before < 0.5:
            return []
        whole = (now - before) * self.tick * (os.cpu_count() or 1) / 100.0
        rows = [[n, round(min(100, c / whole), 1), round(m / 1e6)] for n, (c, m) in sums.items()]
        busy = sorted(rows, key=lambda r: (-r[1], -r[2]))[:TOP_COUNT]
        return busy + [r for r in sorted(rows, key=lambda r: -r[2])[:3] if r not in busy]  # en wie het meeste geheugen heeft


def ping(address, seconds=1.5):
    """Antwoordt dit adres op een ping? -> ms, False als er geen antwoord komt, None als dit programma niet mag pingen"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_ICMP)
    except (OSError, AttributeError):
        return None
    try:
        s.settimeout(seconds)
        body = struct.pack(">BBHHH", 8, 0, 0, 0, 1) + b"koppelaar!"
        total = sum(struct.unpack(">%dH" % (len(body) // 2), body))
        total = (total >> 16) + (total & 0xFFFF)
        begin = time.monotonic()
        s.sendto(body[:2] + struct.pack(">H", ~(total + (total >> 16)) & 0xFFFF) + body[4:], (address, 0))
        s.recv(200)
        return round((time.monotonic() - begin) * 1000, 1)
    except (OSError, socket.timeout):
        return False
    finally:
        s.close()


class Checks(threading.Thread):
    """Kijkt of de router en het internet antwoorden, zodat Monitoring na een storing kan zeggen waar die zat."""

    def __init__(self, app):
        threading.Thread.__init__(self, name="netwerk", daemon=True)
        self.app, self.now, self.told = app, {}, None  # now = {"router_ms", "internet_ms"}
        self.gone = {}  # {"router" of "internet": sinds wanneer weg}
        self.soon = threading.Event()  # Monitoring antwoordt niet: meteen kijken

    def gateway(self):
        for line in self.app.stats.text("proc", "net", "route").split("\n")[1:]:
            r = line.split()
            if len(r) > 7 and r[1] == "00000000" and int(r[3], 16) & 2:
                return socket.inet_ntoa(struct.pack("=L", int(r[2], 16)))
        return None

    def router(self):
        """-> (antwoordt: True, False of None als dat niet te zien is, ms of None)"""
        address = self.gateway()
        if not address:
            return False, None  # geen route naar buiten: kabel los of wifi weg
        ms = ping(address)
        if ms:
            return True, ms
        try:  # sommige routers antwoorden niet op een ping; op het netwerk zelf moeten ze wel antwoorden
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.sendto(b"", (address, 9))
            s.close()
        except OSError:
            return False, None
        time.sleep(0.3)
        return address in neighbours(), None

    def internet(self):
        for address in INTERNET:
            begin = time.monotonic()
            try:
                socket.create_connection(address, 3).close()
                return True, round((time.monotonic() - begin) * 1000, 1)
            except (OSError, socket.timeout):
                pass
        return False, None

    def look(self):
        (router, router_ms), (internet, internet_ms) = self.router(), self.internet()
        if internet:
            router = True  # het gaat via de router, ook als die zelf niets zegt
        elif not self.app.offline and not self.app.server.near:
            internet = True  # Monitoring is wel bereikbaar: hier wordt alleen het nakijken tegengehouden
        self.now = dict((k, v) for k, v in (("router_ms", router_ms), ("internet_ms", internet_ms)) if v)
        for key, ok in (("router", router), ("internet", internet)):
            if ok:
                self.gone.pop(key, None)
            else:
                self.gone.setdefault(key, [time.monotonic(), 0])[1] += 1
        if any(n < 2 for _, n in self.gone.values()):
            return True  # één keer niets horen kan toeval zijn
        state = (not self.gone.get("router"), not self.gone.get("internet"))
        if state != self.told:
            self.told = state
            since = min([t for t, _ in self.gone.values()] or [time.monotonic()])
            self.app.box.add({"t": round(self.app.clock.now(), 1), "net": {"router": state[0], "internet": state[1]}, "ago": round(time.monotonic() - since, 1)})
        return bool(self.gone)

    def run(self):
        while not self.app.stop.is_set():
            again = False
            try:
                again = self.look()
            except Exception:
                log.exception("netwerk nakijken mislukt")
            self.soon.wait(CHECK_AGAIN if again or self.app.offline else CHECK_EVERY)
            self.soon.clear()


def machine(text, root="/"):
    """Wat voor machine dit is en of er iets aan gedaan moet worden. Eén keer per dag: updates uitrekenen kost op een kleine computer een paar tellen."""
    out, at = {}, lambda *p: os.path.join(root, *p)
    name = re.search(r'^PRETTY_NAME="?([^"\n]+)', text("etc", "os-release"), re.M)
    model = text("proc", "device-tree", "model").strip("\0 \n") or text("sys", "class", "dmi", "id", "product_name").strip()
    out.update(os=name.group(1)[:80] if name else None, kernel=os.uname().release[:60], model=model[:80] or None, cores=os.cpu_count(),
               container=os.path.exists(at("run", "systemd", "container")) or "container=" in text("proc", "1", "environ") or None)
    try:
        env = dict(os.environ, LC_ALL="C")
        lines = subprocess.check_output(["nice", "-n", "19", "apt-get", "-s", "-o", "Debug::NoLocking=true", "dist-upgrade"], stderr=subprocess.DEVNULL, timeout=300, env=env).decode("utf-8", "replace").split("\n")
        new = [x for x in lines if x.startswith("Inst ")]
        out.update(updates=len(new), security=sum("ecurity" in x for x in new))
        lists = at("var", "lib", "apt", "lists")
        ages = [os.path.getmtime(os.path.join(lists, f)) for f in os.listdir(lists) if f.endswith("Release")]
        out["lists"] = round((time.time() - max(ages)) / 86400, 1) if ages else None  # zo oud is de lijst van updates, in dagen
    except (OSError, subprocess.SubprocessError):  # geen Debian
        pass
    out["reboot"] = os.path.exists(at("run", "reboot-required"))
    throttled = text("sys", "devices", "platform", "soc", "soc:firmware", "get_throttled").strip()
    if re.match(r"(0x)?[0-9a-fA-F]+$", throttled):
        bits = int(throttled, 16)
        out["power"] = "nu" if bits & 1 else "eerder" if bits & 0x10000 else "goed"  # voeding van een Raspberry Pi: nu te zwak, of sinds het opstarten een keer
    out["at"] = int(time.time())
    return out


class Stats(object):
    """Hoe het met dit apparaat gaat. Wat het systeem niet doorgeeft (geen Linux, oude kernel, container) blijft weg."""

    def __init__(self, app, root="/"):
        self.app, self.root, self.old = app, root, None
        self.top, self.top_at, self.ticks = Top(self.text, root), None, None
        self.rates()

    def cores(self):
        """Hoe druk elke kern het heeft, in procenten sinds de vorige keer."""
        new = []
        for line in self.text("proc", "stat").split("\n"):
            w = line.split()
            if w and re.match(r"cpu\d+$", w[0]):
                t = [int(x) for x in w[1:9]]
                new.append((sum(t), sum(t) - t[3] - t[4]))
        old, self.ticks = self.ticks, new
        if not old or len(old) != len(new) or any(n[0] <= o[0] for n, o in zip(new, old)):
            return []
        return [round(100.0 * (n[1] - o[1]) / (n[0] - o[0])) for n, o in zip(new, old)][:64]

    def text(self, *path):
        try:
            with open(os.path.join(self.root, *path)) as fh:
                return fh.read()
        except (IOError, OSError, ValueError):
            return ""

    def uptime(self):
        """Seconden sinds het apparaat startte, of None."""
        line = self.text("proc", "uptime").split()
        return float(line[0]) if line else None

    def counters(self):
        """Tellers die alleen oplopen: tijd, processortijd (bezig, totaal), eigen processortijd, netwerk en berichten aan Monitoring."""
        out = {"at": time.monotonic(), "own": time.process_time(), "ems_in": self.app.server.got, "ems_out": self.app.server.sent}
        cpu = self.text("proc", "stat").split("\n")[0].split()
        if len(cpu) > 5 and cpu[0] == "cpu":
            ticks = [int(x) for x in cpu[1:9]]
            out["total"], out["busy"] = sum(ticks), sum(ticks) - ticks[3] - ticks[4]  # zonder niets doen en wachten op de schijf
        # alleen de netwerkkaart naar buiten: bruggen en containers zouden hetzelfde verkeer dubbel tellen
        routes = [line.split() for line in self.text("proc", "net", "route").split("\n")[1:]]
        cards = [r[0] for r in routes if len(r) > 7 and r[1] == "00000000"]
        for line in self.text("proc", "net", "dev").split("\n"):
            name, _, rest = line.partition(":")
            if cards and name.strip() == cards[0] and len(rest.split()) > 8:
                out["net_in"], out["net_out"] = int(rest.split()[0]), int(rest.split()[8])
        return out

    def rates(self):
        """Verschil met de vorige keer, per seconde of als percentage."""
        old, new, out = self.old, self.counters(), {}
        self.old = new
        if not old or new["at"] - old["at"] < 0.5:
            return out
        seconds = new["at"] - old["at"]
        for key in ("net_in", "net_out", "ems_in", "ems_out"):
            if key in new and new[key] >= old.get(key, new[key] + 1):  # een teller die opnieuw begon telt niet
                out[key] = round((new[key] - old[key]) / seconds / 1000, 3)
        out["cpu_own"] = round(100 * (new["own"] - old["own"]) / seconds / (os.cpu_count() or 1), 2)
        if new.get("total", 0) > old.get("total", new.get("total", 0)):
            out["cpu"] = round(100.0 * (new["busy"] - old["busy"]) / (new["total"] - old["total"]), 1)
        return out

    def read(self):
        out, cache = self.rates(), self.app.cache
        memory = dict((k, int(v) / 1024.0) for k, v in re.findall(r"^(\w+):\s+(\d+) kB", self.text("proc", "meminfo"), re.M))
        if memory.get("MemTotal"):
            free = memory.get("MemAvailable", memory.get("MemFree", 0) + memory.get("Buffers", 0) + memory.get("Cached", 0))
            out.update(memory=round(100 - 100 * free / memory["MemTotal"], 1), memory_total=round(memory["MemTotal"]))
        own = re.search(r"^VmRSS:\s+(\d+) kB", self.text("proc", "self", "status"), re.M)
        if own:
            out["memory_own"] = round(int(own.group(1)) / 1024.0, 1)
        disk = shutil.disk_usage(self.app.folder)
        out.update(disk=round(100 - 100.0 * disk.free / disk.total, 1), disk_free=round(disk.free / 1e9, 2), disk_total=round(disk.total / 1e9, 1))
        size = 0
        for end in ("", "-wal", "-shm"):
            try:
                size += os.path.getsize(cache.path + end)
            except OSError:
                pass
        out.update(db=round(size / 1e6, 3), queue=cache.count, queue_mb=round(cache.bytes / 1e6, 3))
        zones = [int(x) / 1000.0 for x in (self.text("sys", "class", "thermal", "thermal_zone%d" % i, "temp").strip() for i in range(8)) if re.match(r"\d+$", x)]
        zones = [x for x in zones if 0 < x < 150]
        if zones:
            out["temperature"] = round(max(zones), 1)
        uptime = self.uptime()
        if uptime is not None:
            out["uptime"] = round(uptime / 3600, 2)
        if self.app.server.took is not None and not self.app.offline:
            out["latency"] = self.app.server.took
        cores = self.cores()
        if cores:
            out.update(cores=cores, core_max=max(cores))
        out.update(self.app.checks.now)
        if self.top_at is None or time.monotonic() - self.top_at >= TOP_EVERY - 1:
            self.top_at = time.monotonic()
            top = self.top.read()
            if top:
                out["top"] = top
        return out


# ---------------------------------------------------------------------- Monitoring
def movable(base, new):
    """Mag Monitoring deze Koppelaar naar dit adres sturen? Alleen versleuteld, en binnen het domein uit de instellingen: van ems.voorbeeld.nl mag
    naar monitoring.voorbeeld.nl, en nergens anders heen. Wie Monitoring zou overnemen kan de metingen en de koppelcode zo niet naar zichzelf laten gaan."""
    a = urlsplit(base)
    home = (a.hostname or "").partition(".")[2]
    return isinstance(new, str) and a.scheme == "https" and "." in home and bool(re.match(r"https://[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.%s\Z" % re.escape(home), new))


class Address(object):
    """Het adres waar de metingen heen gaan. Monitoring kan een ander adres opgeven; dat staat in <data>/adres.json, want bij de instellingen kan het programma
    niet schrijven. Verandert iemand het adres in de instellingen, dan telt dat weer."""

    def __init__(self, base, folder):
        self.base, self.path, self.error = base.rstrip("/"), os.path.join(folder, "adres.json"), None
        try:
            with open(self.path) as fh:
                d = json.load(fh)
        except (IOError, OSError, ValueError):
            d = None
        d = d if isinstance(d, dict) and d.get("from") == self.base else {}
        self.error = d.get("error")
        self.moved = d["to"] if movable(self.base, d.get("to")) and d["to"] != self.base else None

    @property
    def url(self):
        return self.moved or self.base

    def save(self, url, error=None):
        self.moved, self.error = url if url != self.base else None, error
        with open(self.path + ".nieuw", "w") as fh:
            json.dump({"from": self.base, "to": self.moved, "error": error}, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(self.path + ".nieuw", self.path)


class Server(object):
    def __init__(self, cfg):
        u = urlsplit(cfg["url"])
        self.host, self.tls = u.hostname, u.scheme == "https"
        self.port = u.port or (443 if self.tls else 80)
        self.path = u.path.rstrip("/") + "/koppel"
        self.conn = None
        self.near = self.is_near()  # Monitoring staat in het eigen netwerk: dan zegt contact ermee niets over het internet
        self.sent, self.got, self.took = 0, 0, None  # bytes heen en terug (zonder TLS en TCP), en ms van het laatste antwoord
        self.context = trusted(cfg.get("ca")) if self.tls else None
        self.headers = {"X-Koppelcode": cfg["code"], "Content-Type": "application/octet-stream", "Accept": "application/json",
                        "User-Agent": "hod-koppelaar/" + VERSION}
        if cfg.get("pangolin_token"):
            self.headers.update({"P-Access-Token-Id": cfg.get("pangolin_id") or "", "P-Access-Token": cfg["pangolin_token"]})

    def is_near(self):
        try:
            return not self.tls or ipaddress.ip_address(self.host).is_private
        except ValueError:
            return False  # een naam

    def close(self):
        if self.conn:
            self.conn.close()
        self.conn = None

    def connect(self):
        if self.conn is None:
            if not self.tls:  # onversleuteld alleen binnen het eigen netwerk of een VPN
                private_address(self.host, self.port)
            self.conn = (http.client.HTTPSConnection(self.host, self.port, timeout=SERVER_TIMEOUT, context=self.context) if self.tls
                         else http.client.HTTPConnection(self.host, self.port, timeout=SERVER_TIMEOUT))

    def post(self, body, seconds=SERVER_TIMEOUT):
        self.connect()
        if self.conn.sock is None:
            self.conn.timeout = seconds
        begin = time.monotonic()
        try:
            self.conn.request("POST", self.path, body, self.headers)
            self.sent += len(body) + sum(len(k) + len(v) + 4 for k, v in self.headers.items())
            r = self.conn.getresponse()
            data = r.read(4 * 1024 ** 2)
            self.got += len(data) + sum(len(k) + len(v) + 4 for k, v in r.getheaders())
            self.took = round((time.monotonic() - begin) * 1000)
        except Exception:
            self.close()
            raise
        try:
            answer = loads(data)
        except ValueError:
            answer = None
        if r.status == 200 and isinstance(answer, dict) and "time" in answer:
            return answer
        self.close()
        if isinstance(answer, dict) and answer.get("error"):
            raise Failed("Monitoring: %s" % answer["error"])
        if r.status in (301, 302, 303, 307, 401, 403):
            raise Failed("doorgestuurd naar een inlogpagina (HTTP %d): Pangolin laat deze Koppelaar niet door, of Monitoring is te oud voor de Koppelaar" % r.status)
        raise Failed("Monitoring antwoordt met HTTP %d" % r.status)

    def copy(self, what, body=b""):
        """Een stuk van een kopie halen of brengen, naast de gewone berichten. -> (inhoud, controlesom)"""
        self.connect()
        try:
            self.conn.request("POST", self.path, body, dict(self.headers, **{"X-Kopie": what}))
            r = self.conn.getresponse()
            data = r.read(4 * 1024 ** 2)
        except Exception:
            self.close()
            raise
        if r.status == 200:
            return data, r.getheader("X-Controle")
        self.close()
        try:
            error = loads(data)["error"]
        except (ValueError, KeyError, TypeError):
            error = "HTTP %d" % r.status
        raise (Failed if r.status < 500 else Later)("Monitoring: %s" % error)


class Copies(threading.Thread):
    """Versleutelde kopieën van de back-ups van Monitoring bewaren. De sleutel heeft de Koppelaar niet: hij kan ze zelf niet lezen.
    Oudere kopieën gaan pas weg als er genoeg nieuwere zijn. Verdwijnt een back-up op Monitoring, dan blijft de kopie hier dus staan."""

    def __init__(self, cfg, folder, stop):
        super(Copies, self).__init__(name="back-ups", daemon=True)
        self.folder, self.server, self.stop = os.path.join(folder, "backups"), Server(cfg), stop
        self.spec, self.wake, self.brought = {}, threading.Event(), None
        self.told = None  # wat er het laatst gemeld is, en wanneer
        self.busy, self.done, self.parts, self.error, self.free, self.files = None, 0, 0, None, None, []
        self.look()

    def look(self):
        try:
            names = [f for f in os.listdir(self.folder) if COPY_FILE.match(f)]
            self.files = sorted(([f, os.path.getsize(os.path.join(self.folder, f))] for f in names), reverse=True)
        except (IOError, OSError):
            self.files = []
        self.free = shutil.disk_usage(self.folder if os.path.isdir(self.folder) else os.path.dirname(self.folder)).free

    def news(self):
        """Voor in het bericht aan Monitoring: alleen wat er veranderd is, en verder af en toe. -> (melding of None, wat er na afloop in told hoort)"""
        state = [self.files, self.busy, self.done, self.parts, self.error]
        if self.told and self.told[0] == state and time.monotonic() - self.told[1] < COPY_EVERY:
            return None, self.told
        return {"have": self.files, "free": self.free, "busy": self.busy, "done": self.done, "parts": self.parts, "error": self.error}, (state, time.monotonic())

    def order(self, spec):
        """Monitoring wil iets anders dan het tot nu toe vroeg."""
        if isinstance(spec, dict):
            self.spec = spec
            self.wake.set()

    def run(self):
        while not self.stop.is_set():
            self.wake.wait(COPY_EVERY)
            self.wake.clear()
            try:
                self.work()
                self.error = None
            except Exception as exc:
                self.error = explain(exc)[:200]
                log.warning("kopie van back-up mislukt: %s", self.error)
                self.server.close()
            self.busy = None
            try:
                self.look()
            except (IOError, OSError) as exc:
                log.warning("map met kopieën niet te lezen: %s", exc)

    def work(self):
        self.look()
        spec = self.spec
        if spec.get("wipe"):
            for f in os.listdir(self.folder) if os.path.isdir(self.folder) else ():
                os.remove(os.path.join(self.folder, f))
            log.info("kopieën van back-ups verwijderd op verzoek van Monitoring")
            return
        bring = spec.get("bring")
        if bring and bring["id"] != self.brought:
            self.bring(bring)
        if spec.get("files"):
            self.collect([f for f in spec["files"] if COPY_FILE.match(f["file"])], max(1, int(spec["keep"])))

    # ---- van Monitoring hierheen
    def newest(self, files, wanted, keep):
        """De nieuwste kopieën, van elke back-up één; bij twee liever die Monitoring nu vraagt (de ander heeft een ouder herstelwachtwoord)."""
        chosen = {}
        for f in sorted(files, key=lambda f: f not in wanted):
            chosen.setdefault(COPY_FILE.match(f).group(1), f)
        return [chosen[k] for k in sorted(chosen, reverse=True)[:keep]]

    def collect(self, wanted, keep):
        if not os.path.isdir(self.folder):
            os.makedirs(self.folder, 0o700)
        names = [w["file"] for w in wanted]
        for f in os.listdir(self.folder):  # restanten van wat niet meer gevraagd wordt
            if ".deel" in f and f.split(".deel")[0] not in names:
                os.remove(os.path.join(self.folder, f))
        have = [f for f, _ in self.files]
        target = self.newest(have + names, names, keep)
        for w in wanted:
            if w["file"] in target and w["file"] not in have:
                self.make_room(w, keep, names)
                if not self.fetch(w):
                    return
                self.look()
                self.tidy(names, keep)
        self.tidy(names, keep)

    def tidy(self, names, keep):
        stay = self.newest([f for f, _ in self.files], names, keep)
        for f, _ in self.files:
            if f not in stay:
                os.remove(os.path.join(self.folder, f))
                log.info("oude kopie van back-up verwijderd: %s", f)
        self.look()

    def make_room(self, w, keep, names):
        part = os.path.join(self.folder, w["file"] + ".deel")
        need = w["size"] - (os.path.getsize(part) if os.path.exists(part) else 0) + COPY_FREE
        while need > self.free and len(self.files) >= max(2, keep):  # de oudste gaat straks toch weg; er blijft er altijd een staan
            os.remove(os.path.join(self.folder, self.files[-1][0]))
            self.look()
        if need > self.free:
            raise Failed("te weinig ruimte voor de kopie: %d MB nodig, %d MB vrij" % (need // 1024 ** 2, self.free // 1024 ** 2))

    def fetch(self, w):
        """In stukken; na een onderbreking verder waar hij was. -> of het klaar is"""
        final = os.path.join(self.folder, w["file"])
        part, marks = final + ".deel", final + ".deel.controle"  # controle: van elk stuk de controlesom en de lengte
        known = []
        if os.path.exists(part) and os.path.exists(marks):
            with open(marks, "rb") as fh:
                data = fh.read()
            known = [struct.unpack(">32sI", data[i:i + 36]) for i in range(0, len(data) - len(data) % 36, 36)]
            while known and sum(k[1] for k in known) > os.path.getsize(part):
                known.pop()
        self.busy, self.parts = w["file"], int(w["parts"])
        with open(part, "r+b" if known else "wb") as out, open(marks, "r+b" if known else "wb") as sums:
            out.seek(sum(k[1] for k in known))
            out.truncate()
            sums.seek(36 * len(known))
            sums.truncate()
            for n in range(len(known), self.parts):
                self.done = n
                if self.stop.is_set() or w["file"] not in [x["file"] for x in self.spec.get("files") or ()]:
                    return False
                data, check = self.server.copy("haal %s %d" % (w["file"], n))
                digest = hashlib.sha256(data)
                if digest.hexdigest() != check:
                    raise Failed("een stuk van de kopie kwam beschadigd aan")
                out.write(data)
                out.flush()
                sums.write(struct.pack(">32sI", digest.digest(), len(data)))
                sums.flush()
                known.append((digest.digest(), len(data)))
                self.stop.wait(COPY_PAUSE)
            os.fsync(out.fileno())
        with open(part, "rb") as fh:  # teruglezen van de schijf
            ok = all(hashlib.sha256(fh.read(size)).digest() == digest for digest, size in known) and not fh.read(1)
        os.remove(marks)
        if not ok or os.path.getsize(part) != w["size"]:
            os.remove(part)
            raise Failed("de kopie is niet goed weggeschreven")
        os.replace(part, final)
        log.info("kopie van back-up bewaard: %s", w["file"])
        return True

    # ---- terug naar Monitoring
    def bring(self, b):
        self.busy, n = b["file"], 0  # na een onderbreking zegt het antwoord waar het verder gaat
        try:
            if not COPY_FILE.match(b["file"]):
                raise Failed("onbekend bestand")
            path = os.path.join(self.folder, b["file"])
            size = os.path.getsize(path)
            self.parts = max(1, -(-size // COPY_PART))
            with open(path, "rb") as fh:
                while n < self.parts:
                    if self.stop.is_set() or (self.spec.get("bring") or {}).get("id") != b["id"]:
                        return
                    self.done = n
                    fh.seek(n * COPY_PART)
                    data = fh.read(COPY_PART)
                    answer = loads(self.server.copy("breng %s %d%s" % (b["id"], n, " laatste" if n == self.parts - 1 else ""), data)[0])
                    if answer["next"] <= n:
                        raise Failed("Monitoring nam een stuk niet aan")
                    n = answer["next"]
            self.brought = b["id"]
        except (IOError, OSError, Failed) as exc:
            if isinstance(exc, Failed) and not isinstance(exc, Later) or getattr(exc, "filename", None):  # aan de verbinding ligt het niet: opnieuw proberen heeft geen zin
                self.brought = b["id"]
                self.server.copy("mislukt %s %d" % (b["id"], n), explain(exc)[:200].encode("utf-8"))
            raise


class Screen(threading.Thread):
    """Het dashboard van deze installatie voor Home Assistant. Er zijn twee deuren, elk een eigen Screen:
    - in Home Assistant zelf, achter de knop Webinterface en in de zijbalk (ingress). Home Assistant controleert wie er is ingelogd; alleen zijn eigen adres krijgt hier antwoord.
    - op een poort in huis, zonder inlog, voor bijvoorbeeld een scherm aan de muur. Alleen voor wie in het eigen netwerk zit.
    Wat er te zien is komt van Monitoring op /koppel/scherm: die bepaalt aan de koppelcode welke installatie het is.
    Alleen kijken, en alleen een vaste lijst adressen. Het blok in de Gira X1 doet hetzelfde (Screen.cs)."""
    SHOWN = re.compile(r"/(terugkijken|inzicht|api/(me|state|history|ticks|prices|energy|storage|inzicht(/(kort|maand|kamers|past))?))?$")
    FILES = re.compile(r"/(static/(?!beheer|login)[A-Za-z0-9_-]+(\.[A-Za-z0-9_-]+)+|favicon\.ico)$")
    PASSED = ("Content-Type", "ETag", "Last-Modified", "Cache-Control", "Content-Security-Policy", "X-Content-Type-Options", "Referrer-Policy", "X-Robots-Tag")
    EVERY, BUSY, VIEWERS, WIRES = 2, 32, 12, 3

    def __init__(self, app, cfg):
        threading.Thread.__init__(self, name="dashboard", daemon=True)
        self.app, self.at, self.source, self.address = app, (str(cfg.get("host") or "0.0.0.0"), int(cfg["port"])), cfg.get("from"), None  # source = None: de deur in huis
        self.lock, self.viewers, self.feeding, self.idle = threading.Lock(), [], False, []
        self.wires, self.busy = threading.Semaphore(self.WIRES), threading.Semaphore(self.BUSY)

    def run(self):
        told = False
        while not self.app.stop.is_set():
            try:
                server = ScreenServer(self.at, ScreenRequest)
            except (OSError, ValueError) as exc:
                if not told:
                    log.warning("het dashboard %s start niet: %s", "in Home Assistant" if self.source else "op poort %d in huis" % self.at[1], explain(exc) if self.source else "deze poort is bezet of mag niet; kies een andere bij Configuratie")
                told = True
                self.app.stop.wait(10)
                continue
            own = None if self.source else own_address()
            self.address = "http://%s:%d/" % (own, self.at[1]) if own else None  # Monitoring maakt er een link van
            log.info("het dashboard staat klaar %s", "in Home Assistant" if self.source else "op poort %d in huis" % self.at[1])
            server.screen, server.timeout = self, .5
            try:
                while not self.app.stop.is_set():
                    server.handle_request()
            finally:
                self.address = None
                server.server_close()
        for v in list(self.viewers):
            v.close()

    def fetch(self, path, extra=None):
        """-> (status, koppen, inhoud). De verbindingen met Monitoring blijven open; na een nieuw adres gaan ze mee."""
        if not self.wires.acquire(timeout=SERVER_TIMEOUT):
            raise Failed("te druk")
        try:
            while True:
                with self.lock:
                    server = self.idle.pop() if self.idle else None
                home = self.app.address.url
                if server and server.home != home:
                    server.close()
                    continue
                fresh = server is None
                if fresh:
                    server = Server(dict(self.app.cfg, url=home))
                    server.home = home
                try:
                    server.connect()
                    head = dict((k, v) for k, v in server.headers.items() if k != "Content-Type")
                    server.conn.request("GET", (server.path + "/scherm" if not self.FILES.match(path.partition("?")[0]) else server.path.rpartition("/")[0]) + path, None, dict(head, **(extra or {})))
                    r = server.conn.getresponse()
                    body = r.read(8 * 1024 ** 2)
                    out = r.status, r.headers, body
                except (OSError, http.client.HTTPException):
                    server.close()
                    if fresh:
                        raise
                    continue  # een oude verbinding kan inmiddels dicht zijn
                with self.lock:
                    self.idle.append(server)
                return out
        finally:
            self.wires.release()

    def join_in(self, viewer):
        with self.lock:
            if len(self.viewers) >= self.VIEWERS:
                return False
            self.viewers.append(viewer)
            if not self.feeding:
                self.feeding = True
                threading.Thread(target=self.feed, name="live", daemon=True).start()
        return True

    def leave(self, viewer):
        with self.lock:
            if viewer in self.viewers:
                self.viewers.remove(viewer)

    def feed(self):
        """Haalt zolang er iemand kijkt de stand op, een keer voor alle schermen samen."""
        alive = time.monotonic()
        while True:
            with self.lock:
                if not self.viewers or self.app.stop.is_set():
                    self.feeding = False
                    return
                now = list(self.viewers)
            start, state = time.monotonic(), None
            try:
                status, _, body = self.fetch("/api/state")
                state = body if status == 200 else None
            except (OSError, http.client.HTTPException, Failed):
                pass
            for v in now:
                if state is None:
                    v.close()  # de pagina meldt dan dat Monitoring weg is en probeert het zelf opnieuw
                else:
                    v.give(1, state)
                    if start - alive > 30:
                        v.give(9, b"")
            if start - alive > 30:
                alive = start
            self.app.stop.wait(max(.1, self.EVERY - (time.monotonic() - start)))


class ScreenServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads, allow_reuse_address = True, True

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)  # zonder de naam van de computer op te zoeken
        self.server_name, self.server_port = self.server_address[:2]

    def verify_request(self, request, address):
        if self.screen.source:
            return address[0] == self.screen.source
        return ipaddress.ip_address(address[0]).is_private  # doorgezet vanaf internet: geen antwoord

    def process_request(self, request, address):
        if self.screen.busy.acquire(False):
            socketserver.ThreadingMixIn.process_request(self, request, address)
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, address):
        try:
            socketserver.ThreadingMixIn.process_request_thread(self, request, address)
        finally:
            self.screen.busy.release()

    def handle_error(self, request, address):
        log.debug("dashboard: %s", explain(sys.exc_info()[1]))


class ScreenRequest(http.server.BaseHTTPRequestHandler):
    """Een verzoek van Home Assistant voor het dashboard."""
    protocol_version, timeout = "HTTP/1.1", 20

    def log_message(self, *args):
        pass

    def version_string(self):
        return "Koppelaar"

    def do_GET(self):
        self.close_connection = True
        screen, path = self.server.screen, self.path.partition("?")[0]
        base = self.headers.get("X-Ingress-Path") or "" if screen.source else ""
        if not re.match(r"(/api/hassio_ingress/[A-Za-z0-9_-]{1,200})?$", base) or not re.match(r"/[!-~]*$", self.path):
            return self.answer(400, "text/plain", "Onbekend verzoek")
        if not screen.source and not self.near(self.headers.get("Host") or ""):
            return self.answer(403, "text/plain", "Open dit dashboard met het IP-adres van Home Assistant")
        if path == "/ws":
            return self.watch()
        api, is_file = path.startswith("/api/"), bool(screen.FILES.match(path))
        if not is_file and not screen.SHOWN.match(path):
            return self.answer(404, "text/plain", "Niet gevonden")
        extra = dict((k, self.headers[k]) for k in ("If-None-Match", "If-Modified-Since") if self.headers.get(k))
        try:
            status, headers, body = screen.fetch(self.path, extra)
            problem = self.refused(status, headers, body, path)
        except (OSError, http.client.HTTPException, Failed) as exc:
            problem = "Geen verbinding met Monitoring: %s" % explain(exc)
        if problem:
            if api:
                return self.answer(502, "application/json", json.dumps({"error": problem}))
            return self.answer(502, "text/plain", "") if is_file else self.answer(503, "text/html", self.sorry(problem))
        kind = (headers.get("Content-Type") or "").partition(";")[0]
        if base and status == 200 and kind in ("text/html", "text/css", "text/javascript", "application/javascript"):
            body = re.sub(br"([\"'(])/static/", lambda m: m.group(1) + base.encode("ascii") + b"/static/", body)  # Home Assistant zet alles achter zijn eigen adres
        self.send_response(status)
        for k in screen.PASSED:
            if headers.get(k):
                self.send_header(k, headers[k])
        if 300 <= status < 400 and status != 304:
            self.send_header("Location", base + headers["Location"][headers["Location"].index("/koppel/scherm") + len("/koppel/scherm"):])
        self.finish_with(body)

    @staticmethod
    def near(host):
        """Alleen via een adres dat bij het eigen netwerk hoort. Anders kan een website zijn eigen naam hierheen laten wijzen (DNS rebinding) en zo meelezen in de browser van iemand in huis."""
        name = re.sub(r":\d+$", "", host).lower()
        try:
            return bool(ipaddress.ip_address(name))
        except ValueError:
            return bool(re.match(r"[a-z0-9-]+(\.(local|lan|home|internal|localdomain|fritz\.box|home\.arpa))?$", name))

    @staticmethod
    def refused(status, headers, body, path):
        """Waarom dit antwoord niet van het dashboard komt, of None."""
        if status == 401:
            return "Monitoring herkent de koppelcode niet meer."
        if 300 <= status < 400 and status != 304:
            return None if re.match(r"(/[^/]+)*/koppel/scherm/", headers.get("Location") or "") else "Monitoring geeft het dashboard niet door."
        if status >= 500 or status == 403 and (not path.startswith("/api/") or path == "/api/me"):
            try:
                return str(loads(body)["error"])
            except (ValueError, KeyError, TypeError):
                return "Monitoring antwoordt met HTTP %d." % status
        return None

    @staticmethod
    def sorry(problem):
        more = "</p><p>De metingen gaan gewoon door en worden later verstuurd." if problem.startswith("Geen verbinding") else ""
        return ("<!DOCTYPE html><html lang=\"nl\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width, initial-scale=1\"><meta http-equiv=\"refresh\" content=\"10\"><title>Monitoring</title>"
                "<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#0b0d12;color:#e8eaf0;font:16px/1.5 system-ui,Segoe UI,Roboto,sans-serif}main{max-width:30rem;padding:1.5rem}"
                "h1{font-size:1.4rem;margin:0 0 .5rem}p{margin:.5rem 0;color:#a7adbb}</style></head><body><main><h1>Dashboard nu niet beschikbaar</h1><p>" + html.escape(problem) + more +
                "</p><p>Deze pagina probeert het elke 10 seconden opnieuw.</p></main></body></html>")

    def answer(self, status, kind, text):
        self.send_response(status)
        for k, v in (("Content-Type", kind + "; charset=utf-8"), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"), ("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'")):
            self.send_header(k, v)
        self.finish_with(text.encode("utf-8"))

    def finish_with(self, body):
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    # ---- live
    def watch(self):
        key = self.headers.get("Sec-WebSocket-Key")
        if not key or (self.headers.get("Upgrade") or "").lower() != "websocket":
            return self.answer(400, "text/plain", "WebSocket verwacht")
        if not self.server.screen.source and self.headers.get("Origin") and self.headers["Origin"].lower() != "http://" + self.headers["Host"].lower():
            return self.answer(403, "text/plain", "Verzoek vanaf een andere site geweigerd")
        self.sending, self.connection_open = threading.Lock(), True
        self.connection.settimeout(75)  # elke 30 s een levensteken
        self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n" %
                          base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("latin-1")).digest()).decode("ascii")).encode("ascii"))
        self.wfile.flush()
        if not self.server.screen.join_in(self):
            return None
        try:
            while True:  # wat de browser stuurt: alleen antwoord op een levensteken en het afscheid tellen
                head = bytearray(self.rfile.read(2))
                if len(head) < 2 or not head[1] & 128 or head[1] & 127 > 125:
                    return None
                mask, size = bytearray(self.rfile.read(4)), head[1] & 127
                data = bytes(bytearray(b ^ mask[i & 3] for i, b in enumerate(bytearray(self.rfile.read(size)))))
                if head[0] & 15 == 8:
                    self.give(8, data)
                    return None
                if head[0] & 15 == 9:
                    self.give(10, data)
        except (OSError, IndexError):
            return None
        finally:
            self.server.screen.leave(self)

    def give(self, kind, data):
        size = len(data)
        head = struct.pack(">BB", 128 | kind, size) if size < 126 else struct.pack(">BBH", 128 | kind, 126, size) if size < 65536 else struct.pack(">BBQ", 128 | kind, 127, size)
        try:
            with self.sending:
                self.connection.sendall(head + data)
        except OSError:
            self.close()

    def close(self):
        try:
            self.connection.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass


class App(object):
    def __init__(self, cfg, folder, status_path, direct=False):
        self.address = Address(cfg["url"], folder)
        cfg = dict(cfg, url=self.address.url)
        self.cfg, self.status_path, self.folder = cfg, status_path, folder
        self.programs, self.direct, self.command = Programs(folder), direct, None
        self.web = None  # pagina of bestand dat Monitoring via deze Koppelaar ophaalt
        self.scanning, self.found = None, None  # zoekopdracht van Monitoring, en wat er gevonden is
        self.knx_done, self.fast = [], False    # uitslag van wat Monitoring op de KNX-bus liet zetten; fast = er kijkt iemand mee
        self.question, self.reply = None, None  # verzoek van Monitoring aan een batterij, en het antwoord dat nog weg moet
        self.cache = Cache(folder, int(cfg.get("max_mb", 500)) * 1024 ** 2)
        self.clock, self.box, self.server = Clock(self.cache), Box(), Server(cfg)
        self.offline, self.offline_every = True, OFFLINE_EVERY  # tot het eerste contact
        self.error, self.contact, self.tries, self.n = None, None, 0, 0
        self.readers, self.knx, self.config, self.stop = [], None, None, threading.Event()
        self.started, self.lock, self.broken = int(time.time()), threading.RLock(), False
        self.done_command = self.cache.get("command")
        self.begun = self.back_at = time.monotonic()  # back_at = wanneer het eerdere adres voor het laatst geprobeerd is
        self.checks, self.machine = Checks(self), None  # machine = wat voor computer dit is, een keer per dag
        self.linked, self.stats = None, Stats(self)  # linked = wat er het laatst over de verbinding gemeld is
        self.copies = Copies(cfg, folder, self.stop)
        self.remotes, self.told_machine = [], None  # webpagina's van apparaten die nu op afstand open staan
        self.hurry, self.line = threading.Event(), Line(self)  # hurry = Monitoring wil meteen een bericht
        self.screens = [Screen(self, d) for d in (cfg.get("scherm"), {"port": cfg["poort"]} if cfg.get("poort") else None) if d]  # dashboard in Home Assistant, en op een poort in huis
        self.sender = threading.Thread(target=self.send_forever, name="versturen", daemon=True)

    # ---- instellingen van Monitoring
    def apply(self, config):
        if self.config and self.config["version"] == config["version"]:
            return
        for r in self.readers:
            r.halt.set()
        for r in self.readers:  # een omvormer laat maar één verbinding tegelijk toe
            r.join(10)
        self.config, self.offline_every = config, float(config.get("offline_every") or OFFLINE_EVERY)
        self.readers = [Reader(d, self) for d in config["devices"]]
        for r in self.readers:
            r.start()
        knx = config.get("knx")
        same = lambda a, b: a and b and dict(a, log=0, write=0) == dict(b, log=0, write=0)
        if self.knx and same(self.knx.cfg, knx):  # alleen loggen of sturen aan of uit
            self.knx.cfg = knx
        elif (self.knx.cfg if self.knx else None) != knx:  # een KNX-interface heeft maar een paar plekken: niet zomaar opnieuw verbinden
            if self.knx:
                self.knx.halt.set()
                self.knx.join(5)
            self.knx = Knx(knx, self) if knx else None
            if self.knx:
                self.knx.start()
        log.info("%d apparaten: %s", len(self.readers), ", ".join(d["name"] for d in config["devices"]) or "nog geen")

    # ---- pakketjes
    def make_chunk(self):
        with self.lock:
            records = self.box.take()
            if not records:
                return None
            self.n += 1
            return {"run": self.clock.run, "n": self.n, "first": min(r["t"] for r in records), "last": max(r["t"] for r in records),
                    "records": len(records), "data": zlib.compress(dumps(records), 9)}

    def store_pending(self):
        while True:
            with self.lock:  # tot het op schijf staat mag een nieuwer pakketje niet weg
                chunk = self.make_chunk()
                if not chunk:
                    return
                self.cache.put(chunk)

    def exchange(self, chunks, left):
        head = {"cache": self.cache.id, "config": self.config["version"] if self.config else None, "left": left,
                "chunks": [{"run": c["run"], "n": c["n"], "shift": round(self.shift_of(c["run"]), 2), "size": len(c["data"])} for c in chunks],
                "version": VERSION, "host": socket.gethostname(), "python": "%d.%d.%d" % sys.version_info[:3], "started": self.started,
                "command": self.done_command, "can_reboot": os.path.exists(REBOOT_UNIT), "update_error": self.programs.state.get("error"),
                "cached_bytes": self.cache.bytes, "max_bytes": self.cache.max_bytes, "lost": self.cache.lost, "can_scan": True, "can_knx": True, "can_log": True, "can_web": True, "can_ping": True, "can_backup": True, "can_call": True, "can_seen": True, "can_pages": True, "can_remote": self.cfg.get("op_afstand") is not False, "copies": self.copies.spec.get("version"), "can_move": True, "can_blocks": True, "can_logger": True, "can_rscp": True, "screen": next((x.address for x in self.screens if x.address), None), "move_error": self.address.error, "knx_done": list(self.knx_done)}
        found = self.found
        if found:
            head["scan"] = found
        computer = self.machine
        if computer and (self.offline or self.told_machine is not computer):
            head["machine"] = computer
        news, told = self.copies.news()
        if news:
            head["backup"] = news
        part = self.web.part() if self.web else None
        if part:
            head["web"] = part
        reply = head["reply"] = self.reply
        sent = self.clock.now()
        answer = self.server.post(dumps(head) + b"\n" + b"".join(c["data"] for c in chunks))
        self.copies.told = told
        self.contact = time.monotonic()  # alleen hier: het telt pas als Monitoring echt antwoordde
        self.told_machine = computer
        received = self.clock.now()
        if not chunks or received - sent < 5:  # na veel rekenwerk zegt de tijd in het antwoord minder
            self.clock.server_time(answer["time"], received if chunks else sent, received)
        if answer.get("config"):
            self.cache.set("config", answer["config"])
            self.apply(answer["config"])
        self.command, self.question = answer.get("command"), answer.get("question")
        if self.reply is reply:
            self.reply = None
        if self.found is found:
            self.found = None
        del self.knx_done[:len(head["knx_done"])]
        self.fast = bool(answer.get("fast"))
        if answer.get("line"):
            self.line.on.set()
        else:
            self.line.on.clear()
        for o in answer.get("knx") or ():
            if self.knx:
                self.knx.order(o)
            else:
                self.knx_done.append({"id": o["id"], "e": "KNX staat uit"})
        self.fetch_web(answer.get("web"))
        self.copies.order(answer.get("backup"))
        if answer.get("scan"):
            self.start_scan(answer["scan"])
        if self.direct and self.programs.on_trial():
            log.info("nieuwe versie %s werkt", VERSION)
            try:
                self.programs.confirm()
            except OSError as exc:  # geen reden om de verbinding af te keuren; volgende bericht weer
                log.error("versie bevestigen mislukt: %s", exc)
        return answer

    # ---- opdrachten van Monitoring
    def obey(self, command):
        """Bijwerken of herstarten. Eerst onthouden dat de opdracht gezien is: na de herstart komt hij niet nog eens."""
        if not isinstance(command, dict) or command.get("id") == self.done_command:
            return
        self.done_command = command.get("id")
        self.cache.set("command", self.done_command)
        what = command.get("do")
        if what == "update":
            try:
                log.info("nieuwe versie %s klaargezet", self.programs.install(command["files"]))
            except Exception as exc:
                log.error("bijwerken mislukt: %s", explain(exc))
                self.programs.save(error=explain(exc)[:200])
                return
        elif what == "move":
            try:
                if not self.move(command.get("url")):
                    return
            except Exception as exc:
                self.address.error = explain(exc)[:200]
                log.error("ander adres lukt niet: %s", self.address.error)
                return
            log.info("voortaan via %s", self.address.url)
        elif what == "reboot" and os.path.exists(REBOOT_UNIT):
            log.info("Koppelaar herstarten op verzoek van Monitoring")
            with open(os.path.join(self.folder, "herstart-kastje"), "w"):
                pass
        elif what != "restart":
            return
        log.info("herstart op verzoek van Monitoring")
        self.stop.set()

    def swap(self, url, error=None):
        """Pas naar een ander adres als Monitoring daar op een gewoon bericht antwoordt. Daarna opnieuw starten, zodat alles het nieuwe adres gebruikt."""
        old, self.server = self.server, Server(dict(self.cfg, url=url))
        try:
            self.exchange([], self.cache.count)
            self.address.save(url, error)
        except Exception:
            self.server.close()
            self.server = old
            raise
        old.close()

    def move(self, url):
        """-> of er iets veranderd is"""
        self.address.error = None
        if url == self.address.url:
            return False
        if url != self.address.base and not movable(self.address.base, url):
            raise Failed("dit adres mag niet. Het moet met https beginnen en bij hetzelfde domein horen als %s" % self.address.base)
        self.swap(url)
        return True

    def move_back(self):
        """Werkt het nieuwe adres al een tijd niet, en het adres uit de instellingen wel, dan daarheen terug. Is het internet weg, dan doen ze het allebei niet."""
        if not self.address.moved or time.monotonic() - self.back_at < MOVE_BACK or time.monotonic() - (self.contact or self.begun) < MOVE_BACK:
            return
        self.back_at, url = time.monotonic(), self.address.url
        try:
            self.swap(self.address.base, "%s gaf geen antwoord meer; terug naar %s" % (url, self.address.base))
        except Exception as exc:
            log.debug("ook het eerdere adres antwoordt niet: %s", explain(exc))
            return
        log.warning("%s", self.address.error)
        self.stop.set()

    def open_remote(self, q):
        """Monitoring wil de webpagina van een apparaat laten zien. Uit te zetten met "op_afstand": false in de instellingen van de Koppelaar."""
        if self.cfg.get("op_afstand") is False:
            raise Failed("op afstand openen is op deze Koppelaar uitgezet")
        self.remotes = [r for r in self.remotes if r.is_alive()]
        if len(self.remotes) >= REMOTE_COUNT:
            raise Failed("er zijn al %d apparaten op afstand geopend" % REMOTE_COUNT)
        r = Remote(self, q)
        r.connect()
        self.remotes.append(r)
        r.start()
        return {"status": 200}

    def answer_question(self, q):
        try:
            self.reply = dict(ask_battery(q), id=q["id"])
        except Exception as exc:
            self.reply = {"id": q.get("id"), "error": explain(exc)[:200]}

    def fetch_web(self, q):
        """Hetzelfde verzoek komt terug, met wat er al binnen is, tot Monitoring alles heeft. Zonder verzoek is het klaar of afgebroken."""
        if self.web and (not q or q["id"] != self.web.id):
            self.web.halt.set()
            self.web = None
        if q and not self.web:
            if q.get("got"):  # hiervoor begonnen, maar deze Koppelaar is tussendoor herstart
                return
            self.web = Web(q, lambda: bool(self.knx and self.knx.busy()))
            self.web.start()
        elif q:
            self.web.got(int(q.get("got") or 0))

    def start_scan(self, q):
        """In een eigen thread, zodat meten en versturen gewoon doorgaan. Hetzelfde verzoek komt terug tot het antwoord binnen is."""
        if self.scanning == q["id"]:
            return
        self.scanning = q["id"]
        busy = set()
        for d in (self.config or {}).get("devices", ()):
            for r in d["requests"]:
                if "modbus" in r:
                    try:
                        busy.add((private_address(r["host"], r["port"]), int(r["port"])))
                    except (OSError, Failed):
                        pass

        def work():
            try:
                out = scan(q, busy, self.stop)
            except Exception as exc:
                out = {"error": explain(exc)[:200]}
            self.found = dict(out, id=q["id"])
        threading.Thread(target=work, name="zoeken", daemon=True).start()

    def shift_of(self, run):
        return self.clock.shift if run == self.clock.run else self.cache.shift(run)

    def send_once(self):
        """-> of er meteen nog meer weg moet"""
        if self.offline:
            self.exchange([], self.cache.count)  # eerst de tijd en de instellingen; daarna pas metingen
        rows = self.cache.batch()
        if rows:
            answer = self.exchange(rows, self.cache.count - len(rows))
            self.cache.done(answer["run"], answer["n"])
            if (answer["run"], answer["n"]) < (rows[-1]["run"], rows[-1]["n"]):
                raise Failed("Monitoring heeft niet alles verwerkt")
            return True
        asked = self.hurry.is_set()
        self.hurry.clear()
        with self.lock:
            if self.cache.count:  # net op schijf gezet: dat gaat eerst
                return True
            chunk = self.make_chunk()
        try:
            if chunk or self.reply or self.found or self.knx_done or asked or self.fast and not self.line.on.is_set() or self.web or not self.contact or time.monotonic() - self.contact >= HEARTBEAT:
                answer = self.exchange([chunk] if chunk else [], 0)
                if chunk and (answer["run"], answer["n"]) < (chunk["run"], chunk["n"]):
                    raise Failed("Monitoring heeft niet alles verwerkt")
        except BaseException:
            if chunk:
                self.cache.put(chunk)
            raise
        return self.box.full()

    def note_link(self, ok, error=None):
        """Verbinding weg of terug: gaat als meting mee, zodat Monitoring later ook ziet wat er tijdens de storing gebeurde."""
        if ok == self.linked:
            return
        self.linked = ok
        record = {"t": round(self.clock.now(), 1), "link": ok}
        if not ok:
            record.update(e=error[:200], ago=None if self.contact is None else round(time.monotonic() - self.contact, 1))
        self.box.add(record)

    def send_forever(self):
        while not self.stop.is_set():
            wait = SEND_EVERY
            try:
                more = self.send_once()
                if self.offline or self.error:
                    log.info("verbonden met Monitoring%s", ", %d pakketjes na te sturen" % self.cache.count if self.cache.count else "")
                self.offline, self.error, self.tries = False, None, 0
                self.note_link(True)
                wait = 0 if self.web and self.web.part() else 0.05 if more else 0.1 if self.web or self.knx and (self.knx.todo or self.knx.current) else FAST_EVERY if self.fast else SEND_EVERY
                question, self.question = self.question, None
                if question:
                    self.answer_question(question)
                    wait = 0.05  # iemand staat bij de batterij te wachten
                command, self.command = self.command, None
                if command:
                    self.obey(command)
            except Exception as exc:
                self.check_storage(exc)
                error = explain(exc)
                if error != self.error:
                    log.warning("geen verbinding met Monitoring (%s); metingen worden hier bewaard", error)
                self.error, self.offline = error, True
                self.note_link(False, error)
                self.checks.soon.set()
                self.server.close()
                wait = RETRY[min(self.tries, len(RETRY) - 1)]
                self.tries += 1
                self.move_back()
            if self.offline:
                self.stop.wait(wait)
            else:
                self.hurry.wait(wait)

    def look_machine(self):
        while True:
            try:
                self.machine = machine(self.stats.text)
            except Exception:
                log.exception("de machine nakijken mislukt")
            if self.stop.wait(MACHINE_EVERY):
                return

    def check_storage(self, exc):
        """Opslag beschadigd tijdens het draaien: stoppen. systemd start opnieuw, en dan begint hij met een schone opslag."""
        if isinstance(exc, sqlite3.DatabaseError) and not isinstance(exc, sqlite3.OperationalError):
            log.error("opslag beschadigd (%s); herstart", exc)
            self.broken = True
            self.stop.set()

    # ---- hoofdlus
    def write_status(self):
        if not self.status_path:
            return
        out = {"versie": VERSION, "adres": self.address.url, "tijd": time.time(), "verbonden": not self.offline, "contact": None if self.contact is None else time.monotonic() - self.contact, "fout": self.error, "pakketjes": self.cache.count, "bytes": self.cache.bytes,
               "max_bytes": self.cache.max_bytes, "oudste": self.cache.oldest(), "vervallen": self.cache.lost, "kopieen": [f for f, _ in self.copies.files], "kopieen_bytes": sum(n for _, n in self.copies.files),
               "apparaten": [{"naam": r.name, "ok": r.ok} for r in self.readers + ([self.knx] if self.knx else [])]}
        try:
            with open(self.status_path + ".nieuw", "w") as fh:
                json.dump(out, fh)
            os.replace(self.status_path + ".nieuw", self.status_path)
        except OSError as exc:
            log.debug("status schrijven mislukt: %s", exc)

    def run(self):
        self.box.add({"t": round(self.clock.now(), 1), "start": VERSION, "uptime": self.stats.uptime()})
        config = self.cache.get("config")
        if config:  # zonder internet meteen verder met de laatst bekende apparaten
            self.apply(config)
        self.sender.start()
        self.line.start()
        for screen in self.screens:
            screen.start()
        self.copies.start()
        self.checks.start()
        threading.Thread(target=self.look_machine, name="machine", daemon=True).start()
        beat, begin = 0, time.monotonic()
        measured = begin
        while not self.stop.wait(1):
            try:
                self.clock.check()
                if self.direct and time.monotonic() - begin > PROBATION and self.programs.on_trial():
                    self.programs.give_up("kreeg geen contact met Monitoring")
                    self.stop.set()
                # zolang er iets op schijf staat gaat nieuw erachteraan, zodat alles op volgorde blijft
                if (self.offline or self.cache.count) and (self.box.age(self.clock.now()) >= STORE_EVERY or self.box.full()):
                    self.store_pending()
                if time.monotonic() - measured >= (STATS_OFFLINE if self.offline else STATS_EVERY):
                    measured = time.monotonic()
                    self.box.add({"t": round(self.clock.now(), 1), "stats": self.stats.read()})
                beat += 1
                if beat % 5 == 1:
                    self.write_status()
            except Exception as exc:
                log.exception("onverwachte fout")
                self.check_storage(exc)
        log.info("stoppen")
        for r in list(self.readers) + ([self.knx] if self.knx else []):
            r.halt.set()
        if self.knx:
            self.knx.join(3)  # afmelden bij de interface
        self.sender.join(SERVER_TIMEOUT + 5)
        if self.broken:
            raise SystemExit(1)
        self.store_pending()
        self.cache.close()


# ---------------------------------------------------------------------- opdrachten
def read_config(path):
    try:
        with open(path) as fh:
            cfg = json.load(fh)
    except (IOError, OSError) as exc:
        raise SystemExit("Kan %s niet lezen (%s). Eerst instellen: hod_koppelaar.py instellen" % (path, exc.strerror))
    except ValueError:
        raise SystemExit("%s is geen geldige JSON" % path)
    if not cfg.get("url") or not cfg.get("code"):
        raise SystemExit("In %s ontbreekt url of code" % path)
    return cfg


def setup(path):
    """Vraagt de gegevens; de geheimen komen zo niet in de lijst met processen of de geschiedenis van de shell."""
    old = {}
    if os.path.exists(path):
        with open(path) as fh:
            old = json.load(fh)
    url = input("Adres van Monitoring [%s]: " % old.get("url", "https://monitoring.hod-it.nl")).strip() or old.get("url", "https://monitoring.hod-it.nl")
    new = dict(old, url=url.rstrip("/"))
    for key, label in (("code", "Koppelcode"), ("pangolin_id", "Pangolin: token-ID (leeg = niet gebruiken)"), ("pangolin_token", "Pangolin: access token")):
        if key == "pangolin_token" and not new.get("pangolin_id"):
            continue
        value = getpass.getpass("%s%s: " % (label, " [ingesteld, leeg = behouden]" if old.get(key) else "")).strip()
        if value:
            new[key] = value
    if not new.get("code"):
        raise SystemExit("Zonder koppelcode gaat het niet. Maak er een in het beheer, onder Systemen.")
    fd = os.open(path + ".nieuw", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(new, fh, indent=2)
    if os.path.exists(path) and hasattr(os, "chown"):  # de service moet het bestand kunnen lezen
        st = os.stat(path)
        os.chown(path + ".nieuw", st.st_uid, st.st_gid)
        os.chmod(path + ".nieuw", st.st_mode & 0o777)
    os.replace(path + ".nieuw", path)
    print("Opgeslagen in %s" % path)


def show_status(path):
    try:
        with open(path) as fh:
            s = json.load(fh)
    except (IOError, OSError, ValueError):
        raise SystemExit("Geen status gevonden; draait de service? (systemctl status hod-koppelaar)")
    if time.time() - s["tijd"] > 30:
        print("LET OP: deze status is %d s oud" % (time.time() - s["tijd"]))
    print("Versie:     %s" % s.get("versie", VERSION))
    if s.get("adres"):
        print("Adres:      %s" % s["adres"])
    print("Monitoring: %s" % ("verbonden, laatste antwoord %d s geleden" % s["contact"] if s["verbonden"] and s["contact"] is not None else "GEEN VERBINDING (%s)" % (s["fout"] or "nog niet geprobeerd")))
    print("Opslag:     %d pakketjes, %.1f van %.0f MB%s" % (s["pakketjes"], s["bytes"] / 1048576.0, s["max_bytes"] / 1048576.0,
          time.strftime(", vanaf %d-%m %H:%M", time.localtime(s["oudste"])) if s["oudste"] else ""))
    if s.get("kopieen"):
        print("Back-ups:   %d versleutelde kopieën, %.0f MB, in %s" % (len(s["kopieen"]), s["kopieen_bytes"] / 1048576.0, os.path.join(DATA, "backups")))
    if s["vervallen"]:
        print("Vervallen:  %d metingen (opslag was vol)" % s["vervallen"])
    for a in s["apparaten"]:
        print("  %-24s %s" % (a["naam"], {True: "ok", False: "geen antwoord"}.get(a["ok"], "nog niet uitgelezen")))


def main():
    p = argparse.ArgumentParser(description="Koppelaar " + VERSION)
    p.add_argument("command", choices=("run", "instellen", "status", "versie"))
    p.add_argument("--direct", action="store_true", help=argparse.SUPPRESS)  # al gekozen door het geïnstalleerde bestand
    p.add_argument("--config", default=CONFIG)
    p.add_argument("--data", default=DATA)
    p.add_argument("--status", default=STATUS)
    args = p.parse_args()
    if args.command == "instellen":
        return setup(args.config)
    if args.command == "status":
        return show_status(args.status)
    if args.command == "versie":
        return print(VERSION)
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(levelname)-7s %(message)s")
    if not args.direct:
        try:
            chosen = Programs(args.data).choose()
        except (IOError, OSError) as exc:  # bijv. schijf vol: dan het geïnstalleerde bestand
            log.error("versie kiezen mislukt: %s", exc)
            chosen = None
        if chosen:
            os.execv(sys.executable, [sys.executable, chosen] + sys.argv[1:] + ["--direct"])
    try:
        app = App(read_config(args.config), args.data, args.status, args.direct)
    except Failed as exc:
        raise SystemExit(str(exc))
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: app.stop.set())
    log.info("Koppelaar %s, Python %d.%d, %d pakketjes in de opslag", VERSION, sys.version_info[0], sys.version_info[1], app.cache.count)
    app.run()


if __name__ == "__main__":
    main()
