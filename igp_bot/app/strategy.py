"""Calculadora avanzada: aprende por circuito (combustible, desgaste, ritmo, boxes) y simula estrategias vuelta a vuelta."""
import math
import statistics
from itertools import combinations_with_replacement

DRY = ["SS", "S", "M", "H"]
ALL = DRY + ["I", "W"]
DEF = {"w1": {"SS": 9.5, "S": 7.8, "M": 6.2, "H": 5.2, "I": 5.0, "W": 4.0}, "decline": 0.01,
       "delta": {"SS": -0.8, "S": -0.4, "M": 0.0, "H": 0.4, "I": 3.0, "W": 5.0}, "kWear": 0.02, "kFuel": 0.03, "pitLoss": 20.0}


def med(a):
    a = [x for x in a if isinstance(x, (int, float)) and math.isfinite(x)]
    return statistics.median(a) if a else None


def _solve(A, b):
    """Resolución por Gauss con pivoteo (sistemas pequeños)."""
    n = len(b)
    M = [row[:] + [b[i]] for i, row in enumerate(A)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(M[r][c]))
        if abs(M[p][c]) < 1e-9:
            return None
        M[c], M[p] = M[p], M[c]
        for r in range(n):
            if r != c:
                f = M[r][c] / M[c][c]
                for k in range(c, n + 1):
                    M[r][k] -= f * M[c][k]
    return [M[i][n] / M[i][i] for i in range(n)]


def _fit(X, y):
    k = len(X[0])
    A = [[sum(r[i] * r[j] for r in X) for j in range(k)] for i in range(k)]
    bb = [sum(r[i] * yy for r, yy in zip(X, y)) for i in range(k)]
    for i in range(1, k):
        A[i][i] += 1e-3                      # regularización mínima
    return _solve(A, bb)


def lap_regression(races, fill=None):
    """Tiempo de vuelta (respecto a la mediana de su carrera) ~ compuesto + desgaste + combustible.
    Si un coeficiente físico sale imposible, se fija al valor por defecto y se reajusta el resto."""
    rows = []
    for laps in races:
        ts = [l["t"] for l in laps]
        if len(ts) < 6:
            continue
        m = med(ts)
        for l in laps:
            if l["c"] not in DRY:
                continue
            if l.get("tyre") is None or l.get("fuel") is None:
                if not fill or not l.get("age") or not l.get("lap"):
                    continue
                l = dict(l)
                if l.get("tyre") is None:
                    w1 = fill["w1"].get(l["c"], DEF["w1"][l["c"]])
                    l["tyre"] = max(0.0, 100 - w1 * l["age"])
                if l.get("fuel") is None:
                    l["fuel"] = max(0.0, (fill["laps"] - l["lap"] + 1) * fill["fpl"])
            dev = l["t"] - m
            if abs(dev) <= 6:                # fuera vueltas anómalas (tráfico, incidentes)
                rows.append((l["c"], 100 - l["tyre"], l["fuel"], dev))
    if len(rows) < 40:
        return None
    kw = kf = None
    for _ in range(3):
        X, y = [], []
        for c, w, f, d in rows:
            yy = d - (kw * w if kw is not None else 0) - (kf * f if kf is not None else 0)
            x = [1.0, c == "SS", c == "S", c == "H"]
            if kw is None:
                x.append(w)
            if kf is None:
                x.append(f)
            X.append(x)
            y.append(yy)
        sol = _fit(X, y)
        if not sol:
            return None
        i = 4
        fw = sol[i] if kw is None else kw
        i += 1 if kw is None else 0
        ff = sol[i] if kf is None else kf
        ok = True
        if kw is None and not (0 <= fw <= 0.15):
            kw, ok = DEF["kWear"], False
        if kf is None and not (0 <= ff <= 0.2):
            kf, ok = DEF["kFuel"], False
        if ok:
            kw, kf = fw, ff
            break
    _, dSS, dS, dH = sol[:4]
    present = {"SS": sum(1 for r in rows if r[0] == "SS"), "S": sum(1 for r in rows if r[0] == "S"),
               "M": sum(1 for r in rows if r[0] == "M"), "H": sum(1 for r in rows if r[0] == "H")}
    delta = {"SS": dSS, "S": dS, "M": 0.0, "H": dH}
    for c in DRY:                                # diferencias imposibles → sin dato de ese compuesto
        if abs(delta[c]) > 2.5:
            present[c] = 0
    return {"delta": delta, "kWear": kw, "kFuel": kf, "n": len(rows), "present": present}


