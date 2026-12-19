"""Previsores: habilidades del piloto y plan de desarrollo del monoplaza (solo recomendaciones)."""
import math
import time

GROUPS = {"ability": ["Fast", "Slow", "Defending", "Attacking"],
          "mental": ["Composure", "Focus", "Morale", "Knowledge"],
          "physical": ["Stamina"]}
DEFAULT_GAIN_PER_BAR = 0.4      # % de habilidad por barra de progreso completada (observado en tu cuenta)
DAY = 86400


def learn_gain_per_bar(gains, p_gain):
    """Ganancia media por barra de progreso completada, a partir del historial de entrenamientos."""
    tot_gain = tot_bars = 0.0
    for g in gains:
        if g.get("type") != "drivers" or g.get("progressBefore") is None or g.get("progressAfter") is None:
            continue
        bars = round((g["progressBefore"] + g["n"] * p_gain - g["progressAfter"]) / 100)
        if bars <= 0:
            continue
        tot_bars += bars
        tot_gain += sum(x.get("change", 0) for x in g.get("gains", []))
    return (tot_gain / tot_bars, int(tot_bars)) if tot_bars >= 2 and tot_gain > 0 else (DEFAULT_GAIN_PER_BAR, int(tot_bars))


def skill_forecast(stats, atrophy, regen, cost, p_gain, util, gains, season_end_ts, reset_pct=10.0,
                   races_per_day=1.0, focus_mode="auto", horizon_days=240, season_days=20):
    """Simula día a día el entrenamiento automático y devuelve cuándo llega cada habilidad al 100 %."""
    gpb, nbars = learn_gain_per_bar(gains, p_gain)
    s = {k: float(v) for k, v in stats.items() if v is not None}
    if not s:
        return None
    iters_day = regen * 24 * util / max(1, cost)            # iteraciones de entreno por día
    pts_day = iters_day * p_gain / 100 * gpb                # % de habilidad repartible por día
    now = time.time()
    reach = {k: (now if v >= 99.95 else None) for k, v in s.items()}
    series = {k: [[now, round(v, 2)]] for k, v in s.items()}
    focus_hist = []
    next_reset = season_end_ts
    peak = {k: (v, now) for k, v in s.items()}
    resets = []
    for day in range(1, horizon_days + 1):
        t = now + day * DAY
        if focus_mode in GROUPS:
            grp = focus_mode
        else:
            cand = {g: sum(s[k] for k in ks if k in s) / max(1, len([k for k in ks if k in s]))
                    for g, ks in GROUPS.items() if any(k in s and s[k] < 99.95 for k in ks)}
            grp = min(cand, key=cand.get) if cand else None
        if focus_mode == "all":
            targets = [k for k in s if s[k] < 99.95]
        else:
            targets = [k for k in GROUPS.get(grp, []) if k in s and s[k] < 99.95]
        if targets:
            share = pts_day / len(targets)
            for k in targets:
                s[k] = min(100.0, s[k] + share)
        for k in s:                                          # atrofia por carrera
            s[k] = max(0.0, s[k] + atrophy.get(k, -0.04) * races_per_day)
        if next_reset and t >= next_reset:
            for k in s:                                      # reajuste de fin de cada temporada
                s[k] *= (1 - reset_pct / 100)
            resets.append(next_reset)
            next_reset += season_days * DAY
        focus_hist.append(grp)
        for k, v in s.items():
            if reach[k] is None and v >= 99.95:
                reach[k] = t
            if v > peak[k][0]:
                peak[k] = (v, t)
            if day % 2 == 0 or day < 15:
                series[k].append([t, round(v, 2)])
        if all(r is not None for r in reach.values()):
            break
    per_stat = {k: {"now": round(stats[k], 2), "reach": reach[k],
                    "days": round((reach[k] - now) / DAY, 1) if reach[k] else None,
                    "peak": round(peak[k][0], 1), "peakTs": peak[k][1]} for k in s}
    # tope de equilibrio por temporada si el grupo se entrenara en exclusiva: gana G por temporada y pierde reset%
    per_season = pts_day * season_days
    eq = {g: min(100.0, (per_season / len(ks) + sum(atrophy.get(k, -0.04) for k in ks) / len(ks) * season_days * races_per_day)
                 / (reset_pct / 100) * (1 - reset_pct / 100)) if reset_pct else 100.0 for g, ks in GROUPS.items()}
    return {"perStat": per_stat, "series": series, "gainPerBar": round(gpb, 3), "barsObserved": nbars,
            "itersDay": round(iters_day, 1), "ptsDay": round(pts_day, 2), "util": round(util, 2),
            "seasonEnd": season_end_ts, "resetPct": reset_pct, "resets": resets[:6], "seasonDays": season_days,
            "equilibrium": {g: round(v, 1) for g, v in eq.items()},
            "focusOrder": [g for i, g in enumerate(focus_hist) if g and (i == 0 or focus_hist[i - 1] != g)][:6]}


