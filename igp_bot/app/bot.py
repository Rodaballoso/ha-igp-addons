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
import forecast as FC
import strategy as ST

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
ATTRS = ["acceleration", "braking", "cooling", "downforce", "fuel_economy", "handling", "reliability", "tyre_economy"]
ATTR_ES = {"acceleration": "Aceleración", "braking": "Frenado", "cooling": "Refrigeración", "downforce": "Aerodinámica",
           "fuel_economy": "Ahorro de combustible", "handling": "Conducción", "reliability": "Fiabilidad",
           "tyre_economy": "Ahorro de neumáticos"}
STAT_ES = {"Fast": "Curvas rápidas", "Slow": "Curvas lentas", "Defending": "Defensa", "Attacking": "Ataque",
           "Composure": "Tranquilidad", "Focus": "Concentración", "Morale": "Moral", "Knowledge": "Conocimiento",
           "Stamina": "Resistencia"}
FIN_KEYS = ["Wages", "Sponsors", "Merchandise", "Other", "Prizes", "Cars", "HQ", "Technology", "Investment", "Reward", "Total"]
FIN_ES = {"Wages": "Salarios", "Sponsors": "Patrocinio", "Merchandise": "Merchandising", "Other": "Otros", "Prizes": "Premios",
          "Cars": "Monoplazas", "HQ": "Sede", "Technology": "Tecnología", "Investment": "Inversión", "Reward": "Recompensas",
          "Total": "Total"}
DEFAULT_DECLINE = 0.01   # caída relativa del desgaste por vuelta (el coche se aligera)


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
                "pgain": float(bar.get("data-progress-gain") or 0) if bar else 0,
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


def med_int(a):
    a = [x for x in a if isinstance(x, (int, float))]
    return int(statistics.median(a)) if a else None


def wear_decline(tyres):
    """Caída relativa del desgaste por vuelta dentro de un tramo (regresión lineal simple)."""
    w, prev = [], 100.0
    for t in tyres:
        w.append(prev - t)
        prev = t
    if len(w) < 4:
        return None
    n = len(w)
    xs = list(range(n))
    mx, my = sum(xs) / n, sum(w) / n
    den = sum((x - mx) ** 2 for x in xs)
    if not den or my <= 0:
        return None
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, w)) / den
    inter = my - slope * mx
    return max(0.0, min(0.05, -slope / inter)) if inter > 0 else None


def stint_wear(w1, a, n):
    """Desgaste total de un tramo de n vueltas con desgaste inicial w1 y caída relativa a por vuelta."""
    return w1 * n * (1 - a * (n - 1) / 2)


def parse_car(cv):
    """Diseño propio, máximo de la liga, investigación activa y puntos fuertes/débiles del Jefe de Diseño."""
    h = cv.get("carAttributes") or ""
    d = soup(h)
    league = {}
    ta = d.select_one("#leagueDesignData")
    if ta:
        try:
            league = {k: v.get("max") for k, v in json.loads(ta.get_text()).items()}
        except ValueError:
            pass
    design = {}
    for k in ATTRS:
        i = d.select_one(f'input[name="{k}"]')
        if i and i.get("value") not in (None, ""):
            design[k] = float(i.get("value"))
    ri = d.select_one("#researchInline")
    boxes = ri.select('input[type="checkbox"]') if ri else []
    research = [ATTRS[i] for i, b in enumerate(boxes[:8]) if b.has_attr("checked")]
    strong = weak = None
    for k in ATTRS:
        w = d.select_one(f"#wrap-{k}")
        tip = (w.get("data-tip") if w else "") or ""
        if not tip and w:
            el = w.select_one("[data-tip]")
            tip = el.get("data-tip") if el else ""
        if "Fortaleza" in tip:
            strong = k
        if "Debilidad" in tip:
            weak = k
    best = {}
    tips = re.findall(r'data-tip="\s*Mejor equipo ([^"]+)"', h)
    for i, t in enumerate(tips[:8]):
        best[ATTRS[i]] = txt(t)
    rank = txt(d.select_one("#carAttributesRank")) if d.select_one("#carAttributesRank") else ""
    attrs = []
    for k in ATTRS:
        mine, mx = design.get(k), league.get(k)
        attrs.append({"key": k, "name": ATTR_ES[k], "mine": mine, "max": mx,
                      "gap": (mx - mine) if mine is not None and mx is not None else None,
                      "research": k in research, "best": best.get(k), "strong": k == strong, "weak": k == weak})
    return {"attrs": attrs, "research": research, "rank": num(rank), "total": sum(v for v in design.values())}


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
        L = {"lap": int(lap), "t": secs(td[1]), "tyre": num(td[5]), "fuel": num(td[6]), "age": len(cur["laps"]) + 1}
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
        if not s["laps"]:
            continue
        n, last = len(s["laps"]), s["laps"][-1]["tyre"]
        pace = median([l["t"] for l in s["laps"] if l in clean])
        tyres = [l["tyre"] for l in s["laps"] if l["tyre"] is not None]
        known = last is not None and len(tyres) == n
        st.append({"c": s["c"], "n": n, "wear": (100 - last) / n if known else None, "endTyre": last if known else None,
                   "pace": fin(pace), "delta": fin(pace - base), "tyres": tyres if known else [],
                   "decline": wear_decline(tyres) if known else None})
    fuel_d = [a["fuel"] - b["fuel"] for a, b in zip(laps, laps[1:])
              if a["fuel"] is not None and b["fuel"] is not None and 0 < a["fuel"] - b["fuel"] < 12]
    clean_laps = []
    for s in stints:
        for l in s["laps"]:
            if l in clean and s["c"] in ("SS", "S", "M", "H"):
                clean_laps.append({"c": s["c"], "t": l["t"], "tyre": l["tyre"], "fuel": l["fuel"], "age": l["age"], "lap": l["lap"]})
    return {"stints": st, "pitLoss": pit_loss, "base": fin(base), "fuelPerLap": fin(median(fuel_d)) if fuel_d else None,
            "startFuel": laps[0]["fuel"] + (fuel_d[0] if fuel_d else 0) if laps and laps[0]["fuel"] is not None else None,
            "cleanLaps": clean_laps}


