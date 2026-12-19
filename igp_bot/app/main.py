"""Punto de entrada del complemento: planificador + servidor web (Ingress de Home Assistant)."""
import json
import logging
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bot import Bot

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")

DATA = os.environ.get("IGP_DATA", "/data")
PORT = int(os.environ.get("IGP_PORT", "8099"))
INGRESS_IP = "172.30.32.2"          # único origen permitido: el proxy Ingress de HA
ALLOW_ANY = os.environ.get("IGP_ALLOW_ANY") == "1"
WWW = os.path.join(os.path.dirname(__file__), "www")

DEFAULT_OPTS = {"username": "", "password": "", "dry_run": True, "train_drivers": True, "train_pitcrew": True,
                "focus_mode": "auto", "regen_safety": 0.85, "race_margin_min": 20, "spare_ticks": 1,
                "strategy_from_h": 48, "min_tyre_end": 10, "max_stops": 4, "history_races": 15, "refresh_min": 15,
                "car_priority": "acceleration,braking,downforce,handling", "car_secondary": "fuel_economy,tyre_economy",
                "car_excluded": "cooling,reliability", "research_power": 0.10, "season_reset_pct": 0.0, "skill_focus_order": "ability,mental,physical",
                "fuel_margin_laps": 1.0}


def load_opts():
    o = dict(DEFAULT_OPTS)
    try:
        with open(os.path.join(DATA, "options.json")) as f:
            o.update(json.load(f))
    except FileNotFoundError:
        log.warning("Sin options.json: usando valores por defecto")
    return o


OPTS = load_opts()
BOT = Bot(OPTS, DATA)
TRAIN_OFFSET = 90  # s tras cada hora en punto (después de la regeneración)


def scheduler():
    BOT.refresh_cycle()
    BOT.train_cycle()
    BOT.refresh_cycle()
    next_refresh = time.time() + OPTS["refresh_min"] * 60
    while True:
        now = time.time()
        next_train = (now // 3600 + 1) * 3600 + TRAIN_OFFSET
        BOT.s["nextTrain"] = next_train
        wake = min(next_train, next_refresh)
        time.sleep(max(1, wake - time.time()))
        if time.time() >= next_train - 1:
            BOT.train_cycle()
            BOT.refresh_cycle()
            next_refresh = time.time() + OPTS["refresh_min"] * 60
        elif time.time() >= next_refresh - 1:
            BOT.refresh_cycle()
            next_refresh = time.time() + OPTS["refresh_min"] * 60


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _ok_origin(self):
        if ALLOW_ANY or self.client_address[0] == INGRESS_IP:
            return True
        self.send_error(403, "Solo accesible desde Home Assistant (Ingress)")
        return False

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._ok_origin():
            return
        path = self.path.split("?")[0].rstrip("/") or "/"
        if path.endswith("/api/state") or path == "api/state":
            return self._send(200, BOT.public_state())
        with open(os.path.join(WWW, "index.html"), "rb") as f:
            self._send(200, f.read(), "text/html; charset=utf-8")

    def do_POST(self):
        if not self._ok_origin():
            return
        action = self.path.split("?")[0].rstrip("/").rsplit("/", 1)[-1]
        if action == "strategy":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                cons = json.loads(self.rfile.read(n) or b"{}") if n else {}
            except ValueError:
                return self._send(400, {"error": "JSON inválido"})
            return self._send(200, BOT.custom_strategy(cons))
        acts = {
            "refresh": lambda: threading.Thread(target=BOT.refresh_cycle, daemon=True).start(),
            "train": lambda: threading.Thread(target=lambda: (BOT.train_cycle(), BOT.refresh_cycle()), daemon=True).start(),
            "pause": lambda: BOT.s.update(paused=True),
            "resume": lambda: BOT.s.update(paused=False),
            "sim-on": lambda: BOT.s.update(dryRunOverride=True),
            "sim-off": lambda: BOT.s.update(dryRunOverride=False),
            "unlock": lambda: BOT.s.update(tokenLock=False),
            "login": lambda: threading.Thread(target=BOT.login_now, daemon=True).start(),
            "relearn": lambda: (BOT.s.update(bootstrapped=False, learn={}),
                                threading.Thread(target=BOT.refresh_cycle, daemon=True).start()),
        }
        if action not in acts:
            return self._send(404, {"error": "acción desconocida"})
        acts[action]()
        if action in ("pause", "resume", "sim-on", "sim-off", "unlock"):
            BOT.event("panel", {"pause": "Auto-entreno en pausa", "resume": "Auto-entreno reanudado",
                                "sim-on": "Modo simulación activado", "sim-off": "Modo REAL activado",
                                "unlock": "Guardia de tokens desbloqueada"}[action])
            with BOT.lock:
                BOT.save()
        self._send(200, {"ok": True})


def _stop(*_):
    log.info("Apagando")
    if BOT.lock.acquire(timeout=5):
        try:
            BOT.save()
        finally:
            BOT.lock.release()
    os._exit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _stop)
    threading.Thread(target=scheduler, daemon=True).start()
    log.info("Panel en puerto %s", PORT)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
