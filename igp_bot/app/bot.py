"""Lógica del bot: lectura de estado, entrenamiento seguro, estrategia, informes y alertas."""
import json
import logging
import math
import os
import re
import statistics
import threading
import time
from datetime import datetime, timezone
from itertools import combinations_with_replacement

from bs4 import BeautifulSoup

from igp import IGP, AuthError, GuardError, TransientError

log = logging.getLogger("bot")
DRY = ["SS", "S", "M", "H"]
INTENSITIES = [10, 5, 3, 2, 1]
DEFAULTS = {"wear": {"SS": 9, "S": 7.5, "M": 6, "H": 5},
            "delta": {"SS": -0.8, "S": -0.4, "M": 0, "H": 0.4}, "pitLoss": 20}
DRIVER_GROUPS = {"ability": ["sFast", "sSlow", "sDefending", "sAttacking"],
                 "mental": ["sComposure", "sFocus", "sMorale", "sKnowledge"],
                 "physical": ["sStamina"]}
GROUP_ES = {"ability": "Habilidad de conducción", "mental": "Mental", "physical": "Físico", "all": "Todo",
            "skill": "Habilidad", "fitness": "Forma", "coordination": "Coordinación", "composure": "Compostura"}
ISO = re.compile(r"\d{4}-\d{2}-\d{2}T[\d:.]+Z")


# ════════════ utilidades ════════════
def soup(h, table=False):
    return BeautifulSoup(f"<table><tbody>{h}</tbody></table>" if table else str(h or ""), "html.parser")


def txt(h):
    return re.sub(r"\s+", " ", soup(h).get_text(" ", strip=True)).strip()


def num(s):
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(s or ""))
    return float(m.group().replace(",", ".")) if m else None


def data_value(h):
    m = re.search(r'data-value="([\d.]+)"', str(h or ""))
    return float(m.group(1)) if m else None


def bar_pct(h):
    m = re.search(r"width:\s*([\d.]+)%", str(h or ""))
    return float(m.group(1)) / 100 if m else None


def races_left(h):
    return [int(m) for m in re.findall(r"(?:^|>|\s)(\d+)\s*carrera/s", str(h or ""), re.I)]


def secs(t):
    try:
        return sum(float(p) * 60 ** i for i, p in enumerate(reversed(str(t).strip().split(":"))))
    except ValueError:
        return math.nan


def median(a):
    a = [x for x in a if isinstance(x, (int, float)) and math.isfinite(x)]
    return statistics.median(a) if a else math.nan


def mean(a):
    a = [x for x in a if isinstance(x, (int, float)) and math.isfinite(x)]
    return sum(a) / len(a) if a else math.nan


def iso_ts(s):
    return datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc).timestamp()


def fin(x):
    return x if isinstance(x, (int, float)) and math.isfinite(x) else None


def regen_of(h, default):
    m = re.search(r"\+([\d.]+)%", txt(h))
    return float(m.group(1)) if m else default


def compound_of(s):
    s = str(s).lower()
    for k, c in (("super", "SS"), ("bland", "S"), ("medi", "M"), ("dur", "H"), ("inter", "I"), ("lluvia", "W"), ("moj", "W")):
        if k in s:
            return c
    return None


# ════════════ parsers ════════════
def parse_rows(html):
    out = []
    for tr in soup(html, True).select("tr"):
        cb, h = tr.select_one("input[type=checkbox]"), tr.select_one(".tHealth")
        if not cb or not h:
            continue
        p = tr.select_one(".tProgress")
        bar = tr.select_one('[data-training-preview="progress"]')
        tds = tr.find_all("td", recursive=False)
        name = re.split(r"\s+star", txt(str(tds[1])) if len(tds) > 1 else "")[0].strip()
        out.append({"id": cb.get("value"), "name": name, "health": float(h.get("data-val", 0)),
                    "progress": float(p.get("data-val")) if p and p.get("data-val") else None,
                    "cost": int(float(bar.get("data-health-reduction") or 10)) if bar else 10,
                    "maxed": [x for x in (tr.get("data-maxed-focuses") or "").split(",") if x]})
    return out


def parse_crews(html):
    return [json.loads(m) for m in re.findall(r'<div id="jsonpc-[a-z0-9]+"[^>]*>(\{[^<]+\})</div>', str(html or ""))]


