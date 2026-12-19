"""Calculadora avanzada: aprende por circuito (combustible, desgaste, ritmo, boxes) y simula estrategias vuelta a vuelta."""
import math
import statistics
from itertools import combinations_with_replacement

DRY = ["SS", "S", "M", "H"]
DEF = {"w1": {"SS": 9.5, "S": 7.8, "M": 6.2, "H": 5.2}, "decline": 0.01,
       "delta": {"SS": -0.8, "S": -0.4, "M": 0.0, "H": 0.4}, "kWear": 0.02, "kFuel": 0.03, "pitLoss": 20.0}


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


def lap_regression(races):
    """Tiempo de vuelta (respecto a la mediana de su carrera) ~ compuesto + desgaste + combustible.
    Si un coeficiente físico sale imposible, se fija al valor por defecto y se reajusta el resto."""
    rows = []
    for laps in races:
        ts = [l["t"] for l in laps]
        if len(ts) < 6:
            continue
        m = med(ts)
        for l in laps:
            if l["c"] not in DRY or l["tyre"] is None or l["fuel"] is None:
                continue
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
        for c in DRY:
            ws = [wear_from_stint(s["tyres"]) for s in stints if s["c"] == c]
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
        reg = lap_regression(laps)
        greg = self.g.get("reg") or {}
        self.reg_src = "circuito" if reg else ("global" if greg else "por defecto")
        reg = reg or greg or {}
        self.delta = {c: (reg.get("delta", {}).get(c) if reg.get("present", {}).get(c, 0) >= 15 else None) for c in DRY}
        for c in DRY:
            if self.delta[c] is None:
                self.delta[c] = (greg.get("delta", {}) or {}).get(c, DEF["delta"][c]) if greg.get("present", {}).get(c, 0) >= 15 else DEF["delta"][c]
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

    def simulate(self, stints, laps_total, fuel_per_lap, fuel_margin):
        """Tiempo relativo total + perfil vuelta a vuelta."""
        fuel = laps_total * fuel_per_lap + fuel_margin
        t, prof, lap = 0.0, [], 0
        for i, s in enumerate(stints):
            for k in range(1, s["n"] + 1):
                lap += 1
                tyre = self.tyre_after(s["c"], k)
                t += self.delta[s["c"]] + self.k_wear * (100 - tyre) + self.k_fuel * fuel
                prof.append({"lap": lap, "c": s["c"], "tyre": round(tyre, 1), "fuel": round(fuel, 1)})
                fuel -= fuel_per_lap
            if i < len(stints) - 1:
                t += self.pit_loss
        return t, prof


def optimise(model, laps, need_two, min_end, max_stops, fuel_per_lap, fuel_margin):
    res = []
    for stops in range(0, max_stops + 1):
        for combo in combinations_with_replacement(DRY, stops + 1):
            if need_two and len(set(combo)) < 2:
                continue
            caps = {c: model.max_laps(c, min_end) for c in combo}
            if any(caps[c] < 1 for c in combo) or sum(caps[c] for c in combo) < laps:
                continue
            # reparto inicial proporcional a la vida de cada neumático
            tot = sum(caps[c] for c in combo)
            st = [{"c": c, "n": max(1, round(laps * caps[c] / tot))} for c in combo]
            diff = laps - sum(s["n"] for s in st)
            i = 0
            while diff and i < 500:
                j = i % len(st)
                if diff > 0 and st[j]["n"] < caps[st[j]["c"]]:
                    st[j]["n"] += 1; diff -= 1
                elif diff < 0 and st[j]["n"] > 1:
                    st[j]["n"] -= 1; diff += 1
                i += 1
            if diff:
                continue
            # orden: probar el más duro primero y el más blando primero, quedarse con el mejor
            best = None
            for order in (sorted(st, key=lambda s: -model.delta[s["c"]]), sorted(st, key=lambda s: model.delta[s["c"]])):
                cur = [dict(x) for x in order]
                tt, _ = model.simulate(cur, laps, fuel_per_lap, fuel_margin)
                improved = True
                while improved:                       # búsqueda local: mover vueltas entre tramos
                    improved = False
                    for a in range(len(cur)):
                        for b in range(len(cur)):
                            if a == b or cur[a]["n"] <= 1 or cur[b]["n"] >= caps[cur[b]["c"]]:
                                continue
                            cur[a]["n"] -= 1; cur[b]["n"] += 1
                            t2, _ = model.simulate(cur, laps, fuel_per_lap, fuel_margin)
                            if t2 < tt - 1e-6:
                                tt, improved = t2, True
                            else:
                                cur[a]["n"] += 1; cur[b]["n"] -= 1
                if best is None or tt < best[0]:
                    best = (tt, cur)
            tt, cur = best
            _, prof = model.simulate(cur, laps, fuel_per_lap, fuel_margin)
            ends = [round(model.tyre_after(s["c"], s["n"])) for s in cur]
            res.append({"stops": stops, "stints": [{"c": s["c"], "n": s["n"], "end": e} for s, e in zip(cur, ends)],
                        "time": tt, "minEnd": min(ends), "profile": prof})
    res.sort(key=lambda r: r["time"])
    seen, out = set(), []
    for r in res:
        key = tuple((s["c"], s["n"]) for s in r["stints"])
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    best = out[0]["time"] if out else 0
    for r in out:
        r["gap"] = round(r["time"] - best, 1)
        r["label"] = "→".join(f"{s['c']}{s['n']}" for s in r["stints"])
    return out[:6]