def car_plan(attrs, dp_now, dp_per_race, races_left, research_power, priority, secondary, excluded, cap=300):
    """Plan recomendado de puntos de diseño e investigación hasta final de temporada. NUNCA se aplica solo."""
    if not attrs:
        return None
    mine = {a["key"]: float(a["mine"] or 0) for a in attrs}
    mx = {a["key"]: float(a["max"] or 0) for a in attrs}
    allowed = [k for k in priority if k in mine] + [k for k in secondary if k in mine]
    plan, dp = [], dp_now
    races_left = max(1, races_left or 1)
    for r in range(races_left):
        gaps = {k: mx[k] - mine[k] for k in allowed}
        pr_gaps = {k: g for k, g in gaps.items() if k in priority and g > 0}
        research = max(pr_gaps, key=pr_gaps.get) if pr_gaps else (max((k for k in gaps if gaps[k] > 0), key=gaps.get, default=None))
        # reparto de DP: igualar diferencias en prioritarios (sin tocar lo investigado); si no hay, al más bajo
        alloc = {}
        budget = int(dp)
        prio = [k for k in priority if k in mine]
        while budget > 0:
            # 1) cerrar la diferencia con el líder en prioritarios no investigados
            pool = [k for k in prio if k != research and mine[k] < min(cap, mx[k])]
            # 2) después, el investigado (cerrar su diferencia directamente)
            if not pool and research in prio and mine[research] < min(cap, mx[research]):
                pool = [research]
            # 3) si ya igualas al líder en todo, subir el prioritario más bajo
            if not pool:
                pool = [k for k in prio if mine[k] < cap]
                if not pool:
                    break
                k = min(pool, key=lambda x: mine[x])
            else:
                k = max(pool, key=lambda x: (mx[x] - mine[x], -mine[x]))
            alloc[k] = alloc.get(k, 0) + 1
            mine[k] += 1
            budget -= 1
        dp = budget
        gain = round(max(0.0, mx[research] - mine[research]) * research_power) if research else 0
        if research:
            mine[research] = min(cap, mine[research] + gain)
        plan.append({"race": r + 1, "research": research, "researchGain": gain, "dp": alloc,
                     "dpSpent": sum(alloc.values()), "dpLeft": int(dp)})
        if r < races_left - 1:
            dp += dp_per_race
    end = [{"key": a["key"], "now": float(a["mine"] or 0), "end": round(mine[a["key"]]), "max": mx[a["key"]],
            "role": "priority" if a["key"] in priority else "secondary" if a["key"] in secondary else
                    "excluded" if a["key"] in excluded else "other"} for a in attrs]
    return {"plan": plan, "end": end, "dpPerRace": dp_per_race, "researchPower": research_power,
            "racesLeft": races_left, "dpLostAtEnd": int(dp)}