def wear_from_stint(tyres):
    """Desgaste de la 1.ª vuelta y caída relativa por vuelta (regresión) de un tramo."""
    w, prev = [], 100.0
    for t in tyres:
        if t is None:
            return None
        w.append(prev - t)
        prev = t
    if len(w) < 3:
        return None
    n = len(w)
    mx, my = (n - 1) / 2, sum(w) / n
    den = sum((i - mx) ** 2 for i in range(n))
    slope = sum((i - mx) * (v - my) for i, v in enumerate(w)) / den if den else 0
    w1 = my - slope * mx
    if w1 <= 0:
        return None
    return {"w1": w1, "decline": max(0.0, min(0.05, -slope / w1)), "n": n}


class TrackModel:
    """Modelo de un circuito: mezcla datos del propio circuito con el global, según la cantidad de cada uno."""

    def __init__(self, track, global_model, tw):
        self.t = track or {}
        self.g = global_model or {}
        self.tw = tw if isinstance(tw, (int, float)) else 0.5
        self.src = {}
        self._build()

    def _build(self):
        stints = [s for r in self.t.get("races", {}).values() for d in r.get("drivers", []) for s in d.get("stints", [])]
        self.w1, self.decline, self.nw = {}, {}, {}
        self.typ_stint = {c: med([s["n"] for s in stints if s["c"] == c]) for c in ALL}
        self.typ_stint = {c: v for c, v in self.typ_stint.items() if v}
        for c in ALL:
            ws = [wear_from_stint(s["tyres"]) for s in stints if s["c"] == c and s.get("tyres")]
            ws = [w for w in ws if w]
            g = self.g.get("w1", {}).get(c)
            gdec = self.g.get("decline", {}).get(c, DEF["decline"])
            if ws:
                local = med([w["w1"] for w in ws])
                ldec = med([w["decline"] for w in ws])
                k = min(1.0, len(ws) / 4)                     # 4+ tramos en el circuito → confianza plena
                base = g if g else DEF["w1"][c] * (0.5 + self.tw)
                self.w1[c] = k * local + (1 - k) * base
                self.decline[c] = k * ldec + (1 - k) * gdec
                self.src[c] = f"circuito ({len(ws)} tramos)"
            else:
                self.w1[c] = g if g else DEF["w1"][c] * (0.5 + self.tw)
                self.decline[c] = gdec
                self.src[c] = "global" if g else "por defecto"
            self.nw[c] = len(ws)
        # combustible
        fpl = [r.get("fuelPerLap") for r in self.t.get("races", {}).values() if r.get("fuelPerLap")]
        self.fuel_track = med(fpl)
        self.nfuel = len(fpl)
        # pérdida en boxes
        pl = [x for r in self.t.get("races", {}).values() for d in r.get("drivers", []) for x in d.get("pitLoss", [])]
        self.pit_loss = med(pl) if len(pl) >= 2 else (self.g.get("pitLoss") or DEF["pitLoss"])
        self.src["pit"] = f"circuito ({len(pl)})" if len(pl) >= 2 else "global"
        # ritmo: regresión local si hay datos, si no global
        laps = [d["laps"] for r in self.t.get("races", {}).values() for d in r.get("drivers", []) if d.get("laps")]
        nl = med([r.get("laps") for r in self.t.get("races", {}).values() if r.get("laps")]) or 50
        reg = lap_regression(laps, {"w1": self.w1, "fpl": self.fuel_track or 1.6, "laps": nl})
        greg = self.g.get("reg") or {}
        self.reg_src = "circuito" if reg else ("global" if greg else "por defecto")
        reg = reg or greg or {}
        self.delta = {c: (reg.get("delta", {}).get(c) if reg.get("present", {}).get(c, 0) >= 15 else None) for c in ALL}
        for c in ALL:
            if self.delta[c] is None:
                gd = (greg.get("delta", {}) or {}).get(c)
                self.delta[c] = gd if gd is not None and greg.get("present", {}).get(c, 0) >= 15 else DEF["delta"][c]
        self.k_wear = reg.get("kWear") if reg.get("kWear") is not None else (greg.get("kWear") if greg.get("kWear") is not None else DEF["kWear"])
        self.k_fuel = reg.get("kFuel") if reg.get("kFuel") is not None else (greg.get("kFuel") if greg.get("kFuel") is not None else DEF["kFuel"])
        self.nlaps = reg.get("n", 0)

    def tyre_after(self, c, n):
        w1, a = self.w1[c], self.decline[c]
        return 100 - w1 * n * (1 - a * (n - 1) / 2)

    def max_laps(self, c, min_end):
        n = 0
        while n < 150 and self.tyre_after(c, n + 1) >= min_end and (1 - self.decline[c] * n) > 0.2:
            n += 1
        return n

    def age_for(self, c, tyre_pct):
        """Vueltas equivalentes de uso para un neumático que está al tyre_pct %."""
        n = 0.0
        while n < 150 and self.tyre_after(c, n + 0.1) > tyre_pct:
            n += 0.1
        return n

    def simulate(self, stints, laps_total, fuel_per_lap, fuel_margin, fuel_start=None, lap0=0):
        """Tiempo relativo total + perfil vuelta a vuelta."""
        fuel = fuel_start if fuel_start is not None else laps_total * fuel_per_lap + fuel_margin
        t, prof, lap = 0.0, [], lap0
        for i, s in enumerate(stints):
            off = s.get("off", 0)
            for k in range(1, s["n"] + 1):
                lap += 1
                tyre = self.tyre_after(s["c"], off + k)
                t += self.delta[s["c"]] + self.k_wear * (100 - tyre) + self.k_fuel * fuel
                prof.append({"lap": lap, "c": s["c"], "tyre": round(tyre, 1), "fuel": round(fuel, 1)})
                fuel -= fuel_per_lap
            if i < len(stints) - 1:
                t += self.pit_loss
        return t, prof