def parse_result_table(html):
    rows = []
    for tr in soup(html, True).select("tr"):
        td = tr.find_all("td", recursive=False)
        if len(td) < 7:
            continue
        a = td[2].select_one('a[href*="resultDetail"]')
        team = td[1].select_one(".teamName")
        driver = txt(str(td[1]).split("<br")[0])
        rows.append({"mine": "myTeam" in (tr.get("class") or []), "pos": int(num(txt(td[0])) or 0),
                     "driver": driver, "team": txt(team) if team else "", "time": txt(td[2]),
                     "best": secs(txt(td[3])), "bestTxt": txt(td[3]), "pits": int(num(txt(td[5])) or 0),
                     "pts": int(num(txt(td[6])) or 0),
                     "detailId": (re.search(r"id=(\d+)", a.get("href", "")) or [None, None])[1] if a else None})
    return rows


def parse_quali(html):
    out = []
    for tr in soup(html, True).select("tr"):
        td = tr.find_all("td", recursive=False)
        if len(td) >= 3:
            out.append({"mine": "myTeam" in (tr.get("class") or []), "pos": int(num(txt(td[0])) or 0), "time": txt(td[2]),
                        "tyre": txt(td[-1])})
    return out


def parse_detail(html):
    stints, laps, pit_laps, cur = [], [], [], None
    for tr in soup(html).select("tbody tr"):
        t = txt(tr)
        if "pit" in (tr.get("class") or []):
            if "PIT" in t.upper() and laps:
                pit_laps.append(laps[-1]["lap"])
            cur = {"c": compound_of(t), "laps": []}
            stints.append(cur)
            continue
        td = [txt(x) for x in tr.find_all("td", recursive=False)]
        lap = num(td[0]) if td else None
        if lap is None or cur is None or len(td) < 7:
            continue
        L = {"lap": int(lap), "t": secs(td[1]), "tyre": num(td[5]), "fuel": num(td[6])}
        laps.append(L)
        cur["laps"].append(L)
    ins, outs = set(pit_laps), {l + 1 for l in pit_laps}
    clean = [l for l in laps if l["lap"] > 1 and l["lap"] not in ins and l["lap"] not in outs and math.isfinite(l["t"])]
    base = median([l["t"] for l in clean])
    by = {l["lap"]: l for l in laps}
    pit_loss = [by[l]["t"] + by[l + 1]["t"] - 2 * base for l in pit_laps if l in by and l + 1 in by]
    pit_loss = [x for x in pit_loss if math.isfinite(x) and 0 < x < 60]
    st = []
    for s in stints:
        if not s["laps"] or s["laps"][-1]["tyre"] is None:
            continue
        n, last = len(s["laps"]), s["laps"][-1]["tyre"]
        pace = median([l["t"] for l in s["laps"] if l in clean])
        st.append({"c": s["c"], "n": n, "wear": (100 - last) / n, "endTyre": last, "pace": fin(pace),
                   "delta": fin(pace - base)})
    return {"stints": st, "pitLoss": pit_loss, "base": fin(base)}