# ════════════ bot ════════════
OPT_DEFAULTS = {"dry_run": True, "train_drivers": True, "train_pitcrew": True, "focus_mode": "auto", "regen_safety": 0.85,
                "race_margin_min": 20, "spare_ticks": 1, "strategy_from_h": 48, "min_tyre_end": 10, "max_stops": 4,
                "history_races": 15, "refresh_min": 15, "car_priority": "acceleration,braking,downforce,handling",
                "car_secondary": "fuel_economy,tyre_economy", "car_excluded": "cooling,reliability",
                "research_power": 0.10, "season_reset_pct": 0.0, "fuel_margin_laps": 1.0,
                "skill_focus_order": "ability,mental,physical"}


class Bot:
    def __init__(self, opts, data_dir="/data"):
        self.o = {**OPT_DEFAULTS, **{k: v for k, v in (opts or {}).items() if v is not None and v != ""}}
        self.dir = data_dir
        self.path = os.path.join(data_dir, "state.json")
        self.lock = threading.RLock()
        self.igp = IGP(opts.get("username", ""), opts.get("password", ""), os.path.join(data_dir, "cookies.txt"))
        self.s = {"log": [], "reports": [], "learn": {}, "ratings": {}, "history": [], "tokenLock": False,
                  "paused": False, "dryRunOverride": None, "bootstrapped": False, "lastReported": None,
                  "snapshot": {}, "strategy": None, "alerts": [], "errors": [], "nextTrain": None,
                  "gains": [], "statHist": [], "util": {}, "finHist": [], "carHist": [], "predictions": {},
                  "bootV": 0, "lastSnapTs": None, "trackData": {}, "trackQueue": [], "globalReg": None}
        try:
            with open(self.path) as f:
                self.s.update(json.load(f))
        except Exception:
            pass
        for t in self.s.get("trackData", {}).values():
            if t.get("v") != 2:
                t["fetched"], t["v"] = 0, 2
        if self.s.get("bootV", 0) < 3:          # v1.1: rehacer el aprendizaje e historial de informes
            self.s["bootstrapped"] = False
            self.s["reports"] = [r for r in self.s["reports"] if "gapSec" in r]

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
        if fm not in ("auto", "priority"):
            return fm, {}
        d = self.igp.fetch(f"d=driver&id={row['id']}").get("vars", {})
        stats = {k: num(txt(d.get(k))) for g in DRIVER_GROUPS.values() for k in g}
        scores = {g: mean([stats[k] for k in ks]) for g, ks in DRIVER_GROUPS.items() if g not in row["maxed"]}
        scores = {g: v for g, v in scores.items() if math.isfinite(v) and v < 100}
        rg = re.search(r"\+\s*([\d.]+)\s*(?:%\s*)?por hora", txt(d.get("tipHealth")))
        atro = {}
        for k in (x for g in DRIVER_GROUPS.values() for x in g):
            m = re.search(r"atrofia estimada\s*(-?[\d.]+)%", txt(d.get("tip" + k[1:])))
            if m:
                atro[k[1:]] = float(m.group(1))
        extra = {"stats": {k[1:]: v for k, v in stats.items()}, "groups": {g: round(v, 1) for g, v in scores.items()},
                 "experience": num(txt(d.get("sExperience"))), "talent": num(txt(d.get("sTalent"))),
                 "age": num(txt(d.get("sAge"))), "regen": float(rg.group(1)) if rg else None, "atrophy": atro,
                 "bmi": num(txt(d.get("sBmi"))), "weight": num(txt(d.get("sWeight"))), "height": num(txt(d.get("sHeight")))}
        if fm == "priority":
            order = [x.strip() for x in str(self.o.get("skill_focus_order", "")).split(",") if x.strip() in DRIVER_GROUPS] or ["ability", "mental", "physical"]
            pick = next((g for g in order if g in scores), None)
            return (pick or "all"), extra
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
                r["regen"] = regen
                if gtype == "drivers":
                    r["focus"], ex = self.driver_focus(r)
                    if ex.get("regen"):
                        r["regen"] = min(regen, ex["regen"])   # recuperación real del piloto (depende de la edad)
                else:
                    r["focus"] = self.crew_focus(r, crews[i] if i < len(crews) else None)
            rows = [r for r in rows if r["focus"]]
            if not rows:
                continue
            plans = [(r, self.plan_for(r, r["regen"], race_ts)) for r in rows]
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
            self.record_gains(gtype, rows, n, resp, after)
            self.event("train", f"Entrenado {label.lower()} {n}x ({desc}) → " +
                       " | ".join(f"{a['name']}: {int(a['health'])}% salud, {a['progress']}% progreso" for a in after))
            regens = {r["id"]: r["regen"] for r in rows}
            for a in after:
                p = self.plan_for(a, regens.get(a["id"], regen), race_ts)
                if a["health"] < p["minHealthNow"]:
                    self.s["paused"] = True
                    self.event("lock", f"⚠️ {label} {a['name']}: {a['health']}% < mínimo seguro {p['minHealthNow']}%. Auto-entreno en pausa.")

    def record_gains(self, gtype, rows, n, resp, after):
        by = {r["id"]: r for r in rows}
        aft = {a["id"]: a for a in after}
        day = time.strftime("%Y-%m-%d")
        trained = resp.get("trained") if isinstance(resp, dict) else None
        for t in trained or []:
            rid = re.sub(r"^(pc|d)", "", str(t.get("id", "")))
            r = by.get(rid)
            if not r:
                continue
            h_after = num(t.get("health"))
            if h_after is None and rid in aft:
                h_after = aft[rid]["health"]
            spent = max(0.0, r["health"] - (h_after if h_after is not None else r["health"]))
            gains = [{"title": g.get("title"), "change": round(float(g.get("change") or 0), 3)}
                     for g in t.get("skillsGained") or [] if g.get("title")]
            self.s["gains"].append({"ts": time.time(), "type": gtype, "id": rid, "name": r["name"], "focus": r["focus"],
                                    "n": n, "spent": spent, "progressBefore": r.get("progress"),
                                    "progressAfter": num(t.get("progress")), "gains": gains})
            u = self.s["util"].setdefault(day, {"spent": 0.0, "wasted": 0.0, "crewSpent": 0.0})
            u["crewSpent" if gtype == "pitcrew" else "spent"] += spent
        self.s["gains"] = self.s["gains"][-3000:]

    def custom_strategy(self, cons):
        """Planificador interactivo: recalcula con las restricciones del usuario (no toca nada del juego)."""
        ctx = getattr(self, "_ctx", None)
        if not ctx:
            return {"error": "La estrategia aún no está calculada (se calcula en la ventana previa a la carrera)."}
        try:
            plans = ST.optimise(ctx["tm"], ctx["laps"], ctx["need_two"], self.o["min_tyre_end"], self.o["max_stops"],
                                ctx["fpl"], ctx["margin"], cons or {})
        except Exception as e:
            log.exception("planificador")
            return {"error": str(e)}
        return {"race": ctx["race"], "laps": ctx["laps"], "plans": plans[:8], "cons": cons,
                "fuelPerLap": ctx["fpl"], "minEnd": self.o["min_tyre_end"],
                "diag": ST.diagnose(ctx["tm"], ctx["laps"] - int((cons or {}).get("start", {}).get("lap", 0) or 0),
                                    self.o["min_tyre_end"], cons) if not plans else None}

    def attr_list(self, key):
        return [x.strip() for x in str(self.o.get(key, "")).split(",") if x.strip() in ATTRS]

    def forecast(self, row, regen, race_ts):
        """Simula hora a hora la salud hasta la salida aplicando la misma regla de entreno del bot."""
        pts, h, now = [], row["health"], time.time()
        t = (now // 3600 + 1) * 3600
        pts.append({"ts": now, "h": h, "min": self.plan_for({**row, "health": h}, regen, race_ts, now)["minHealthNow"]})
        while t < race_ts and len(pts) < 200:
            h = min(100.0, h + regen)
            p = self.plan_for({**row, "health": h}, regen, race_ts, t + 90)
            pts.append({"ts": t + 60, "h": round(h, 1), "min": p["minHealthNow"]})
            if p["n"] and not self.s.get("paused"):
                h -= p["n"] * row["cost"]
                pts.append({"ts": t + 90, "h": round(h, 1), "min": p["minHealthNow"], "n": p["n"]})
            t += 3600
        end = min(100.0, h + regen * max(0, (race_ts - t + 3600) / 3600))
        pts.append({"ts": race_ts, "h": round(end, 1), "min": 100})
        return pts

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
            d["regen"] = min(regen_d, d["detail"].get("regen") or regen_d)
            d["plan"] = self.plan_for(d, d["regen"], race_ts) if race_ts > now else None
            d["forecast"] = self.forecast(d, d["regen"], race_ts) if race_ts > now else []
            if d["plan"] and d["plan"]["atRace"] < 100:
                alerts.append(("warn", f"Piloto {d['name']}: llegaría a la carrera con ~{int(d['plan']['atRace'])}% de salud"))
        crews = parse_crews(g("d=pitcrew").get("vars", {}).get("crews"))
        crew = parse_rows(v.get("pcTable"))
        for i, c in enumerate(crew):
            c["focus"] = self.crew_focus(c, crews[i] if i < len(crews) else None)
            c["stats"] = crews[i] if i < len(crews) else {}
            c["plan"] = self.plan_for(c, regen_p, race_ts) if race_ts > now else None
        snap.update(drivers=drivers, crew=crew, regen={"drivers": regen_d, "pitcrew": regen_p})
        # aprovechamiento: salud regenerada perdida por estar al 100 %
        last = self.s.get("lastSnapTs")
        dt_h = min(1.0, (now - last) / 3600) if last else 0
        day = time.strftime("%Y-%m-%d")
        u = self.s["util"].setdefault(day, {"spent": 0.0, "wasted": 0.0, "crewSpent": 0.0})
        for d in drivers:
            if d["health"] >= 100:
                u["wasted"] += d["regen"] * dt_h
        self.s["lastSnapTs"] = now
        self.s["util"] = {k: self.s["util"][k] for k in sorted(self.s["util"])[-60:]}
        # previsor de habilidades
        try:
            u7 = [self.s["util"][k] for k in sorted(self.s["util"])[-7:]]
            sp, wa = sum(x.get("spent", 0) for x in u7), sum(x.get("wasted", 0) for x in u7)
            util = sp / (sp + wa) if sp + wa > 0 else 0.95
            rv0 = race.get("vars", {}) if race else {}
            rnd0 = re.match(r"(\d+)/(\d+)", f"{txt(rv0.get('raceRoundNum'))}/{txt(rv0.get('raceTotalRounds'))}")
            season_end = race_ts + (int(rnd0.group(2)) - int(rnd0.group(1))) * 86400 + 7200 if rnd0 and race_ts else None
            order = [x.strip() for x in str(self.o.get("skill_focus_order", "")).split(",") if x.strip() in FC.GROUPS] or ["ability", "mental", "physical"]
            for d in drivers:
                det = d["detail"] or {}
                if det.get("stats"):
                    bmi = det.get("bmi")
                    share = 1.0 if bmi is None or 18.5 <= bmi <= 24.9 else 0.5   # Físico reparte entre resistencia y peso
                    cur = self.o["focus_mode"]
                    sc = {}
                    for mode in dict.fromkeys([cur, "auto", "priority", "ability", "mental", "all"]):
                        sc[mode] = FC.skill_forecast(det["stats"], det.get("atrophy", {}), d["regen"], d["cost"],
                                                     d.get("pgain") or 56, max(0.5, util), self.s["gains"], season_end,
                                                     self.o["season_reset_pct"], 1.0, mode,
                                                     season_days=int(rnd0.group(2)) if rnd0 else 20, order=order,
                                                     stamina_share=share, progress_now=d.get("progress") or 0)
                    d["skillForecast"] = sc[cur]
                    d["skillScenarios"] = {m: {k: v for k, v in x.items() if k != "series"} for m, x in sc.items()}
                    d["skillScenarioSeries"] = {m: x["series"] for m, x in sc.items()}
                    d["skillMode"] = cur
                    d["skillOrder"] = order
        except Exception:
            log.exception("previsor habilidades")
        # habilidades (cada 2 h)
        sh = self.s["statHist"]
        if not sh or now - sh[-1]["ts"] > 7200:
            sh.append({"ts": now,
                       "drivers": {d["id"]: {"name": d["name"], "stats": d["detail"].get("stats", {}),
                                             "experience": d["detail"].get("experience")} for d in drivers},
                       "crew": {c["id"]: {"name": c["name"], **{k: num(c["stats"].get(k)) for k in
                                ("skill", "fitness", "coordination", "composure", "morale")}} for c in crew}})
            self.s["statHist"] = [x for x in sh if now - x["ts"] < 120 * 86400]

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
        try:
            car = parse_car(cv)
            rnd = re.match(r"(\d+)/(\d+)", snap["race"]["round"] or "")
            left = int(rnd.group(2)) - int(rnd.group(1)) + 1 if rnd else None
            gaps = [a for a in car["attrs"] if a["gap"] is not None and a["gap"] > 0]
            rec_research = max(gaps, key=lambda a: a["gap"])["key"] if gaps else None
            dp_targets = sorted([a for a in gaps if not a["research"]], key=lambda a: -a["gap"])[:3]
            car["advice"] = {"racesLeft": left, "researchBest": rec_research,
                             "researchOk": rec_research in car["research"] if rec_research else True,
                             "dpTargets": [a["key"] for a in dp_targets]}
            c["design"] = car
            pri, sec, exc = (self.attr_list("car_priority"), self.attr_list("car_secondary"), self.attr_list("car_excluded"))
            dp_hq = next((int(b.get("level") or 0) for b in json.loads(hq.get("vars", {}).get("json") or "[]")
                          if str(b.get("name", "")).lower().startswith("dise")), 0) if hq else 0
            for a in car["attrs"]:
                a["role"] = "priority" if a["key"] in pri else "secondary" if a["key"] in sec else "excluded" if a["key"] in exc else "other"
            pg = [a for a in gaps if a["key"] in pri]
            car["advice"]["researchBest"] = max(pg, key=lambda a: a["gap"])["key"] if pg else rec_research
            car["advice"]["researchOk"] = car["advice"]["researchBest"] in car["research"]
            car["advice"]["dpTargets"] = [a["key"] for a in sorted([a for a in pg if a["key"] != car["advice"]["researchBest"]], key=lambda a: -a["gap"])]
            car["advice"]["excludedResearched"] = [k for k in car["research"] if k in exc]
            car["plan"] = FC.car_plan(car["attrs"], c["designPoints"], dp_hq, left, self.o["research_power"], pri, sec, exc)
            rec_research = car["advice"]["researchBest"]
            if c["designPoints"] and left is not None and left <= 2:
                alerts.append(("warn", f"Quedan {left} carrera(s): gasta los {c['designPoints']} puntos de diseño antes de la última o se perderán"))
            if rec_research and rec_research not in car["research"]:
                g_ = next((a["gap"] for a in car["attrs"] if a["key"] == rec_research), 0)
                alerts.append(("info", f"Investigación (tus prioridades): la mayor diferencia está en {ATTR_ES[rec_research]} "
                                       f"(−{g_:.0f}); ahora investigas {', '.join(ATTR_ES[k] for k in car['research']) or 'nada'}. "
                                       f"Cámbialo tú si quieres: el bot nunca toca el diseño."))
            for k in car["advice"].get("excludedResearched", []):
                alerts.append(("warn", f"Estás investigando {ATTR_ES[k]}, que marcaste como excluido"))
            ch = self.s["carHist"]
            rid = str(rv.get("raceId") or "")
            if not ch or ch[-1].get("raceId") != rid:
                ch.append({"ts": now, "raceId": rid, "mine": {a["key"]: a["mine"] for a in car["attrs"]},
                           "max": {a["key"]: a["max"] for a in car["attrs"]}, "rank": car["rank"]})
                self.s["carHist"] = ch[-60:]
        except Exception:
            log.exception("diseño")
        if c["condition"] is not None and c["condition"] < 85:
            alerts.append(("warn", f"Condición del monoplaza {c['condition']:.0f}% → reparar"))
        if c["engine"] is not None and c["engine"] < 50:
            alerts.append(("warn", f"Motor al {c['engine']:.0f}% → reemplazar"))
        if c["designPoints"]:
            tg = (c.get("design") or {}).get("advice", {}).get("dpTargets") or []
            alerts.append(("info", f"{c['designPoints']} puntos de diseño sin gastar" +
                           (f" → recomendado: {', '.join(ATTR_ES[k] for k in tg)}" if tg else "")))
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
        snap["finance"]["lastRace"] = {k: num(str(fv.get("d" + k, "")).replace(",", "")) for k in FIN_KEYS}
        snap["finance"]["lastRace"]["Total"] = sum(v for k, v in snap["finance"]["lastRace"].items() if k != "Total" and v)
        snap["finance"]["season"] = {k: num(str(fv.get("s" + k, "")).replace(",", "")) for k in FIN_KEYS}
        fh = self.s["finHist"]
        if not fh or now - fh[-1]["ts"] > 3 * 3600:
            fh.append({"ts": now, "balance": snap["balance"], "tokens": snap["tokens"]})
            self.s["finHist"] = fh[-500:]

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
                     "ch": mean([c["health"] for c in crew]) if crew else None, "chs": [c["health"] for c in crew],
                     "cps": [c["progress"] for c in crew]})
        self.s["history"] = [x for x in hist if now - x["ts"] < 7 * 86400][-700:]

    # ── aprendizaje ──
    @staticmethod
    def wf(tw):
        return 0.5 + (tw if isinstance(tw, (int, float)) else 0.5)

    def analyse_race(self, race_id, deep=True, top=3):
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
                if x["pos"] <= top and x["detailId"] and not x["mine"]:
                    out["top"].append({**x, "detail": parse_detail(self.igp.fetch(f"d=resultDetail&id={x['detailId']}").get("vars", {}).get("results"))})
        return out

    def learn_from(self, a):
        if not a or not a.get("myDetail"):
            return
        tw = self.s["ratings"].get(str(a["raceId"]), {}).get("tw")
        src = [a["myDetail"]] + [t["detail"] for t in a.get("top", []) if t.get("detail")]
        self.s["learn"][str(a["raceId"])] = {
            "tw": tw, "ts": time.time(),
            "stints": [{"c": s["c"], "wear": s["wear"], "delta": s["delta"], "n": s["n"], "decline": s.get("decline"),
                        "tyres": s.get("tyres") if d is a["myDetail"] else None}
                       for d in src for s in d["stints"] if s["c"] in DRY and s["n"] >= 3 and s.get("wear") and s["wear"] > 0],
            "pitLoss": [x for d in src for x in d["pitLoss"]]}
        keep = sorted(self.s["learn"], key=lambda k: -self.s["learn"][k]["ts"])[:60]
        self.s["learn"] = {k: self.s["learn"][k] for k in keep}

    def model(self, tw):
        L = list(self.s["learn"].values())
        wear, delta, src = {}, {}, {}
        dM = [s["delta"] for r in L for s in r["stints"] if s["c"] == "M" and s["delta"] is not None]
        decline, w1 = {}, {}
        for c in DRY:
            w = [s["wear"] / self.wf(r["tw"]) for r in L for s in r["stints"] if s["c"] == c]
            dc = [s["decline"] for r in L for s in r["stints"] if s["c"] == c and s.get("decline") is not None]
            nn = [s.get("n") for r in L for s in r["stints"] if s["c"] == c and s.get("n")]
            decline[c] = median(dc) if len(dc) >= 2 else DEFAULT_DECLINE
            nref = median(nn) if nn else 10
            d = [s["delta"] for r in L for s in r["stints"] if s["c"] == c and s["delta"] is not None]
            wear[c] = (median(w) if len(w) >= 2 else DEFAULTS["wear"][c]) * self.wf(tw)
            delta[c] = median(d) - median(dM) if len(d) >= 2 and len(dM) >= 2 else DEFAULTS["delta"][c]
            src[c] = f"aprendido ({len(w)})" if len(w) >= 2 else "por defecto"
            # w = desgaste medio medido en tramos de ~nref vueltas → desgaste de la 1.ª vuelta
            w1[c] = wear[c] / max(0.5, 1 - decline[c] * (nref - 1) / 2)
        pl = [x for r in L for x in r["pitLoss"]]
        return {"wear": wear, "w1": w1, "decline": decline, "delta": delta, "src": src, "pitLoss": median(pl) if len(pl) >= 2 else DEFAULTS["pitLoss"],
                "pitSrc": f"aprendido ({len(pl)})" if len(pl) >= 2 else "por defecto"}

    def bootstrap(self):
        home = json.dumps(self.igp.fetch("p=home"))
        lg = re.search(r"p=league&id=(\d+)", home)
        if lg:
            league = json.dumps(self.igp.fetch(f"p=league&id={lg.group(1)}"))
            ids = list(dict.fromkeys(re.findall(r"d=result&id=(\d+)", league)))[-self.o["history_races"]:] if self.o["history_races"] else []
            known = {r["raceId"] for r in self.s["reports"]}
            n_rep = 0
            for i in ids:
                try:
                    a = self.analyse_race(i)
                    self.learn_from(a)
                    if a and a.get("me") and i not in known:
                        self.s["reports"].append(self.make_report(a))
                        n_rep += 1
                except Exception as e:
                    log.warning("bootstrap %s: %s", i, e)
            self.s["reports"].sort(key=lambda r: -int(r["raceId"]))
            self.s["reports"] = self.s["reports"][:40]
            if ids and not self.s["lastReported"]:
                self.s["lastReported"] = ids[-1]
            self.event("info", f"Aprendizaje inicial con {len(ids)} carreras ({n_rep} informes históricos)")
        self.s["bootstrapped"] = True
        self.s["bootV"] = 3

    # ── aprendizaje por circuito ──
    def track_prepare(self, track_id, name, budget=3):
        """Descarga poco a poco tus carreras anteriores en este circuito (y las del top 5) para aprender de él."""
        if not track_id:
            return
        tid = str(track_id)
        td = self.s["trackData"].setdefault(tid, {"name": name, "races": {}, "fetched": 0, "pending": []})
        td["name"] = name or td.get("name")
        if time.time() - td.get("fetched", 0) > 12 * 3600:
            c = self.igp.fetch(f"d=circuit&id={tid}").get("vars", {})
            m = re.search(r"([\d.]+)\s*km", txt(c.get("info")))
            if m:
                td["length"] = float(m.group(1))
            ids = list(dict.fromkeys(re.findall(r"d=result&id=(\d+)", str(c.get("history", "")))))
            for i in [k for k, r in td["races"].items() if not r.get("drivers") or "laps_total" not in (r["drivers"] or [{}])[0]]:
                td["races"].pop(i, None)          # formato antiguo o vacío → volver a descargar
            td["pending"] = [i for i in ids if i not in td["races"]]
            td["fetched"] = time.time()
        done = 0
        while td["pending"] and done < budget:
            rid = td["pending"].pop(0)
            try:
                self.track_add_race(tid, self.analyse_race(rid, deep=True, top=5))
            except Exception as e:
                log.warning("circuito %s carrera %s: %s", tid, rid, e)
            done += 1
        if done:
            self.global_regression()
        keep = sorted(self.s["trackData"], key=lambda k: -max([0] + [r.get("ts", 0) for r in self.s["trackData"][k]["races"].values()]))[:8]
        self.s["trackData"] = {k: self.s["trackData"][k] for k in keep}

    def track_add_race(self, tid, a):
        if not a:
            return
        td = self.s["trackData"].setdefault(str(tid), {"name": a["name"], "races": {}, "fetched": 0, "pending": []})
        drivers = []
        for x in ([{**a["me"], "detail": a.get("myDetail"), "mine": True}] if a.get("me") and a.get("myDetail") else []) + \
                 [{**t, "mine": False} for t in a.get("top", []) if not t.get("mine")]:
            d = x.get("detail") or {}
            if not d.get("stints") or not [s for s in d["stints"] if s["c"]]:
                continue
            drivers.append({"pos": x["pos"], "driver": x["driver"], "team": x.get("team"), "mine": x["mine"], "pits": x.get("pits"),
                            "stints": [{"c": s["c"], "n": s["n"], "tyres": s.get("tyres") or []} for s in d["stints"]],
                            "laps_total": sum(s["n"] for s in d["stints"]),
                            "pitLoss": d.get("pitLoss", []), "fuelPerLap": d.get("fuelPerLap"),
                            "laps": d.get("cleanLaps", [])[:80]})
        mine = next((d for d in drivers if d["mine"]), None)
        td["races"][str(a["raceId"])] = {"ts": time.time(), "name": a["name"], "drivers": drivers,
                                          "fuelPerLap": mine["fuelPerLap"] if mine else None,
                                          "laps": max([sum(s["n"] for s in d["stints"]) for d in drivers] or [0])}

    def global_regression(self):
        races = [d["laps"] for t in self.s["trackData"].values() for r in t["races"].values() for d in r["drivers"] if d.get("laps")]
        self.s["globalReg"] = ST.lap_regression(races)

    # ── 6 · calculadora de paradas ──
    def plan_strategies(self, laps, m, need_two, practice):
        def max_laps(c):
            pl = num((practice or {}).get(c))
            if pl and pl > 0:
                return int(pl)
            n = 0
            while n < 120 and 100 - stint_wear(m["w1"][c], m["decline"][c], n + 1) >= self.o["min_tyre_end"]:
                n += 1
            return n

        def end_of(c, n):
            pl = num((practice or {}).get(c))
            if pl and pl > 0:
                return round(100 - n * 100 / pl)
            return round(100 - stint_wear(m["w1"][c], m["decline"][c], n))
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
                res.append({"stops": stops, "stints": [{"c": s["c"], "n": s["n"], "end": end_of(s["c"], s["n"])} for s in st], "time": t})
        res.sort(key=lambda r: r["time"])
        best = res[0]["time"] if res else 0
        for r in res:
            r["gap"] = round(r["time"] - best, 1)
            r["label"] = "→".join(f"{s['c']}{s['n']}" for s in r["stints"])
        return res[:5]

    def strategy(self, v, race_ts):
        laps = int(num(v.get("raceLaps")) or 0)
        tw, fc = bar_pct(v.get("tyreWear")), bar_pct(v.get("fuelConsumption"))
        tid = str(v.get("trackId") or v.get("raceTrackId") or "")
        name = re.sub(r"\s*\(.*$", "", txt(v.get("raceName")))
        if v.get("raceId"):
            self.s["ratings"][str(v["raceId"])] = {"tw": tw, "fc": fc, "name": txt(v.get("raceName")), "trackId": tid}
        h = (race_ts - time.time()) / 3600
        if tid and 0 < h <= max(72, self.o["strategy_from_h"]):
            try:
                self.track_prepare(tid, name)
            except Exception:
                log.exception("circuito")
        if not laps or not (0 < h <= self.o["strategy_from_h"]):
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
        gm = self.model(tw)
        td = self.s["trackData"].get(tid, {})
        tm = ST.TrackModel(td, {"w1": gm["w1"], "decline": gm["decline"], "pitLoss": gm["pitLoss"],
                                "reg": self.s.get("globalReg")}, tw)
        if practice:   # vida real de práctica (vueltas hasta gastado) → manda sobre lo aprendido
            for c, life in practice.items():
                lv = num(life)
                if c in tm.w1 and lv:
                    tm.w1[c] = 100 / lv
                    tm.decline[c] = 0.0
                    tm.src[c] = "práctica"
        fpl_pred = num(v.get("d1FuelPrediction")) or 0
        fpl = max(fpl_pred, tm.fuel_track or 0) or fpl_pred or 2.0
        margin = fpl * self.o["fuel_margin_laps"]
        need_two = str(rules.get("two_tyres")) == "1"
        self._ctx = {"tm": tm, "laps": laps, "need_two": need_two, "fpl": fpl, "margin": margin, "race": txt(v.get("raceName"))}
        plans = ST.optimise(tm, laps, need_two, self.o["min_tyre_end"], self.o["max_stops"], fpl, margin)
        fl = str(v.get("d1FuelOrLaps", ""))
        pits = int(num(v.get("d1Pits")) or 0)
        lap_list = [int(x) for x in re.findall(r'name="laps\d"[^>]*value="(\d+)"', fl)]
        fuel1 = num((re.search(r'name="fuel1"[^>]*value="(\d+)"', fl) or [None, None])[1])
        mine = [{"c": v.get(f"d1s{i}Tyre"), "n": lap_list[i - 1] if i - 1 < len(lap_list) else 0} for i in range(1, pits + 2)]
        for st_ in mine:
            st_["end"] = max(0, round(tm.tyre_after(st_["c"], st_["n"]))) if st_["c"] in tm.w1 else None
        mine_ok = all(st_["c"] in tm.w1 for st_ in mine)
        mine_t, mine_prof = tm.simulate([x for x in mine if x["n"]], laps, fpl, margin) if mine_ok else (None, [])
        fuel_need = laps * fpl + margin
        issues = []
        if sum(x["n"] for x in mine) < laps:
            issues.append(f"tus tramos suman {sum(x['n'] for x in mine)} vueltas de {laps}")
        issues += [f"{x['c']}{x['n']} acabaría al ~{x['end']}%" for x in mine if x["end"] is not None and x["end"] < self.o["min_tyre_end"]]
        if str(rules.get("refuelling")) != "1" and fuel1 and fuel1 < fuel_need - margin:
            issues.append(f"combustible {fuel1:.0f} L < necesario ~{fuel_need - margin:.0f} L (sin margen)")
        if need_two and len({x["c"] for x in mine}) < 2:
            issues.append("debes usar 2 compuestos")
        push = re.search(r'<option value="\d+" selected>([^<]+)', str(v.get("d1PushLevel", "")))
        podium = []
        for rid, r in sorted(td.get("races", {}).items(), key=lambda kv: -int(kv[0]))[:10]:
            for d in r["drivers"]:
                if d["pos"] <= 3 or d["mine"]:
                    podium.append({"raceId": rid, "pos": d["pos"], "driver": d["driver"], "mine": d["mine"],
                                   "plan": "→".join(f"{x['c']}{x['n']}" for x in d["stints"]), "stops": max(0, len(d["stints"]) - 1)})
        win_stops = [p["stops"] for p in podium if p["pos"] == 1]
        if v.get("raceId"):
            self.s["predictions"][str(v["raceId"])] = {"ts": time.time(), "stints": [dict(x) for x in mine],
                                                      "best": plans[0]["label"] if plans else None}
            self.s["predictions"] = {k: self.s["predictions"][k] for k in sorted(self.s["predictions"])[-20:]}
        best = plans[0] if plans else None
        return {"race": txt(v.get("raceName")), "trackId": tid, "laps": laps, "tyreWear": tw, "fuelRating": fc,
                "practice": bool(practice), "rules": rules,
                "track": {"name": td.get("name") or name, "length": td.get("length"), "races": len(td.get("races", {})),
                          "pending": len(td.get("pending", [])), "stints": sum(tm.nw.values()), "laps": tm.nlaps},
                "model": {"wear": {c: round(tm.w1[c], 2) for c in DRY}, "decline": {c: round(tm.decline[c], 4) for c in DRY},
                          "delta": {c: round(tm.delta[c], 2) for c in DRY}, "kWear": round(tm.k_wear, 4),
                          "kFuel": round(tm.k_fuel, 4), "pitLoss": round(tm.pit_loss, 1), "src": tm.src,
                          "regSrc": tm.reg_src, "pitSrc": tm.src.get("pit"), "maxLaps": {c: tm.max_laps(c, self.o["min_tyre_end"]) for c in DRY}},
                "fuel": {"predGame": fpl_pred, "learned": round(tm.fuel_track, 3) if tm.fuel_track else None, "nLearned": tm.nfuel,
                         "used": round(fpl, 3), "margin": round(margin, 1), "need": round(fuel_need, 1),
                         "perKm": round(fpl / td["length"], 3) if td.get("length") else None},
                "plans": [{k: x[k] for k in ("stops", "stints", "gap", "label", "minEnd", "profile")} for x in plans],
                "typStint": tm.typ_stint, "stopsTried": plans[0]["stopsRange"] if plans else None,
                "diag": ST.diagnose(tm, laps, self.o["min_tyre_end"]) if not plans else None,
                "bestProfile": best["profile"] if best else [], "mineProfile": mine_prof,
                "fuelNeeded": round(fuel_need, 1), "fuelPerLap": round(fpl, 2),
                "podium": podium[:15], "winStops": med_int(win_stops),
                "tuya": {"stints": mine, "label": "→".join(f"{x['c']}{x['n']}" for x in mine), "fuel": fuel1,
                         "push": push.group(1) if push else None,
                         "vsBest": round(mine_t - best["time"], 1) if best and mine_t is not None and not issues else None,
                         "issues": list(dict.fromkeys(issues))}}

    # ── 7 · informe post-carrera ──
    def make_report(self, a, champ=None):
        me, rows, d = a["me"], a["rows"], a.get("myDetail") or {}
        ranked = sorted([r for r in rows if math.isfinite(r["best"])], key=lambda r: r["best"])
        gap = re.match(r"^\+\s*([\d:.]+)$", me["time"] or "")
        gap_s = secs(gap.group(1)) if gap else (0.0 if me["pos"] == 1 else None)
        best_gap = ((me["best"] - ranked[0]["best"]) / ranked[0]["best"] * 100) if ranked and math.isfinite(me["best"]) else None
        pred = self.s["predictions"].get(str(a["raceId"]))
        return {"raceId": str(a["raceId"]), "ts": time.time(), "name": a["name"], "pos": me["pos"], "of": len(rows),
                "pts": me["pts"], "quali": a["qMe"]["pos"] if a["qMe"] else None, "gap": me["time"], "gapSec": fin(gap_s),
                "winner": rows[0]["driver"] if rows else None, "best": me["bestTxt"],
                "bestRank": ranked.index(me) + 1 if me in ranked else None, "bestGapPct": fin(best_gap),
                "fastest": {"driver": ranked[0]["driver"], "time": ranked[0]["bestTxt"]} if ranked else None,
                "pits": me["pits"], "stints": [{k: v for k, v in s.items() if k != "tyres"} for s in d.get("stints", [])],
                "pitLoss": round(mean(d.get("pitLoss", [])), 1) if d.get("pitLoss") else None, "champ": champ,
                "pred": pred["stints"] if pred else None,
                "podium": [{"pos": t["pos"], "driver": t["driver"], "team": t["team"], "pits": t["pits"],
                            "plan": "→".join(f"{s['c']}{s['n']}" for s in t["detail"]["stints"])} for t in a.get("top", [])]}

    def report_check(self):
        home = json.dumps(self.igp.fetch("p=home"))
        m = re.search(r"d=result&id=(\d+)", home)
        if not m or self.s["lastReported"] == m.group(1):
            return
        a = self.analyse_race(m.group(1))
        if not a or not a["me"]:
            return
        self.learn_from(a)
        me, rows = a["me"], a["rows"]
        champ = None
        lg = re.search(r"p=league&id=(\d+)", home)
        if lg:
            st = self.igp.fetch(f"p=league&id={lg.group(1)}").get("vars", {}).get("condensedStandings")
            row = soup(st).select_one("tr.myTeam")
            if row:
                champ = {"pos": int(num(txt(row)) or 0), "pts": num(re.findall(r"\d+", txt(row))[-1]) if re.findall(r"\d+", txt(row)) else None}
        rep = self.make_report(a, champ)
        tid = self.s["ratings"].get(str(a["raceId"]), {}).get("trackId")
        if tid:
            try:
                self.track_add_race(tid, self.analyse_race(a["raceId"], deep=True, top=5))
                self.global_regression()
            except Exception:
                log.exception("circuito tras carrera")
        self.s["reports"] = [r for r in self.s["reports"] if r["raceId"] != rep["raceId"]]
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
                                                  "race_margin_min", "spare_ticks", "min_tyre_end", "strategy_from_h",
                                                  "research_power", "season_reset_pct", "fuel_margin_laps", "skill_focus_order")},
                "carRoles": {"priority": self.attr_list("car_priority"), "secondary": self.attr_list("car_secondary"),
                             "excluded": self.attr_list("car_excluded")},
                "groupNames": GROUP_ES, "attrNames": ATTR_ES, "statNames": STAT_ES, "finNames": FIN_ES,
                "gains": s["gains"][-600:], "statHist": s["statHist"][-400:], "util": s["util"],
                "finHist": s["finHist"], "carHist": s["carHist"], "tyreCurves": self.tyre_curves(),
                "now": time.time()}

    def tyre_curves(self):
        """Neumático restante medio por vuelta del tramo, por compuesto (tus carreras)."""
        acc = {}
        for r in self.s["learn"].values():
            for st in r["stints"]:
                if st.get("tyres") and st["c"] in DRY:
                    for i, t in enumerate(st["tyres"]):
                        acc.setdefault(st["c"], {}).setdefault(i, []).append(t)
        return {c: {"n": max(len(v) for v in d.values()), "pts": [round(mean(d[i]), 1) for i in sorted(d) if len(d[i]) >= 1][:40]}
                for c, d in acc.items()}