def optimise(model, laps, need_two, min_end, max_stops, fuel_per_lap, fuel_margin, cons=None):
    """Busca las mejores estrategias. cons (opcional, del planificador interactivo):
    seq: [compuesto|None por tramo] · lapsFixed: [n|None] · minEnd: {c: %} · stops: n
    prefStart: c · prefMode: 'prefer'|'force' · allowed: [c] · start: {lap, c, tyre, fuel} (modo carrera)."""
    cons = cons or {}
    me = {c: float(cons.get("minEnd", {}).get(c, min_end)) for c in ALL}
    allowed = [c for c in (cons.get("allowed") or DRY) if c in ALL]
    start = cons.get("start") or None
    done = int(start.get("lap", 0)) if start else 0
    remaining = laps - done
    if remaining <= 0:
        return []
    off0, fuel0 = 0.0, None
    if start and start.get("c") in ALL:
        off0 = model.age_for(start["c"], float(start.get("tyre", 100)))
        if start.get("fuel") not in (None, ""):
            fuel0 = float(start["fuel"])

    def cap(c, first=False):
        n, off = 0, (off0 if first and start else 0)
        while n < 150 and model.tyre_after(c, off + n + 1) >= me[c] and (1 - model.decline[c] * (off + n)) > 0.2:
            n += 1
        return n

    seq = [c if c in ALL else None for c in (cons.get("seq") or [])] or None
    if seq and all(c is None for c in seq):
        seq = None            # todo «libre»: se trata como sin secuencia
    fixed = cons.get("lapsFixed") or []
    if seq:
        stops_range = [len(seq) - 1]
    elif cons.get("stops") not in (None, "", "auto"):
        stops_range = [int(cons["stops"])]
    else:
        best_cap = max([cap(c) for c in allowed] or [0])
        if best_cap < 1:
            return []
        s_min = max(0, math.ceil(remaining / best_cap) - 1)
        stops_range = list(range(s_min, min(s_min + 3, 10) + 1))
        if max_stops is not None:
            stops_range = [x for x in stops_range if x <= max(max_stops, s_min)] or [s_min]

    def combos_for(stops):
        n = stops + 1
        if seq or start:
            base = (seq or []) + [None] * n
            opts = []
            for i in range(n):
                if i == 0 and start and start.get("c") in ALL:
                    opts.append([start["c"]])
                elif base[i] in ALL:
                    opts.append([base[i]])
                else:
                    opts.append(allowed)
            # los huecos libres se rellenan con combinaciones (no permutaciones) ordenadas de duro a blando
            free_idx = [i for i, o in enumerate(opts) if len(o) > 1]
            out = []
            for fill in combinations_with_replacement(allowed, len(free_idx)):
                fill = sorted(fill, key=lambda c: -model.delta[c])
                c = [o[0] if len(o) == 1 else None for o in opts]
                for i, v in zip(free_idx, fill):
                    c[i] = v
                out.append(c)
            return [(c, True) for c in out]
        res = []
        for combo in combinations_with_replacement(allowed, n):
            orders = {tuple(sorted(combo, key=lambda c: -model.delta[c])), tuple(sorted(combo, key=lambda c: model.delta[c]))}
            ps = cons.get("prefStart")
            if ps in combo:
                rest = list(combo); rest.remove(ps)
                orders.add(tuple([ps] + sorted(rest, key=lambda c: -model.delta[c])))
            res += [(list(o), False) for o in orders]
        return res

    results = []
    for stops in stops_range:
        for combo, fixed_order in combos_for(stops):
            if need_two and len(set(combo)) < 2 and not (start and cons.get("twoDone", True)):
                continue
            caps = [cap(c, i == 0) for i, c in enumerate(combo)]
            fx = [(int(fixed[i]) if i < len(fixed) and fixed[i] not in (None, "") else None) for i in range(len(combo))]
            if any(f is not None and f > caps[i] for i, f in enumerate(fx)):
                continue
            if any(c < 1 for c in caps) or sum(f if f is not None else caps[i] for i, f in enumerate(fx)) < remaining:
                continue
            free = [i for i, f in enumerate(fx) if f is None]
            rest = remaining - sum(f for f in fx if f is not None)
            if (free and rest < len(free)) or (not free and rest != 0):
                continue
            st = [{"c": c, "n": fx[i] if fx[i] is not None else 1, "off": off0 if i == 0 and start else 0} for i, c in enumerate(combo)]
            if free:
                tot = sum(caps[i] for i in free)
                for i in free:
                    st[i]["n"] = max(1, min(caps[i], round(rest * caps[i] / tot)))
                diff = rest - sum(st[i]["n"] for i in free)
                k = 0
                while diff and k < 1000:
                    i = free[k % len(free)]
                    if diff > 0 and st[i]["n"] < caps[i]:
                        st[i]["n"] += 1; diff -= 1
                    elif diff < 0 and st[i]["n"] > 1:
                        st[i]["n"] -= 1; diff += 1
                    k += 1
                if diff:
                    continue
            tt, _ = model.simulate(st, remaining, fuel_per_lap, fuel_margin, fuel0, done)
            improved = True
            while improved and len(free) > 1:                 # búsqueda local entre tramos libres
                improved = False
                for a in free:
                    for b in free:
                        if a == b or st[a]["n"] <= 1 or st[b]["n"] >= caps[b]:
                            continue
                        st[a]["n"] -= 1; st[b]["n"] += 1
                        t2, _ = model.simulate(st, remaining, fuel_per_lap, fuel_margin, fuel0, done)
                        if t2 < tt - 1e-6:
                            tt, improved = t2, True
                        else:
                            st[a]["n"] += 1; st[b]["n"] -= 1
            _, prof = model.simulate(st, remaining, fuel_per_lap, fuel_margin, fuel0, done)
            ends = [round(model.tyre_after(x["c"], x["off"] + x["n"])) for x in st]
            pen = 0.0
            ps = cons.get("prefStart")
            if ps and not start and combo[0] != ps:
                if cons.get("prefMode") == "force":
                    continue
                pen = float(cons.get("prefPenalty", 3.0))
            fuel_need = remaining * fuel_per_lap
            results.append({"stops": stops, "stints": [{"c": x["c"], "n": x["n"], "end": e, "min": me[x["c"]]} for x, e in zip(st, ends)],
                            "time": tt, "rank": tt + pen, "penalty": pen, "minEnd": min(ends), "profile": prof,
                            "fuelShort": round(fuel_need - fuel0, 1) if fuel0 is not None and fuel0 < fuel_need else None})
    results.sort(key=lambda r: r["rank"])
    seen, out = set(), []
    for r in results:
        key = tuple((x["c"], x["n"]) for x in r["stints"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    best = min((r["time"] for r in out), default=0)
    for r in out:
        r["gap"] = round(r["time"] - best, 1)
        r["label"] = "→".join(f"{x['c']}{x['n']}" for x in r["stints"])
        r["stopsRange"] = stops_range
    return out[:8]


def diagnose(model, laps, min_end, cons=None):
    """Explica por qué no hay estrategia: vida máxima de cada compuesto con el mínimo pedido."""
    cons = cons or {}
    me = {c: float(cons.get("minEnd", {}).get(c, min_end)) for c in ALL}
    life = {c: model.max_laps(c, me[c]) for c in DRY}
    raw = cons.get("seq") or []
    msg = []
    best = max(life.values()) if life else 0
    if any(c in ALL for c in raw):
        tot = sum(model.max_laps(c, me[c]) if c in ALL else best for c in raw)
        msg.append(f"Con {len(raw)} tramos ({'→'.join(c if c in ALL else 'libre' for c in raw)}) se cubren como mucho {tot} de {laps} vueltas: añade tramos o baja el mínimo.")
    if best:
        msg.append(f"Vida máxima con tu mínimo: " + ", ".join(f"{c} {n} v" for c, n in life.items())
                   + f" → hacen falta al menos {math.ceil(laps / best) - 1} paradas.")
    return {"life": life, "messages": msg}
