#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Pont RSS navigateur pour flux protégés par antibot (type DataDome).

Récupère les flux RSS avec un vrai Chromium headless (le défi antibot est
résolu par le moteur du navigateur), puis re-sert les XML en HTTP local
pour que FreshRSS puisse s'y abonner. FreshRSS ne parle plus jamais aux
sites bloquants.

Configuration :
  - FEEDS : liste de flux "nom=url", séparés par ";" ou saut de ligne.
    Ex. FEEDS="usine-digitale=https://www.usine-digitale.fr/arc/outboundfeeds/rss/;autre=https://…/rss"
    Si FEEDS est vide, repli sur FEED_URL + FEED_FILE (mode historique).
  - FEED_BLOCKLIST : noms ou URLs à ne jamais récupérer ni servir,
    séparés par ";", "," ou saut de ligne.
  - TOKEN : secret obligatoire protégeant les URLs servies (jamais logué).
"""

import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright

TOKEN = os.environ.get("TOKEN", "")
INTERVAL = int(os.environ.get("INTERVAL", "1800"))
PORT = int(os.environ.get("PORT", "8080"))
MAX_ATTEMPTS = int(os.environ.get("MAX_ATTEMPTS", "5"))
UA = os.environ.get(
    "USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36",
)
DEFAULT_FEED_URL = os.environ.get(
    "FEED_URL", "https://www.usine-digitale.fr/arc/outboundfeeds/rss/"
)
DEFAULT_FEED_FILE = os.environ.get("FEED_FILE", "usine-digitale.xml")

NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def log(msg: str) -> None:
    print(time.strftime("[%Y-%m-%d %H:%M:%S] ") + msg, flush=True)


def parse_list(raw: str) -> list:
    """Découpe une liste séparée par ';', ',' ou saut de ligne."""
    return [item.strip() for item in re.split(r"[;,\n]", raw or "") if item.strip()]


def parse_feeds() -> dict:
    """Construit {nom: url} à partir de FEEDS (ou du repli FEED_URL/FEED_FILE)."""
    raw = os.environ.get("FEEDS", "").strip()
    feeds = {}
    if raw:
        for entry in parse_list(raw.replace("\n", ";")):
            if "=" not in entry:
                log(f"Entrée FEEDS ignorée (format nom=url attendu) : {entry!r}")
                continue
            name, url = entry.split("=", 1)
            name, url = name.strip(), url.strip()
            if not NAME_RE.match(name):
                log(f"Nom de flux invalide ignoré : {name!r}")
                continue
            feeds[name] = url
    else:
        feeds[DEFAULT_FEED_FILE] = DEFAULT_FEED_URL
    return feeds


def apply_blocklist(feeds: dict) -> dict:
    """Retire de la liste les flux dont le nom ou l'URL est bloqué."""
    blocked = set(parse_list(os.environ.get("FEED_BLOCKLIST", "")))
    allowed = {}
    for name, url in feeds.items():
        if name in blocked or url in blocked:
            log(f"Flux bloqué par FEED_BLOCKLIST, non récupéré ni servi : {name}")
            continue
        allowed[name] = url
    return allowed


def check_token() -> None:
    """Refuse de démarrer avec un token absent, par défaut ou trop court."""
    if not TOKEN or TOKEN == "CHANGE-MOI" or len(TOKEN) < 16:
        log("ERREUR : TOKEN invalide. Définir un token aléatoire d'au moins 16 caractères "
            "(ex. openssl rand -hex 24) dans .env. Arrêt.")
        sys.exit(1)


FEEDS = apply_blocklist(parse_feeds())

state = {
    name: {
        "url": url,
        "xml": None,        # dernier XML valide (bytes)
        "last_success": 0,  # epoch de la dernière récupération réussie
        "last_attempt": 0,  # epoch de la dernière tentative
        "last_error": None, # dernière erreur rencontrée
        "fetches_ok": 0,    # nombre total de récupérations réussies
    }
    for name, url in FEEDS.items()
}
lock = threading.Lock()


def is_feed(data: bytes) -> bool:
    head = data[:4096].lstrip().lower()
    return b"<rss" in head or b"<feed" in head