# ════════════ bot ════════════
class Bot:
    def __init__(self, opts, data_dir="/data"):
        self.o = opts
        self.dir = data_dir
        self.path = os.path.join(data_dir, "state.json")
        self.lock = threading.RLock()
        self.igp = IGP(opts.get("username", ""), opts.get("password", ""), os.path.join(data_dir, "cookies.txt"))
        self.s = {"log": [], "reports": [], "learn": {}, "ratings": {}, "history": [], "tokenLock": False,
                  "paused": False, "dryRunOverride": None, "bootstrapped": False, "lastReported": None,
                  "snapshot": {}, "strategy": None, "alerts": [], "errors": [], "nextTrain": None}
        try:
            with open(self.path) as f:
                self.s.update(json.load(f))
        except Exception:
            pass

    # ── persistencia y registro ──
    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.s, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def event(self, kind, msg):
        log.info("[%s] %s", kind, msg)
        self.s["log"].insert(0, {"ts": time.time(), "kind": kind, "msg": msg})
        self.s["log"] = self.s["log"][:300]

    @property
    def dry_run(self):
        o = self.s.get("dryRunOverride")
        return self.o.get("dry_run", True) if o is None else bool(o)

    # ── planificación de salud ──
    def plan_for(self, row, regen, race_ts, now=None):
        now = now or time.time()
        limit = race_ts - self.o["race_margin_min"] * 60
        ticks = max(0, max(0, int(limit // 3600) - int(now // 3600)) - self.o["spare_ticks"])
        safe = regen * self.o["regen_safety"]
        min_now = max(1.0, 100 - safe * ticks)
        max_iter = min(math.floor((row["health"] - min_now) / row["cost"]), math.floor((row["health"] - 1) / row["cost"]))
        n = next((i for i in INTENSITIES if i <= max_iter), 0)
        return {"ticks": ticks, "minHealthNow": round(min_now, 1), "n": n,
                "atRace": round(min(100, row["health"] + safe * ticks), 1),
                "atRaceIfTrain": round(min(100, row["health"] - n * row["cost"] + safe * ticks), 1)}

    def driver_focus(self, row):
        fm = self.o["focus_mode"]
        if fm != "auto":
            return fm, {}
        d = self.igp.fetch(f"d=driver&id={row['id']}").get("vars", {})
        stats = {k: num(txt(d.get(k))) for g in DRIVER_GROUPS.values() for k in g}
        scores = {g: mean([stats[k] for k in ks]) for g, ks in DRIVER_GROUPS.items() if g not in row["maxed"]}
        scores = {g: v for g, v in scores.items() if math.isfinite(v) and v < 100}
        extra = {"stats": {k[1:]: v for k, v in stats.items()}, "groups": {g: round(v, 1) for g, v in scores.items()},
                 "experience": num(txt(d.get("sExperience"))), "talent": num(txt(d.get("sTalent")))}
        return (min(scores, key=scores.get) if scores else "all"), extra

    def crew_focus(self, row, crew):
        if self.o["focus_mode"] != "auto" or not crew:
            return "all"
        opts = [(k, float(crew.get(k, 100))) for k in ("skill", "fitness", "coordination", "composure") if k not in row["maxed"]]
        opts = [x for x in opts if x[1] < 100]
        return min(opts, key=lambda x: x[1])[0] if opts else None

    def login_now(self):
        with self.lock:
            try:
                self.igp.ensure_login(force=True)
                self.event("info", "Sesión iniciada correctamente")
            except Exception as e:
                self.event("error", str(e))
                self.s["errors"] = [str(e)]
            self.save()
        self.refresh_cycle()

    # ════════════ ENTRENAMIENTO ════════════
    def train_cycle(self):
        with self.lock:
            try:
                self._train()
            except TransientError as e:
                self.event("warn", f"Entrenamiento aplazado: {e}")
            except (AuthError, GuardError) as e:
                self.event("error", str(e))
            except Exception as e:
                log.exception("train")
                self.event("error", f"Entrenamiento: {e}")
            self.save()

    def _train(self):
        if self.s["paused"]:
            self.event("info", "Auto-entreno en pausa")
            return
        if self.s["tokenLock"]:
            self.event("lock", "Auto-entreno bloqueado por la guardia de tokens")
            return
        tr = self.igp.ensure_login()
        if tr.get("inRace"):
            self.event("info", "Carrera en curso: no se entrena")
            return
        race_ts = float(tr.get("nextLeagueRaceTime") or 0)
        if race_ts < time.time():
            self.event("info", "Sin próxima carrera válida: no se entrena")
            return
        v = tr["vars"]
        crews = parse_crews(self.igp.fetch("d=pitcrew").get("vars", {}).get("crews")) if self.o["train_pitcrew"] else []
        groups = []
        if self.o["train_drivers"]:
            groups.append(("drivers", "Piloto", "table", v.get("regenNoticeDrivers")))
        if self.o["train_pitcrew"]:
            groups.append(("pitcrew", "Boxes", "pcTable", v.get("regenNoticePitcrew")))
        for gtype, label, key, regen_txt in groups:
            m = re.search(r"\+(\d+(?:\.\d+)?)%", txt(regen_txt))
            if not m:
                self.event("warn", f"{label}: no pude leer la regeneración; no entreno por seguridad")
                continue
            regen = float(m.group(1))
            rows = parse_rows(v.get(key))
            for i, r in enumerate(rows):
                r["focus"] = self.driver_focus(r)[0] if gtype == "drivers" else self.crew_focus(r, crews[i] if i < len(crews) else None)
            rows = [r for r in rows if r["focus"]]
            if not rows:
                continue
            plans = [(r, self.plan_for(r, regen, race_ts)) for r in rows]
            n = min(p["n"] for _, p in plans)
            for r, p in plans:
                if p["atRace"] < 100:
                    self.event("warn", f"{label} {r['name']}: llegaría a la carrera con ~{int(p['atRace'])}% aun sin entrenar")
            if n < 1:
                self.event("info", f"{label}: no entreno (salud {'/'.join(str(int(r['health'])) for r, _ in plans)}%, "
                                   f"mínimo seguro {max(p['minHealthNow'] for _, p in plans)}%)")
                continue
            desc = ", ".join(f"{r['name']}→{GROUP_ES.get(r['focus'], r['focus'])}" for r in rows)
            if self.dry_run:
                self.event("sim", f"[Simulación] {label} {n}x · {desc} · salud " +
                           " / ".join(f"{int(r['health'])}→{int(r['health'] - n * r['cost'])}" for r, _ in plans) + "%")
                continue
            pre = self.igp.fetch("p=training")
            tok_before = int(pre.get("_tokens", -1))
            if not pre.get("csrf", {}).get("name") or tok_before < 0:
                self.event("warn", "No pude leer CSRF o tokens: no se entrena")
                continue
            resp = self.igp.train(gtype, rows, n, pre["csrf"])
            if resp.get("_status", 200) >= 500:
                # ¿se aplicó pese al error? Solo se reintenta si la salud no ha cambiado (nunca doble entreno)
                chk = self.igp.fetch("p=training", retries=6)
                now_h = {a["id"]: a["health"] for a in parse_rows(chk.get("vars", {}).get(key))} if self.igp.is_logged(chk) else {}
                if now_h and all(now_h.get(r["id"]) == r["health"] for r in rows) and chk.get("csrf", {}).get("name"):
                    log.info("Entrenamiento %s: error 500 sin efecto; reintento único", gtype)
                    resp = self.igp.train(gtype, rows, n, chk["csrf"])
            st = resp.get("status") if isinstance(resp, dict) else None
            resp_info = (f"HTTP {resp.get('_status')} · claves {sorted(k for k in resp if k not in ('csrf', '_raw'))[:10]}"
                         + (f" · status {re.sub('<[^>]+>', ' ', str(st))[:160]}" if st else "")
                         + (f" · raw {resp['_raw'][:120]!r}" if resp.get('_raw') else ""))
            safe = {k: v for k, v in resp.items() if k not in ("csrf", "_raw")} if isinstance(resp, dict) else resp
            log.info("Respuesta entrenamiento %s: %s · cuerpo %s", gtype, resp_info, json.dumps(safe, ensure_ascii=False)[:600])
            post = self.igp.fetch("p=training", retries=6)
            tok_after = int(post.get("_tokens", -1)) if self.igp.is_logged(post) else -1
            if tok_after < 0:
                self.s["paused"] = True
                self.event("lock", "⚠️ Entrené pero no pude leer los tokens después (iGP no respondió). "
                                   "Auto-entreno en PAUSA hasta que compruebes y pulses «Reanudar».")
                return
            if tok_after < tok_before:
                self.s["tokenLock"] = True
                self.event("lock", f"🔒 Tokens {tok_before} → {tok_after} tras entrenar. Auto-entreno BLOQUEADO.")
                return
            after = parse_rows(post.get("vars", {}).get(key))
            before = {r["id"]: r["health"] for r in rows}
            applied = bool(resp.get("trained")) if isinstance(resp, dict) else False
            if not applied and not any(a["health"] < before.get(a["id"], 0) for a in after):
                self.event("warn", f"iGP no aplicó el entrenamiento de {label.lower()} ({resp_info})")
                continue
            self.event("train", f"Entrenado {label.lower()} {n}x ({desc}) → " +
                       " | ".join(f"{a['name']}: {int(a['health'])}% salud, {a['progress']}% progreso" for a in after))
            for a in after:
                p = self.plan_for(a, regen, race_ts)
                if a["health"] < p["minHealthNow"]:
                    self.s["paused"] = True
                    self.event("lock", f"⚠️ {label} {a['name']}: {a['health']}% < mínimo seguro {p['minHealthNow']}%. Auto-entreno en pausa.")

    # ════════════ ESTADO + ALERTAS + ESTRATEGIA + INFORMES ════════════
    def refresh_cycle(self):
        with self.lock:
            try:
                self.igp.ensure_login()
                if not self.s["bootstrapped"]:
                    self.bootstrap()
                self.report_check()
                self.snapshot()
                self.s["errors"] = []
            except TransientError as e:
                self.s["errors"] = [str(e)]
            except (AuthError, GuardError) as e:
                self.s["errors"] = [str(e)]
                self.event("error", str(e))
            except Exception as e:
                log.exception("refresh")
                self.s["errors"] = [f"Actualización: {e}"]
            self.save()

    def snapshot(self):
        g = self.igp.fetch
        tr, race, cars, staff, finn, hq = (g(p) for p in ("p=training", "p=race", "p=cars", "p=staff", "p=finances", "p=headquarters"))
        donut = g("p=dailyDonut")
        now = time.time()
        v = tr.get("vars", {})
        race_ts = float(tr.get("nextLeagueRaceTime") or 0)
        alerts = []
        snap = {"updated": now, "balance": int(tr.get("_balance") or 0), "tokens": int(tr.get("_tokens") or 0),
                "inRace": bool(tr.get("inRace")), "requests": self.igp.requests}

        # entrenamiento
        regen_d = regen_of(v.get("regenNoticeDrivers"), 7)
        regen_p = regen_of(v.get("regenNoticePitcrew"), 5)
        drivers = parse_rows(v.get("table"))
        for d in drivers:
            d["focus"], d["detail"] = self.driver_focus(d)
            d["plan"] = self.plan_for(d, regen_d, race_ts) if race_ts > now else None
            if d["plan"] and d["plan"]["atRace"] < 100:
                alerts.append(("warn", f"Piloto {d['name']}: llegaría a la carrera con ~{int(d['plan']['atRace'])}% de salud"))
        crews = parse_crews(g("d=pitcrew").get("vars", {}).get("crews"))
        crew = parse_rows(v.get("pcTable"))
        for i, c in enumerate(crew):
            c["focus"] = self.crew_focus(c, crews[i] if i < len(crews) else None)
            c["stats"] = crews[i] if i < len(crews) else {}
            c["plan"] = self.plan_for(c, regen_p, race_ts) if race_ts > now else None
        snap.update(drivers=drivers, crew=crew, regen={"drivers": regen_d, "pitcrew": regen_p})

        # carrera
        rv = race.get("vars", {})
        if not rv.get("raceName"):
            log.warning("p=race sin datos: status=%s claves=%s vars=%s", race.get("_status"),
                        sorted(k for k in race if k not in ("csrf", "units"))[:12], sorted(rv)[:15])
        lock = ISO.search(str(rv.get("raceLockStatus", "")))
        snap["race"] = {"name": txt(rv.get("raceName")), "time": race_ts, "lock": iso_ts(lock.group()) if lock else None,
                        "laps": int(num(rv.get("raceLaps")) or 0), "saved": str(rv.get("d1Saved")) == "1",
                        "tyreWear": bar_pct(rv.get("tyreWear")), "fuel": bar_pct(rv.get("fuelConsumption")),
                        "overtaking": bar_pct(rv.get("overtakingDifficulty")), "weather": re.sub(r"\?{3}|\b[a-z_]+\d*\b", "", txt(rv.get("pWeather"))).strip(),
                        "round": f"{txt(rv.get('raceRoundNum'))}/{txt(rv.get('raceTotalRounds'))}"}
        h = (race_ts - now) / 3600
        if 0 < h <= 3 and not snap["race"]["saved"]:
            alerts.append(("warn", f"Carrera en {h:.1f} h y la estrategia NO está guardada"))
        if snap["race"]["lock"] and 0 < snap["race"]["lock"] - now <= 3600:
            alerts.append(("warn", f"La configuración se bloquea en {int((snap['race']['lock'] - now) / 60)} min"))
        if 0 < h <= 1:
            for d in drivers:
                if d["health"] < 100:
                    alerts.append(("warn", f"Piloto {d['name']}: {d['health']}% de salud a menos de 1 h de la carrera"))
        try:
            self.s["strategy"] = self.strategy(rv, race_ts)
            for i in (self.s["strategy"] or {}).get("tuya", {}).get("issues", []):
                alerts.append(("warn", f"Estrategia: {i}"))
        except Exception as e:
            log.exception("estrategia")

        # monoplaza
        cv = cars.get("vars", {})
        dp = re.search(r"(\d+)\s*DP", txt(cv.get("liveryTopRight")))
        snap["car"] = {"condition": data_value(cv.get("c1Condition")), "engine": data_value(cv.get("c1Engine")),
                       "parts": int(num(txt(cv.get("totalParts"))) or 0), "engines": int(num(txt(cv.get("totalEngines"))) or 0),
                       "designPoints": int(dp.group(1)) if dp else 0, "restockRaces": int(num(cv.get("restockRaces")) or 0)}
        c = snap["car"]
        if c["condition"] is not None and c["condition"] < 85:
            alerts.append(("warn", f"Condición del monoplaza {c['condition']:.0f}% → reparar"))
        if c["engine"] is not None and c["engine"] < 50:
            alerts.append(("warn", f"Motor al {c['engine']:.0f}% → reemplazar"))
        if c["designPoints"]:
            alerts.append(("info", f"{c['designPoints']} puntos de diseño sin gastar"))
        if c["parts"] < 40 or c["engines"] < 5:
            alerts.append(("warn", f"Stock bajo: {c['parts']} piezas, {c['engines']} motores"))

        # contratos
        sv = staff.get("vars", {})
        contracts = {}
        for k, n in (("drivers", "Piloto"), ("engineerInfo", "Director Técnico"), ("designInfo", "Jefe de Diseño"), ("trainInfo", "Médico")):
            r = races_left(sv.get(k))
            if r:
                contracts[n] = r[0]
        for i, r in enumerate(races_left(finn.get("vars", {}).get("sponsors"))):
            contracts["Patrocinador " + ("secundario" if i else "principal")] = r
        snap["contracts"] = contracts
        for n, r in contracts.items():
            if r <= 2:
                alerts.append(("warn", f"Contrato de {n}: quedan {r} carrera(s)"))

        # finanzas
        fv = finn.get("vars", {})
        snap["finance"] = {k: num(str(fv.get(k, "")).replace(",", "")) for k in ("sTotal", "sWages", "sSponsors", "sPrizes", "sCars", "sHQ")}

        # sede
        hqs = []
        try:
            for b in json.loads(hq.get("vars", {}).get("json") or "[]"):
                m = ISO.search(str(b.get("stars", "")))
                done = iso_ts(m.group()) if m else None
                hqs.append({"name": b.get("name"), "level": b.get("level"), "condition": b.get("condition"), "upgradeEnds": done})
                if done and done < now:
                    alerts.append(("info", f"{b.get('name')}: mejora terminada → inicia la siguiente"))
                if b.get("collectBubble"):
                    alerts.append(("info", f"{b.get('name')}: hay algo para recoger"))
        except Exception:
            pass
        snap["hq"] = hqs
        if str(donut.get("vars", {}).get("freeEligible")) == "1":
            alerts.append(("info", "Donut diario disponible"))
        if self.s["tokenLock"]:
            alerts.insert(0, ("lock", "Auto-entreno bloqueado por la guardia de tokens"))

        self.s["alerts"] = [{"level": a, "msg": m} for a, m in dict.fromkeys(alerts)]
        self.s["snapshot"] = snap
        hist = self.s["history"]
        hist.append({"ts": now, "dh": [d["health"] for d in drivers], "dp": [d["progress"] for d in drivers],
                     "ch": mean([c["health"] for c in crew]) if crew else None})
        self.s["history"] = [x for x in hist if now - x["ts"] < 7 * 86400][-700:]

    # ── aprendizaje ──
    @staticmethod
    def wf(tw):
        return 0.5 + (tw if isinstance(tw, (int, float)) else 0.5)

    def analyse_race(self, race_id, deep=True):
        r = self.igp.fetch(f"d=result&id={race_id}&tab=race").get("vars", {})
        if not r.get("rResult"):
            return None
        rows = parse_result_table(r["rResult"])
        q = parse_quali(r.get("qResult", ""))
        me = next((x for x in rows if x["mine"]), None)
        out = {"raceId": str(race_id), "name": txt(r.get("raceName")), "rows": rows, "me": me,
               "qMe": next((x for x in q if x["mine"]), None), "top": []}
        if me and me["detailId"]:
            out["myDetail"] = parse_detail(self.igp.fetch(f"d=resultDetail&id={me['detailId']}").get("vars", {}).get("results"))
        if deep:
            for x in rows:
                if x["pos"] <= 3 and x["detailId"]:
                    out["top"].append({**x, "detail": parse_detail(self.igp.fetch(f"d=resultDetail&id={x['detailId']}").get("vars", {}).get("results"))})
        return out

    def learn_from(self, a):
        if not a or not a.get("myDetail"):
            return
        tw = self.s["ratings"].get(str(a["raceId"]), {}).get("tw")
        src = [a["myDetail"]] + [t["detail"] for t in a.get("top", []) if t.get("detail")]
        self.s["learn"][str(a["raceId"])] = {
            "tw": tw, "ts": time.time(),
            "stints": [{"c": s["c"], "wear": s["wear"], "delta": s["delta"]} for d in src for s in d["stints"]
                       if s["c"] in DRY and s["n"] >= 3 and s["wear"] > 0],
            "pitLoss": [x for d in src for x in d["pitLoss"]]}
        keep = sorted(self.s["learn"], key=lambda k: -self.s["learn"][k]["ts"])[:60]
        self.s["learn"] = {k: self.s["learn"][k] for k in keep}

    def model(self, tw):
        L = list(self.s["learn"].values())
        wear, delta, src = {}, {}, {}
        dM = [s["delta"] for r in L for s in r["stints"] if s["c"] == "M" and s["delta"] is not None]
        for c in DRY:
            w = [s["wear"] / self.wf(r["tw"]) for r in L for s in r["stints"] if s["c"] == c]
            d = [s["delta"] for r in L for s in r["stints"] if s["c"] == c and s["delta"] is not None]
            wear[c] = (median(w) if len(w) >= 2 else DEFAULTS["wear"][c]) * self.wf(tw)
            delta[c] = median(d) - median(dM) if len(d) >= 2 and len(dM) >= 2 else DEFAULTS["delta"][c]
            src[c] = f"aprendido ({len(w)})" if len(w) >= 2 else "por defecto"
        pl = [x for r in L for x in r["pitLoss"]]
        return {"wear": wear, "delta": delta, "src": src, "pitLoss": median(pl) if len(pl) >= 2 else DEFAULTS["pitLoss"],
                "pitSrc": f"aprendido ({len(pl)})" if len(pl) >= 2 else "por defecto"}

    def bootstrap(self):
        home = json.dumps(self.igp.fetch("p=home"))
        lg = re.search(r"p=league&id=(\d+)", home)
        if lg:
            league = json.dumps(self.igp.fetch(f"p=league&id={lg.group(1)}"))
            ids = list(dict.fromkeys(re.findall(r"d=result&id=(\d+)", league)))[-self.o["history_races"]:] if self.o["history_races"] else []
            for i in ids:
                try:
                    self.learn_from(self.analyse_race(i))
                except Exception as e:
                    log.warning("bootstrap %s: %s", i, e)
            self.event("info", f"Aprendizaje inicial con {len(ids)} carreras")
        self.s["bootstrapped"] = True

    # ── 6 · calculadora de paradas ──
    def plan_strategies(self, laps, m, need_two, practice):
        def max_laps(c):
            pl = num((practice or {}).get(c))
            return int(pl) if pl and pl > 0 else int((100 - self.o["min_tyre_end"]) // m["wear"][c])
        res = []
        for stops in range(1, self.o["max_stops"] + 1):
            for combo in combinations_with_replacement(DRY, stops + 1):
                if need_two and len(set(combo)) < 2:
                    continue
                st = [{"c": c, "max": max_laps(c), "n": 1} for c in combo]
                if any(s["max"] < 1 for s in st):
                    continue
                R = laps - len(st)
                for s in sorted(st, key=lambda s: m["delta"][s["c"]]):
                    add = min(s["max"] - 1, R)
                    s["n"] += add
                    R -= add
                if R > 0:
                    continue
                t = sum(s["n"] * m["delta"][s["c"]] for s in st) + stops * m["pitLoss"]
                st.sort(key=lambda s: -m["delta"][s["c"]])
                res.append({"stops": stops, "stints": [{"c": s["c"], "n": s["n"], "end": round(100 - s["n"] * m["wear"][s["c"]])} for s in st], "time": t})
        res.sort(key=lambda r: r["time"])
        best = res[0]["time"] if res else 0
        for r in res:
            r["gap"] = round(r["time"] - best, 1)
            r["label"] = "→".join(f"{s['c']}{s['n']}" for s in r["stints"])
        return res[:5]

    def strategy(self, v, race_ts):
        laps = int(num(v.get("raceLaps")) or 0)
        tw, fc = bar_pct(v.get("tyreWear")), bar_pct(v.get("fuelConsumption"))
        if v.get("raceId"):
            self.s["ratings"][str(v["raceId"])] = {"tw": tw, "fc": fc, "name": txt(v.get("raceName"))}
        if not laps or not (0 < (race_ts - time.time()) / 3600 <= self.o["strategy_from_h"]):
            return None
        try:
            rules = json.loads(v.get("rulesJson") or "{}")
        except ValueError:
            rules = {}
        practice = None
        try:
            p = json.loads(txt(v.get("d1TyreLifeJson")) or "[]")
            practice = p if isinstance(p, dict) and p else None
        except ValueError:
            pass
        m = self.model(tw)
        plans = self.plan_strategies(laps, m, str(rules.get("two_tyres")) == "1", practice)
        fl = str(v.get("d1FuelOrLaps", ""))
        pits = int(num(v.get("d1Pits")) or 0)
        lap_list = [int(x) for x in re.findall(r'name="laps\d"[^>]*value="(\d+)"', fl)]
        fuel1 = num((re.search(r'name="fuel1"[^>]*value="(\d+)"', fl) or [None, None])[1])
        mine = [{"c": v.get(f"d1s{i}Tyre"), "n": lap_list[i - 1] if i - 1 < len(lap_list) else 0} for i in range(1, pits + 2)]
        for s in mine:
            w = (100 / num(practice[s["c"]])) if practice and num(practice.get(s["c"])) else m["wear"].get(s["c"], 6)
            s["end"] = max(0, round(100 - s["n"] * w))
        mine_t = sum(s["n"] * m["delta"].get(s["c"], 0) for s in mine) + pits * m["pitLoss"]
        fpl = num(v.get("d1FuelPrediction")) or 0
        issues = []
        if sum(s["n"] for s in mine) < laps:
            issues.append(f"tus tramos suman {sum(s['n'] for s in mine)} vueltas de {laps}")
        issues += [f"{s['c']}{s['n']} acabaría al ~{max(0, s['end'])}%" for s in mine if s["end"] < self.o["min_tyre_end"]]
        if str(rules.get("refuelling")) != "1" and fuel1 and fuel1 < laps * fpl:
            issues.append(f"combustible {fuel1:.0f} L < necesario ~{laps * fpl:.0f} L")
        if str(rules.get("two_tyres")) == "1" and len({s["c"] for s in mine}) < 2:
            issues.append("debes usar 2 compuestos")
        push = re.search(r'<option value="\d+" selected>([^<]+)', str(v.get("d1PushLevel", "")))
        return {"race": txt(v.get("raceName")), "laps": laps, "tyreWear": tw, "practice": bool(practice), "rules": rules,
                "model": {"wear": {c: round(m["wear"][c], 2) for c in DRY}, "delta": {c: round(m["delta"][c], 2) for c in DRY},
                          "pitLoss": round(m["pitLoss"], 1), "src": m["src"], "pitSrc": m["pitSrc"]},
                "plans": plans, "fuelNeeded": round(laps * fpl, 1), "fuelPerLap": fpl,
                "tuya": {"stints": mine, "label": "→".join(f"{s['c']}{s['n']}" for s in mine), "fuel": fuel1,
                         "push": push.group(1) if push else None,
                         "vsBest": round(mine_t - plans[0]["time"], 1) if plans and not issues else None,
                         "issues": list(dict.fromkeys(issues))}}

    # ── 7 · informe post-carrera ──
    def report_check(self):
        home = json.dumps(self.igp.fetch("p=home"))
        m = re.search(r"d=result&id=(\d+)", home)
        if not m or self.s["lastReported"] == m.group(1):
            return
        a = self.analyse_race(m.group(1))
        if not a or not a["me"]:
            return
        self.learn_from(a)
        me, rows, d = a["me"], a["rows"], a.get("myDetail") or {}
        ranked = sorted([r for r in rows if math.isfinite(r["best"])], key=lambda r: r["best"])
        champ = None
        lg = re.search(r"p=league&id=(\d+)", home)
        if lg:
            st = self.igp.fetch(f"p=league&id={lg.group(1)}").get("vars", {}).get("condensedStandings")
            row = soup(st).select_one("tr.myTeam")
            if row:
                champ = {"pos": int(num(txt(row)) or 0), "pts": num(re.findall(r"\d+", txt(row))[-1]) if re.findall(r"\d+", txt(row)) else None}
        rep = {"raceId": a["raceId"], "ts": time.time(), "name": a["name"], "pos": me["pos"], "of": len(rows), "pts": me["pts"],
               "quali": a["qMe"]["pos"] if a["qMe"] else None, "gap": me["time"], "winner": rows[0]["driver"] if rows else None,
               "best": me["bestTxt"], "bestRank": ranked.index(me) + 1 if me in ranked else None,
               "fastest": {"driver": ranked[0]["driver"], "time": ranked[0]["bestTxt"]} if ranked else None,
               "pits": me["pits"], "stints": d.get("stints", []), "pitLoss": round(mean(d.get("pitLoss", [])), 1) if d.get("pitLoss") else None,
               "champ": champ,
               "podium": [{"pos": t["pos"], "driver": t["driver"], "team": t["team"], "pits": t["pits"],
                           "plan": "→".join(f"{s['c']}{s['n']}" for s in t["detail"]["stints"])} for t in a["top"]]}
        self.s["reports"].insert(0, rep)
        self.s["reports"] = self.s["reports"][:40]
        self.s["lastReported"] = a["raceId"]
        self.event("report", f"🏁 {a['name']}: {me['pos']}º de {len(rows)}" + (f" (+{me['pts']} pts)" if me["pts"] else ""))

    # ── estado para el panel ──
    def public_state(self):
        s = self.s
        return {"snapshot": s["snapshot"], "alerts": s["alerts"], "strategy": s["strategy"], "reports": s["reports"][:20],
                "log": s["log"][:100], "history": s["history"], "errors": s["errors"], "nextTrain": s["nextTrain"],
                "flags": {"dryRun": self.dry_run, "paused": s["paused"], "tokenLock": s["tokenLock"],
                          "configured": bool(self.o.get("username") and self.o.get("password"))},
                "config": {k: self.o[k] for k in ("train_drivers", "train_pitcrew", "focus_mode", "regen_safety",
                                                  "race_margin_min", "spare_ticks", "min_tyre_end", "strategy_from_h")},
                "groupNames": GROUP_ES, "now": time.time()}