def fetch_once(name: str) -> bool:
    """Une passe de récupération pour un flux. Renvoie True si le flux a été rafraîchi."""
    url = FEEDS[name]
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        try:
            ctx = browser.new_context(
                user_agent=UA,
                locale="fr-FR",
                viewport={"width": 1366, "height": 900},
            )
            # Le site n'aime pas les navigateurs pilotés : on masque le flag webdriver.
            ctx.add_init_script(
                "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
            )
            # On ne charge pas images / vidéos / polices : plus rapide, moins de surface antibot.
            ctx.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in ("image", "font", "media")
                else route.continue_(),
            )
            page = ctx.new_page()
            last_error = "aucune tentative"
            for attempt in range(1, MAX_ATTEMPTS + 1):
                try:
                    resp = page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    if resp is None:
                        last_error = "pas de réponse (redirection bizarre ?)"
                    elif resp.status == 200:
                        body = resp.body()
                        if is_feed(body):
                            with lock:
                                state[name]["xml"] = body
                                state[name]["last_success"] = time.time()
                                state[name]["last_attempt"] = time.time()
                                state[name]["last_error"] = None
                                state[name]["fetches_ok"] += 1
                            log(f"[{name}] Flux récupéré : {len(body)} octets (tentative {attempt})")
                            return True
                        last_error = f"HTTP 200 mais pas un flux ({len(body)} octets)"
                    else:
                        last_error = f"HTTP {resp.status}"
                except Exception as e:  # noqa: BLE001
                    last_error = f"{type(e).__name__}: {e}"
                # Le défi antibot exécute du JS qui pose un cookie puis recharge la page.
                # On garde le contexte (cookies conservés) et on laisse le défi finir.
                log(f"[{name}] Tentative {attempt}/{MAX_ATTEMPTS} échouée ({last_error}), on attend…")
                try:
                    page.wait_for_timeout(4000 * attempt)
                except Exception:
                    time.sleep(4 * attempt)
            with lock:
                state[name]["last_attempt"] = time.time()
                state[name]["last_error"] = last_error
            return False
        finally:
            browser.close()


def fetcher_loop() -> None:
    while True:
        for name in FEEDS:
            try:
                fetch_once(name)
            except Exception as e:  # noqa: BLE001
                log(f"[{name}] Erreur inattendue du récupérateur : {e}")
        time.sleep(INTERVAL)


def status_snapshot() -> dict:
    with lock:
        feeds = {}
        for name, st in state.items():
            feeds[name] = {
                "url": st["url"],
                "xml_bytes": len(st["xml"]) if st["xml"] else 0,
                "last_success": st["last_success"] or None,
                "last_attempt": st["last_attempt"] or None,
                "last_error": st["last_error"],
                "fetches_ok": st["fetches_ok"],
                "cache_age_seconds": (
                    round(time.time() - st["last_success"]) if st["last_success"] else None
                ),
            }
    return {
        "feeds": feeds,
        "interval_seconds": INTERVAL,
        "blocked_feeds": parse_list(os.environ.get("FEED_BLOCKLIST", "")),
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "rss-bridge/1.0"

    def _send(self, code: int, content_type: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0].rstrip("/")
        parts = [p for p in path.split("/") if p]
        # Seuls /{TOKEN}/status et /{TOKEN}/{nom-de-flux} existent ; 404 partout ailleurs.
        if len(parts) == 2 and parts[0] == TOKEN:
            name = parts[1]
            if name == "status":
                self._send(200, "application/json; charset=utf-8",
                           json.dumps(status_snapshot()).encode())
            elif name in FEEDS:  # FEEDS ne contient déjà que les flux non bloqués
                with lock:
                    xml = state[name]["xml"]
                    last_error = state[name]["last_error"]
                if xml:
                    self._send(200, "application/rss+xml; charset=utf-8", xml)
                else:
                    self._send(
                        503,
                        "text/plain; charset=utf-8",
                        f"Pas encore de flux récupéré pour {name}. Dernière erreur : {last_error}".encode(),
                    )
            else:
                self._send(404, "text/plain; charset=utf-8", b"Not found")
        else:
            self._send(404, "text/plain; charset=utf-8", b"Not found")

    def log_message(self, fmt, *args):  # access log silencieux
        pass


def main() -> None:
    check_token()
    log(f"Démarrage du pont pour {len(FEEDS)} flux : {', '.join(FEEDS)}")
    # Le token n'est jamais écrit dans les logs : on masque la racine des URLs servies.
    log(f"URLs servies : http://<hôte>:{PORT}/<token-secret>/<nom> pour : {', '.join(FEEDS)}")
    threading.Thread(target=fetcher_loop, daemon=True).start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    server.serve_forever()


if __name__ == "__main__":
    main()
