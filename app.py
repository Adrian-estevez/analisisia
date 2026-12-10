# -*- coding: utf-8 -*-
"""
Picks Fútbol: analizador local de partidos con datos gratuitos de Sofascore.
Python 3.9+. Usa curl_cffi si está instalado (evita bloqueos 403); si no, la librería estándar.
Se abre en http://localhost:8765
"""
import configparser, datetime as dt, hashlib, json, math, os, random, sys, threading, time
import urllib.parse, urllib.request, urllib.error, webbrowser
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

BASE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE, "cache")
os.makedirs(CACHE_DIR, exist_ok=True)

# ---------------------------------------------------------------- configuración
cfg = configparser.ConfigParser()
cfg.read(os.path.join(BASE, "config.ini"), encoding="utf-8-sig")
def C(key, default=""):
    return cfg.get("app", key, fallback=default).strip()
DEMO = C("modo", "sofascore").lower() == "demo"
PESO_MERCADO = float(C("peso_mercado", "0.5").replace(",", "."))
LIGAS = [int(x) for x in C("ligas", "").replace(" ", "").split(",") if x.strip().isdigit()]
PARTIDOS_FORMA = int(C("partidos_recientes", "6"))
PAUSA = float(C("pausa_entre_consultas", "0.35").replace(",", "."))
PORT = int(C("puerto", "8765"))
BASES = ["https://www.sofascore.com/api/v1", "https://api.sofascore.com/api/v1"]

try:
    from curl_cffi import requests as cffi_requests
    SESSION = cffi_requests.Session(impersonate="chrome")
except Exception:
    SESSION = None

STATE = {"demo": DEMO, "motor": "curl_cffi" if SESSION else "urllib", "consultas": 0, "bloqueado": None, "base": BASES[0]}
LOCK = threading.Lock()
NET_LOCK = threading.Lock()
_last_call = [0.0]
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
           "Accept": "application/json, text/plain, */*", "Accept-Language": "es-ES,es;q=0.9",
           "Referer": "https://www.sofascore.com/", "Origin": "https://www.sofascore.com"}

def ttl_for(path):
    if path.startswith("/sport/football/scheduled-events"): return 1800
    if "/standings/" in path: return 6 * 3600
    if path.endswith("/odds/1/all"): return 1200
    if "/events/last/" in path: return 6 * 3600
    if path.endswith("/seasons"): return 24 * 3600
    if "/events/next/" in path: return 3 * 3600
    if path.endswith("/lineups"): return 600       # se rehace si el partido aún no ha empezado
    return 3600

class ApiError(Exception):
    pass

def fetch(path, ttl=None, finished=False):
    """GET a la API de Sofascore con caché en disco. finished=True: dato de un partido terminado (no caduca)."""
    fn = os.path.join(CACHE_DIR, hashlib.sha1(path.encode()).hexdigest() + ".json")
    ttl = 10 ** 9 if finished else (ttl or ttl_for(path))
    if os.path.exists(fn) and time.time() - os.path.getmtime(fn) < ttl:
        with open(fn, encoding="utf-8") as f:
            data = json.load(f)
        if data is None: raise ApiError("404")
        return data
    data = demo_api(path) if DEMO else _net(path)
    if data is not None or finished:
        with open(fn, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    if data is None: raise ApiError("404")
    return data

def _net(path):
    """Prueba primero la base que funcionó la última vez y, si da 403/404, la otra."""
    order = [STATE["base"]] + [b for b in BASES if b != STATE["base"]]
    bloqueos, no_existe = 0, False
    for base in order:
        try:
            data = _net_one(base, path)
        except ApiError as e:
            if "403" in str(e):
                bloqueos += 1; continue
            raise
        if data is not None:
            STATE["base"] = base; STATE["bloqueado"] = None
            return data
        no_existe = True
        break            # 404 en una base que responde: el dato no existe, no hace falta probar la otra
    if no_existe: return None
    STATE["bloqueado"] = ("Sofascore está bloqueando las consultas (403). " +
        ("Espera unos minutos y vuelve a intentarlo." if SESSION else
         "Instala curl_cffi: cierra la app y vuelve a abrir el .bat (lo instala solo), o ejecuta 'py -m pip install curl_cffi'."))
    raise ApiError(STATE["bloqueado"])

def _net_one(base, path):
    url = base + path
    with NET_LOCK:   # una consulta cada vez y con pausa, para no molestar a Sofascore
        wait = PAUSA - (time.time() - _last_call[0])
        if wait > 0: time.sleep(wait)
        for intento in range(3):
            try:
                if SESSION:
                    r = SESSION.get(url, headers={"Referer": HEADERS["Referer"]}, timeout=25)
                    code, body = r.status_code, r.content
                else:
                    req = urllib.request.Request(url, headers=HEADERS)
                    try:
                        with urllib.request.urlopen(req, timeout=25) as r:
                            code, body = r.status, r.read()
                    except urllib.error.HTTPError as e:
                        code, body = e.code, b""
            except Exception:
                if intento < 2: time.sleep(2); continue
                raise ApiError("No hay conexión con Sofascore. Revisa tu internet.")
            finally:
                _last_call[0] = time.time()
            with LOCK: STATE["consultas"] += 1
            STATE["ultima"] = f"{code} {url}"
            if code == 200:
                return json.loads(body.decode("utf-8"))
            if code == 404:
                return None
            if code == 429 and intento < 2:
                time.sleep(8); continue
            if code == 403:
                raise ApiError("403")
            raise ApiError(f"Sofascore respondió con el código {code}.")
        raise ApiError("Sofascore no responde. Prueba de nuevo en un rato.")

def soft(path, **kw):
    try:
        return fetch(path, **kw)
    except ApiError as e:
        if str(e) == "404": return None
        raise

# ---------------------------------------------------------------- utilidades del modelo
def pois(l, n=12):
    out = [math.exp(-l)]
    for k in range(1, n + 1):
        out.append(out[-1] * l / k)
    return out

def p_at_least(l, k):
    """P(X >= k) con X ~ Poisson(l)."""
    if l <= 0: return 0.0
    return max(0.0, 1 - sum(pois(l, max(k - 1, 0))[:k]))

def nb_at_least(mu, k, r):
    """P(X >= k) con binomial negativa de media mu y dispersión r (varianza mu + mu²/r)."""
    if mu <= 0: return 0.0
    p = r / (r + mu)
    term = p ** r
    acc = term
    for x in range(1, k):
        term *= (x - 1 + r) / x * (1 - p)
        acc += term
    return max(0.0, 1 - acc)

DISP = {"corners": 14, "yellow": 9, "fouls": 25, "sot": 14}

def score_matrix(lh, la, rho=-0.06, n=10):
    ph, pa = pois(lh, n), pois(la, n)
    M = [[0.0] * (n + 1) for _ in range(n + 1)]
    tot = 0.0
    for i in range(n + 1):
        for j in range(n + 1):
            tau = 1.0
            if i == 0 and j == 0: tau = 1 - lh * la * rho
            elif i == 0 and j == 1: tau = 1 + lh * rho
            elif i == 1 and j == 0: tau = 1 + la * rho
            elif i == 1 and j == 1: tau = 1 - rho
            v = max(ph[i] * pa[j] * tau, 0.0)
            M[i][j] = v; tot += v
    return [[v / tot for v in row] for row in M]

def hda(M):
    H = X = A = 0.0
    for i, row in enumerate(M):
        for j, v in enumerate(row):
            if i > j: H += v
            elif i == j: X += v
            else: A += v
    return H, X, A

def fit_lambdas(target, start=(1.4, 1.1)):
    """Busca goles esperados que reproducen unas probabilidades 1X2."""
    def err(a, b):
        r = hda(score_matrix(a, b, n=8))
        return sum((r[k] - target[k]) ** 2 for k in range(3))
    best, be = start, err(*start)
    a = 0.1
    while a <= 5.0:
        b = 0.1
        while b <= 5.0:
            e = err(a, b)
            if e < be: be, best = e, (a, b)
            b += 0.1
        a += 0.1
    for st in (0.02, 0.005):
        a0, b0 = best
        for i in range(-5, 6):
            for j in range(-5, 6):
                a, b = a0 + i * st, b0 + j * st
                if a < 0.05 or b < 0.05: continue
                e = err(a, b)
                if e < be: be, best = e, (a, b)
    return best

def shrink(val, n, prior, k=4):
    return (val * n + prior * k) / (n + k) if n else prior

def frac(v):
    """Cuota fraccional de Sofascore ('6/5') a decimal (2.2)."""
    try:
        a, b = str(v).split("/")
        return round(1 + float(a) / float(b), 2)
    except Exception:
        try: return float(v)
        except Exception: return None

# ---------------------------------------------------------------- datos de Sofascore (normalizados)
FINISHED = ("finished",)

def norm_event(e):
    ut = (e.get("tournament") or {}).get("uniqueTournament") or {}
    cat = (e.get("tournament") or {}).get("category") or {}
    return {"id": e["id"], "inicio": dt.datetime.fromtimestamp(e["startTimestamp"], dt.timezone.utc).isoformat(),
            "estado": (e.get("status") or {}).get("type", "notstarted"),
            "estado_txt": (e.get("status") or {}).get("description", ""),
            "liga": ut.get("name") or (e.get("tournament") or {}).get("name", ""), "liga_id": ut.get("id"),
            "ronda": ((e.get("roundInfo") or {}).get("name") or (f"Jornada {e['roundInfo']['round']}" if (e.get("roundInfo") or {}).get("round") else "")),
            "temporada_id": (e.get("season") or {}).get("id"), "pais": cat.get("name", ""),
            "local": e["homeTeam"]["name"], "local_id": e["homeTeam"]["id"],
            "visitante": e["awayTeam"]["name"], "visitante_id": e["awayTeam"]["id"],
            "goles": [(e.get("homeScore") or {}).get("current"), (e.get("awayScore") or {}).get("current")]}

def day_events_raw(fecha):
    """Partidos del día. Sofascore ha usado varias formas de esta dirección: se prueban todas."""
    base = f"/sport/football/scheduled-events/{fecha}"
    d = soft(base)
    if d and d.get("events"):
        evs = list(d["events"])
        extra = soft(base + "/inverse")          # partidos del día en otras zonas horarias
        if extra: evs += extra.get("events", [])
        return evs
    evs, page = [], 1
    while page <= 15:
        d = soft(f"{base}/page/{page}")
        if not d: break
        evs += d.get("events", [])
        if not d.get("hasNextPage"): break
        page += 1
    if evs: return evs
    # plan B: partidos de cada competición elegida (próximos y recientes)
    ligas = LIGAS or [7, 679, 17015, 8, 17, 23, 35, 34]
    hoy = dt.date.today().isoformat()
    for ut in ligas:
        seasons = soft(f"/unique-tournament/{ut}/seasons")
        if not seasons or not seasons.get("seasons"): continue
        sid = seasons["seasons"][0]["id"]
        kinds = ("next",) if fecha > hoy else ("last",) if fecha < hoy else ("next", "last")
        for kind in kinds:
            for page in (0, 1):
                d = soft(f"/unique-tournament/{ut}/season/{sid}/events/{kind}/{page}")
                if not d: break
                evs += d.get("events", [])
                if not d.get("hasNextPage"): break
    if not evs:
        raise ApiError("Sofascore no devolvió partidos para este día. Abre http://localhost:%d/api/diagnostico y mándale una captura a Claude." % PORT)
    return evs

def day_fixtures(fecha):
    out, seen = [], set()
    for e in day_events_raw(fecha):
        if e.get("id") in seen: continue
        seen.add(e.get("id"))
        try:
            ev = norm_event(e)
        except Exception:
            continue
        # Sofascore devuelve el día en UTC ampliado: nos quedamos con el día local pedido
        local_day = dt.datetime.fromisoformat(ev["inicio"]).astimezone().date().isoformat()
        if local_day != fecha: continue
        if LIGAS and ev["liga_id"] not in LIGAS: continue
        if e.get("tournament", {}).get("category", {}).get("sport", {}).get("slug", "football") != "football": continue
        out.append(ev)
    orden = {lid: i for i, lid in enumerate(LIGAS)}
    out.sort(key=lambda x: (orden.get(x["liga_id"], 999), x["liga"], x["inicio"]))
    return out

def event(eid):
    d = fetch(f"/event/{eid}", ttl=600)
    return norm_event(d["event"])

def standings(ut, season):
    """Clasificación total, en casa y fuera. Devuelve {team_id: fila} y medias de la liga."""
    if not ut or not season: return None
    out = {}
    for kind in ("total", "home", "away"):
        d = soft(f"/unique-tournament/{ut}/season/{season}/standings/{kind}")
        if not d or not d.get("standings"):
            if kind == "total": return None
            continue
        for grp in d["standings"]:
            for r in grp.get("rows", []):
                t = out.setdefault(r["team"]["id"], {"nombre": r["team"]["name"]})
                t[kind] = {"pj": r.get("matches", 0), "gf": r.get("scoresFor", 0), "gc": r.get("scoresAgainst", 0),
                           "puesto": r.get("position"), "puntos": r.get("points"),
                           "v": r.get("wins", 0), "e": r.get("draws", 0), "d": r.get("losses", 0)}
    return out or None

def last_events(team):
    d = soft(f"/team/{team}/events/last/0") or {}
    evs = [e for e in d.get("events", []) if (e.get("status") or {}).get("type") in FINISHED]
    evs.sort(key=lambda e: e["startTimestamp"])
    return evs[-PARTIDOS_FORMA:]

STAT_KEYS = {"corners": ("cornerKicks", "Corner kicks"), "yellow": ("yellowCards", "Yellow cards"),
             "fouls": ("fouls", "Fouls"), "sot": ("shotsOnGoal", "Shots on target"),
             "shots": ("totalShotsOnGoal", "Total shots"), "xg": ("expectedGoals", "Expected goals")}

def match_stats(eid):
    d = soft(f"/event/{eid}/statistics", finished=True)
    if not d: return None
    per = next((p for p in d.get("statistics", []) if p.get("period") == "ALL"), None)
    if not per: return None
    out = {}
    for g in per.get("groups", []):
        for it in g.get("statisticsItems", []):
            for k, (key, name) in STAT_KEYS.items():
                if k in out: continue
                if it.get("key") == key or it.get("name") == name:
                    def num(v):
                        try: return float(str(v).rstrip("%"))
                        except Exception: return 0.0
                    out[k] = (num(it.get("homeValue", it.get("home"))), num(it.get("awayValue", it.get("away"))))
    return out

def player_stats_from_past(team, evs):
    """Suma por jugador minutos, tiros, faltas, goles y tarjetas de los últimos partidos."""
    agg, n = {}, 0
    for e in evs:
        home = e["homeTeam"]["id"] == team
        lu = soft(f"/event/{e['id']}/lineups", finished=True)
        if not lu: continue
        side = lu.get("home" if home else "away") or {}
        n += 1
        for p in side.get("players", []):
            st = p.get("statistics") or {}
            mins = st.get("minutesPlayed") or 0
            if not mins: continue
            pid = p["player"]["id"]
            a = agg.setdefault(pid, {"nombre": p["player"].get("name", ""), "pos": p["player"].get("position") or p.get("position") or "",
                                     "pj": 0, "titular": 0, "min": 0, "sot": 0, "shots": 0, "fc": 0, "fd": 0, "goles": 0, "y": 0})
            a["pj"] += 1; a["min"] += mins; a["titular"] += 0 if p.get("substitute") else 1
            sot = st.get("onTargetScoringAttempt") or 0
            a["sot"] += sot
            a["shots"] += sot + (st.get("shotOffTarget") or 0) + (st.get("blockedScoringAttempt") or 0) + (st.get("hitWoodwork") or 0)
            a["fc"] += st.get("fouls") or 0; a["fd"] += st.get("wasFouled") or 0; a["goles"] += st.get("goals") or 0
        inc = soft(f"/event/{e['id']}/incidents", finished=True) or {}
        for i in inc.get("incidents", []):
            if i.get("incidentType") == "card" and i.get("isHome") == home and i.get("incidentClass") in ("yellow", "yellowRed"):
                pid = (i.get("player") or {}).get("id")
                if pid in agg: agg[pid]["y"] += 1
    return agg, n

def odds(eid):
    d = soft(f"/event/{eid}/odds/1/all")
    out = {"1x2": {}, "dc": {}, "btts": {}, "goals": {}, "corners": {}, "cards": {}}
    if not d: return out
    for m in d.get("markets", []):
        name = (m.get("marketName") or "").lower(); grp = str(m.get("choiceGroup") or "")
        ch = {c.get("name"): frac(c.get("fractionalValue")) for c in m.get("choices", [])}
        if name in ("full time", "1x2"): out["1x2"] = {"1": ch.get("1"), "X": ch.get("X"), "2": ch.get("2")}
        elif name == "double chance": out["dc"] = ch
        elif name == "both teams to score": out["btts"] = ch
        elif name in ("match goals", "total goals") and grp:
            out["goals"][grp] = ch
        elif "corner" in name and grp and "half" not in name:
            out["corners"][grp] = ch
        elif ("card" in name or "booking" in name) and grp and "half" not in name:
            out["cards"][grp] = ch
    return out

# ---------------------------------------------------------------- análisis
def market(id_, grupo, nombre, p, cuota=None, ok=True):
    p = max(min(p, 0.999), 0.001)
    ev = (p * cuota - 1) if cuota else None
    return {"id": id_, "grupo": grupo, "nombre": nombre, "p": round(p, 4), "justa": round(1 / p, 2),
            "cuota": cuota, "valor": round(ev, 4) if ev is not None else None, "pick": ok}

def devig(prices):
    inv = [1 / x for x in prices]
    s = sum(inv)
    return [v / s for v in inv], s - 1

def gline(g):  # 2.5 -> "2.5"
    return ("%g" % g)

def analyze(eid):
    f = event(eid)
    hid, aid = f["local_id"], f["visitante_id"]
    hn, an = f["local"], f["visitante"]
    notas = []

    # 1) goles esperados del modelo
    tab = standings(f["liga_id"], f["temporada_id"])
    lam_model, tabla = None, {}
    if tab and hid in tab and aid in tab:
        rows = list(tab.values())
        def lg_avg(kind, key):
            pj = sum(r[kind]["pj"] for r in rows if kind in r); g = sum(r[kind][key] for r in rows if kind in r)
            return g / pj if pj else None
        lh, la = lg_avg("home", "gf"), lg_avg("away", "gf")
        if not lh or not la:   # competición sin clasificación local/visitante (fase liga europea)
            avg = lg_avg("total", "gf") or 1.35
            lh, la = avg * 1.12, avg * 0.88
        rh, ra = tab[hid], tab[aid]
        hh = rh.get("home") or {k: v for k, v in rh["total"].items()}
        aa = ra.get("away") or {k: v for k, v in ra["total"].items()}
        h_for = shrink(hh["gf"] / hh["pj"] if hh["pj"] else lh, hh["pj"], lh)
        h_ag = shrink(hh["gc"] / hh["pj"] if hh["pj"] else la, hh["pj"], la)
        a_for = shrink(aa["gf"] / aa["pj"] if aa["pj"] else la, aa["pj"], la)
        a_ag = shrink(aa["gc"] / aa["pj"] if aa["pj"] else lh, aa["pj"], lh)
        lam_model = ((h_for / lh) * (a_ag / lh) * lh, (a_for / la) * (h_ag / la) * la)
        for side, r in (("local", rh), ("visitante", ra)):
            t = r["total"]
            tabla[side] = {"puesto": t["puesto"], "puntos": t["puntos"], "forma": f"{t['v']}V {t['e']}E {t['d']}D", "pj": t["pj"], "gf": t["gf"], "gc": t["gc"]}
    ev_h, ev_a = last_events(hid), last_events(aid)

    def team_recent(team, evs):
        agg = {k: [0.0, 0.0] for k in ("corners", "yellow", "fouls", "sot", "shots", "goals", "xg")}
        n = nx = 0
        for e in evs:
            home = e["homeTeam"]["id"] == team
            gf = (e.get("homeScore") or {}).get("current") if home else (e.get("awayScore") or {}).get("current")
            ga = (e.get("awayScore") or {}).get("current") if home else (e.get("homeScore") or {}).get("current")
            st = match_stats(e["id"])
            if not st: continue
            n += 1
            agg["goals"][0] += gf or 0; agg["goals"][1] += ga or 0
            for k in ("corners", "yellow", "fouls", "sot", "shots"):
                if k in st:
                    mine, opp = st[k] if home else st[k][::-1]
                    agg[k][0] += mine; agg[k][1] += opp
            if "xg" in st:
                nx += 1; mine, opp = st["xg"] if home else st["xg"][::-1]
                agg["xg"][0] += mine; agg["xg"][1] += opp
        if not n: return None
        res = {"n": n, **{k: {"favor": v[0] / n, "contra": v[1] / n} for k, v in agg.items() if k != "xg"}}
        if nx: res["xg"] = {"favor": agg["xg"][0] / nx, "contra": agg["xg"][1] / nx}
        return res
    rs_h, rs_a = team_recent(hid, ev_h), team_recent(aid, ev_a)

    if lam_model is None:
        if rs_h and rs_a:
            gh = (rs_h.get("xg") or rs_h["goals"]); ga_ = (rs_a.get("xg") or rs_a["goals"])
            lam_model = (max(0.2, (gh["favor"] + ga_["contra"]) / 2 * 1.08), max(0.2, (ga_["favor"] + gh["contra"]) / 2 * 0.92))
            notas.append("Sin clasificación para esta competición: goles esperados a partir de los últimos partidos de cada equipo.")
        else:
            lam_model = (1.4, 1.1)
            notas.append("Pocos datos de los equipos: el modelo usa valores medios.")
    elif rs_h and rs_a and rs_h.get("xg") and rs_a.get("xg"):
        # mezcla suave con los goles esperados (xG) recientes
        xh = (rs_h["xg"]["favor"] + rs_a["xg"]["contra"]) / 2 * 1.05
        xa = (rs_a["xg"]["favor"] + rs_h["xg"]["contra"]) / 2 * 0.95
        lam_model = (0.7 * lam_model[0] + 0.3 * xh, 0.7 * lam_model[1] + 0.3 * xa)
    lam_model = (min(max(lam_model[0], 0.15), 4.5), min(max(lam_model[1], 0.15), 4.5))

    # 2) mezcla con el mercado
    od = odds(eid)
    p_model = hda(score_matrix(*lam_model))
    mw = od["1x2"]
    margen = p_mkt = None
    if all(mw.get(k) for k in ("1", "X", "2")) and PESO_MERCADO > 0:
        p_mkt, margen = devig([mw["1"], mw["X"], mw["2"]])
        target = [PESO_MERCADO * p_mkt[i] + (1 - PESO_MERCADO) * p_model[i] for i in range(3)]
        lam = fit_lambdas(target, lam_model)
        g25 = od["goals"].get("2.5", {})
        if g25.get("Over") and g25.get("Under"):
            (p_over, _), _ = devig([g25["Over"], g25["Under"]])
            M = score_matrix(*lam)
            cur = sum(M[i][j] for i in range(11) for j in range(11) if i + j > 2)
            target_over = PESO_MERCADO * p_over + (1 - PESO_MERCADO) * cur
            for _ in range(30):
                M = score_matrix(*lam)
                cur = sum(M[i][j] for i in range(11) for j in range(11) if i + j > 2)
                if abs(cur - target_over) < 0.003: break
                k = 1.03 if cur < target_over else 0.97
                lam = (lam[0] * k, lam[1] * k)
    else:
        lam = lam_model
        notas.append("Sofascore no tiene cuotas para este partido: solo probabilidades del modelo. Puedes escribir las de tu casa.")
    lh, la = lam
    M = score_matrix(lh, la)
    N = len(M) - 1
    def S(cond):
        return sum(M[i][j] for i in range(N + 1) for j in range(N + 1) if cond(i, j))
    H, X, A = hda(M)
    dc, bt = od["dc"], od["btts"]
    mk = [market("1", "Resultado", f"Gana {hn}", H, mw.get("1")),
          market("X", "Resultado", "Empate", X, mw.get("X")),
          market("2", "Resultado", f"Gana {an}", A, mw.get("2")),
          market("1X", "Doble oportunidad", f"{hn} o empate", H + X, dc.get("1X")),
          market("X2", "Doble oportunidad", f"Empate o {an}", X + A, dc.get("X2")),
          market("12", "Doble oportunidad", "No hay empate", H + A, dc.get("12"))]
    for g in (0.5, 1.5, 2.5, 3.5, 4.5):
        o = S(lambda i, j: i + j > g); s = str(g).replace(".", ","); bk = od["goals"].get(gline(g), {})
        mk.append(market(f"O{g}", "Goles", f"Más de {s} goles", o, bk.get("Over"), g >= 1.5))
        mk.append(market(f"U{g}", "Goles", f"Menos de {s} goles", 1 - o, bk.get("Under"), 2 <= g <= 3.5))
    by = S(lambda i, j: i > 0 and j > 0)
    mk += [market("BTTS", "Goles", "Ambos marcan: sí", by, bt.get("Yes")),
           market("NOBTTS", "Goles", "Ambos marcan: no", 1 - by, bt.get("No")),
           market("HS", "Goles", f"{hn} marca", S(lambda i, j: i > 0)),
           market("AS", "Goles", f"{an} marca", S(lambda i, j: j > 0)),
           market("H15", "Goles", f"{hn} más de 1,5 goles", S(lambda i, j: i > 1)),
           market("A15", "Goles", f"{an} más de 1,5 goles", S(lambda i, j: j > 1))]

    # 3) córners, tarjetas, faltas y tiros a puerta (equipo)
    stats_out = {}
    if rs_h and rs_a:
        specs = [("corners", "Córners", (7.5, 8.5, 9.5, 10.5, 11.5), od["corners"]),
                 ("yellow", "Tarjetas", (2.5, 3.5, 4.5, 5.5, 6.5), od["cards"]),
                 ("fouls", "Faltas", (19.5, 21.5, 23.5, 25.5), {}),
                 ("sot", "Tiros a puerta", (6.5, 7.5, 8.5, 9.5, 10.5), {})]
        for k, label, lines, book in specs:
            eh = (rs_h[k]["favor"] + rs_a[k]["contra"]) / 2
            ea = (rs_a[k]["favor"] + rs_h[k]["contra"]) / 2
            tot = eh + ea
            stats_out[k] = {"local": round(eh, 2), "visitante": round(ea, 2), "total": round(tot, 2)}
            for g in lines:
                po = nb_at_least(tot, int(g) + 1, DISP[k]); s = str(g).replace(".", ","); bk = book.get(gline(g), {})
                mk.append(market(f"{k}O{g}", label, f"Más de {s} {label.lower()}", po, bk.get("Over")))
                mk.append(market(f"{k}U{g}", label, f"Menos de {s} {label.lower()}", 1 - po, bk.get("Under")))
            for side, e, nm in (("H", eh, hn), ("A", ea, an)):
                for g in ((3.5, 4.5, 5.5) if k == "corners" else (1.5, 2.5) if k == "yellow" else (3.5, 4.5) if k == "sot" else ()):
                    s = str(g).replace(".", ",")
                    mk.append(market(f"{k}{side}{g}", label, f"{nm}: más de {s} {label.lower()}", nb_at_least(e, int(g) + 1, DISP[k] / 2)))
        stats_out["muestra"] = {"local": rs_h["n"], "visitante": rs_a["n"]}
        if rs_h.get("xg") and rs_a.get("xg"):
            stats_out["xg"] = {"local": round(rs_h["xg"]["favor"], 2), "visitante": round(rs_a["xg"]["favor"], 2),
                               "local_contra": round(rs_h["xg"]["contra"], 2), "visitante_contra": round(rs_a["xg"]["contra"], 2)}
    else:
        notas.append("No hay estadísticas recientes suficientes para córners, tarjetas y faltas.")

    # 4) jugadores (últimos partidos de cada equipo)
    xi = set()
    kickoff = dt.datetime.fromisoformat(f["inicio"])
    mins_to_ko = (kickoff - dt.datetime.now(dt.timezone.utc)).total_seconds() / 60
    if -130 < mins_to_ko < 100:
        lu = soft(f"/event/{eid}/lineups", ttl=600)
        if lu and lu.get("confirmed"):
            xi = {p["player"]["id"] for s in ("home", "away") for p in (lu.get(s) or {}).get("players", []) if not p.get("substitute")}
            notas.append("Alineaciones oficiales cargadas: los jugadores del once están marcados con ★.")
    jug = []
    for side, team, evs, lam_t, rs in (("local", hid, ev_h, lh, rs_h), ("visitante", aid, ev_a, la, rs_a)):
        agg, n = player_stats_from_past(team, evs)
        if not n: continue
        ctx = 1.0
        if rs and rs["goals"]["favor"] > 0:
            ctx = min(max(lam_t / max(rs["goals"]["favor"], 0.4), 0.6), 1.6)
        for pid, a in agg.items():
            if a["min"] < 90: continue
            per = lambda v: v / a["min"] * 90
            m_exp = min(a["min"] / n, 90)                 # minutos medios por partido del equipo (incluye rotaciones)
            if xi: m_exp = max(m_exp, 82) if pid in xi else min(m_exp, 22)
            f90 = m_exp / 90
            r_sot, r_sh, r_gl = per(a["sot"]) * ctx, per(a["shots"]) * ctx, per(a["goles"]) * ctx
            r_fc, r_fd, r_y = per(a["fc"]), per(a["fd"]), per(a["y"])
            pos = {"G": "Portero", "D": "Defensa", "M": "Centrocampista", "F": "Delantero"}.get(a["pos"], a["pos"])
            jug.append({"equipo": side, "nombre": a["nombre"], "posicion": pos, "titular": pid in xi,
                        "pj": a["pj"], "minutos": a["min"], "min_esperados": round(m_exp), "muestra": n,
                        "por90": {"tiros_puerta": round(r_sot, 2), "tiros": round(r_sh, 2), "goles": round(r_gl, 2),
                                  "faltas_hechas": round(r_fc, 2), "faltas_recibidas": round(r_fd, 2), "amarillas": round(r_y, 2)},
                        "p": {"gol": round(p_at_least(r_gl * f90, 1), 4),
                              "tiro_puerta_1": round(p_at_least(r_sot * f90, 1), 4), "tiro_puerta_2": round(p_at_least(r_sot * f90, 2), 4),
                              "tiro_1": round(p_at_least(r_sh * f90, 1), 4), "tiro_2": round(p_at_least(r_sh * f90, 2), 4),
                              "falta_hecha_1": round(p_at_least(r_fc * f90, 1), 4), "falta_hecha_2": round(p_at_least(r_fc * f90, 2), 4),
                              "falta_recibida_1": round(p_at_least(r_fd * f90, 1), 4), "falta_recibida_2": round(p_at_least(r_fd * f90, 2), 4),
                              "amarilla": round(p_at_least(r_y * f90, 1), 4)},
                        "cuota_gol": None})
    jug.sort(key=lambda j: -j["min_esperados"] * (j["por90"]["tiros"] + j["por90"]["faltas_hechas"] + 0.1))
    for j in jug:
        nm, ok = j["nombre"], j["min_esperados"] >= 60 and j["pj"] >= 3
        mk.append(market(f"G-{nm}", "Goleador", f"{nm} marca", j["p"]["gol"], None, ok))
        mk.append(market(f"SOT-{nm}", "Jugador", f"{nm}: 1+ tiro a puerta", j["p"]["tiro_puerta_1"], None, ok))
        mk.append(market(f"FC-{nm}", "Jugador", f"{nm}: 2+ faltas cometidas", j["p"]["falta_hecha_2"], None, ok))
        mk.append(market(f"FD-{nm}", "Jugador", f"{nm}: 2+ faltas recibidas", j["p"]["falta_recibida_2"], None, ok))
        mk.append(market(f"Y-{nm}", "Jugador", f"{nm}: ve amarilla", j["p"]["amarilla"], None, ok))

    sc = sorted(((i, j, M[i][j]) for i in range(N + 1) for j in range(N + 1)), key=lambda t: -t[2])[:5]
    return {"id": eid, "liga": f["liga"], "pais": f["pais"], "ronda": f["ronda"], "inicio": f["inicio"], "estado": f["estado"],
            "local": hn, "visitante": an, "tabla": tabla,
            "goles_esperados": {"local": round(lh, 2), "visitante": round(la, 2)},
            "modelo_1x2": [round(x, 4) for x in p_model], "mercado_1x2": [round(x, 4) for x in p_mkt] if p_mkt else None,
            "margen_casa": round(margen, 4) if margen is not None else None,
            "final_1x2": [round(H, 4), round(X, 4), round(A, 4)],
            "marcadores": [[i, j, round(v, 4)] for i, j, v in sc],
            "matriz": [[round(M[i][j], 4) for j in range(6)] for i in range(6)],
            "estadisticas": stats_out, "jugadores": jug, "mercados": mk, "notas": notas,
            "con_cuotas": bool(p_mkt)}

# ---------------------------------------------------------------- modo demostración (imita el formato de Sofascore)
DEMO_T = {8: ("LaLiga", "Spain", ["Real Madrid", "Barcelona", "Atlético Madrid", "Real Betis", "Sevilla", "Villarreal", "Athletic Club", "Real Sociedad"]),
          17: ("Premier League", "England", ["Arsenal", "Manchester City", "Liverpool", "Chelsea", "Brighton", "Newcastle", "Aston Villa", "Tottenham"]),
          679: ("UEFA Europa League", "Europe", ["Olympique Lyonnais", "Celta Vigo", "Bayer Leverkusen", "Beşiktaş", "AC Milan", "Sunderland", "Benfica", "Juventus"]),
          17015: ("UEFA Conference League", "Europe", ["Fiorentina", "Rapid Wien", "Lens", "Legia Warszawa", "Hearts", "Gent", "Shamrock Rovers", "Omonia"])}
NAMES = ["Álvaro Ruiz", "Marco Rossi", "Lucas Silva", "Jonas Müller", "Iker Mora", "Théo Martin", "Nico Vega", "Dani Costa", "Sergi Roca",
         "Luka Novak", "Mateo Pérez", "Bruno Lima", "Ansu Gil", "Rafa Sanz", "Pedro Duro", "Hugo Berg", "Ola Fati"]
POS = ["G", "D", "D", "D", "D", "M", "M", "M", "F", "F", "F", "D", "M", "M", "F", "F", "D"]
DEMO_TEAMS_OF = {}
def _demo_ev(ut, k, ts, status="notstarted", gh=None, ga=None, hid=None, aid=None):
    ln, co, teams = DEMO_T[ut]
    hid = hid or ut * 100 + k; aid = aid or ut * 100 + k + 1
    nm = lambda t: DEMO_T[t // 100][2][t % 100] if t // 100 in DEMO_T and t % 100 < 8 else f"Rival {t % 1000}"
    eid = ut * 1000 + k if status == "notstarted" else hid * 1000 + int(ts) % 997
    DEMO_TEAMS_OF[eid] = (hid, aid)
    return {"id": eid, "startTimestamp": int(ts),
            "status": {"type": status, "description": "Not started" if status == "notstarted" else "Ended"},
            "tournament": {"name": ln, "uniqueTournament": {"id": ut, "name": ln}, "category": {"name": co, "sport": {"slug": "football"}}},
            "season": {"id": 70000 + ut}, "roundInfo": {"round": 15},
            "homeTeam": {"id": hid, "name": nm(hid)}, "awayTeam": {"id": aid, "name": nm(aid)},
            "homeScore": {"current": gh}, "awayScore": {"current": ga}}
def demo_api(path):
    rnd = random.Random(path)
    p = path.strip("/").split("/")
    if path.startswith("/sport/football/scheduled-events/"):
        if len(p) != 4: return None   # /inverse y /page/N no existen en la demo
        day = dt.datetime.fromisoformat(p[3] + "T00:00:00").astimezone()
        evs = []
        for ut in DEMO_T:
            for k in range(0, 8, 2):
                evs.append(_demo_ev(ut, k, day.timestamp() + 3600 * (18 + (k // 2) % 3) + (2700 if k % 4 == 0 else 0)))
        return {"events": evs}
    if p[0] == "event" and len(p) == 2:
        eid = int(p[1]); ut, k = eid // 1000, eid % 1000
        ts = dt.datetime.combine(dt.date.today(), dt.time(20, 0)).astimezone().timestamp()
        return {"event": _demo_ev(ut, k, ts)}
    if p[0] == "unique-tournament":
        ut, kind = int(p[1]), p[-1]; rows = []
        if ut == 17015 and kind != "total": return None
        for k, name in enumerate(DEMO_T[ut][2]):
            s = 1.35 - k * 0.07; pj = 14 if kind == "total" else 7
            gf = {"total": 28 * s, "home": 7 * 1.75 * s, "away": 7 * 1.3 * s}[kind]
            gc = {"total": 14 / s, "home": 7 * 1.0 / s, "away": 7 * 1.35 / s}[kind]
            rows.append({"team": {"id": ut * 100 + k, "name": name}, "position": k + 1, "matches": pj, "wins": 9 - k, "draws": 3, "losses": k + 2,
                         "scoresFor": int(gf), "scoresAgainst": int(gc), "points": 30 - k * 3})
        return {"standings": [{"rows": rows}]}
    if p[0] == "team" and "last" in p:
        t = int(p[1]); evs = []; now = time.time()
        for i in range(8):
            opp = 900000 + t * 10 + i; home = i % 2 == 0
            ts = now - (i + 1) * 7 * 86400
            evs.append(_demo_ev(t // 100 if t // 100 in DEMO_T else 8, 0, ts, "finished", rnd.randint(0, 3), rnd.randint(0, 2),
                                hid=t if home else opp, aid=opp if home else t))
        return {"events": evs}
    if p[0] == "event" and p[-1] == "statistics":
        def it(key, name, h, a): return {"key": key, "name": name, "homeValue": h, "awayValue": a, "home": str(h), "away": str(a)}
        g = lambda m, s: max(0, round(rnd.gauss(m, s)))
        items = [it("cornerKicks", "Corner kicks", g(5, 1.8), g(4.4, 1.8)), it("yellowCards", "Yellow cards", g(2, 1), g(2.2, 1)),
                 it("fouls", "Fouls", g(11.5, 2.5), g(12, 2.5)), it("shotsOnGoal", "Shots on target", g(4.5, 1.7), g(3.9, 1.7)),
                 it("totalShotsOnGoal", "Total shots", g(13, 3), g(11, 3)), it("expectedGoals", "Expected goals", round(abs(rnd.gauss(1.45, .5)), 2), round(abs(rnd.gauss(1.15, .5)), 2))]
        return {"statistics": [{"period": "ALL", "groups": [{"groupName": "Match overview", "statisticsItems": items}]}]}
    if p[0] == "event" and p[-1] == "lineups":
        eid = int(p[1])
        if eid // 1000 in DEMO_T and eid % 1000 < 8: return {"confirmed": False, "home": {"players": []}, "away": {"players": []}}
        def side(base):
            out = []
            for i in range(17):
                pos = POS[i]; sub = i >= 11
                mins = 0 if (sub and rnd.random() < 0.35) else (rnd.randint(10, 35) if sub else rnd.choice([90, 90, 90, 78, 65]))
                att = {"F": 1.0, "M": 0.45, "D": 0.15, "G": 0}[pos]; f = mins / 90
                pois_ = lambda l: sum(1 for _ in range(10) if rnd.random() < l / 10)
                out.append({"player": {"id": base * 100 + i, "name": NAMES[(i + base) % 17], "position": pos}, "substitute": sub,
                            "statistics": {"minutesPlayed": mins, "onTargetScoringAttempt": pois_(1.1 * att * f), "shotOffTarget": pois_(1.0 * att * f),
                                           "blockedScoringAttempt": pois_(0.6 * att * f), "fouls": pois_((1.3 if pos in "DM" else 0.9 if pos == "F" else 0.05) * f),
                                           "wasFouled": pois_((1.6 if pos == "F" else 1.1 if pos == "M" else 0.5) * f), "goals": pois_(0.4 * att * f)}})
            return {"players": out}
        hid, aid = DEMO_TEAMS_OF.get(eid, (eid // 1000, eid // 1000 + 1))
        return {"confirmed": True, "home": side(hid), "away": side(aid)}
    if p[0] == "event" and p[-1] == "incidents":
        return {"incidents": [{"incidentType": "card", "incidentClass": "yellow", "isHome": rnd.random() < .5,
                               "player": {"id": DEMO_TEAMS_OF.get(int(p[1]), (int(p[1]) // 1000,))[0] * 100 + rnd.randint(1, 10)}} for _ in range(rnd.randint(2, 6))]}
    if p[0] == "event" and p[-1] == "all":
        eid = int(p[1]); ut, k = eid // 1000, eid % 1000
        if ut == 17015: return None
        s = (k / 2) * 0.12; h, d, a = 0.47 - s * 0.4, 0.26, 0.27 + s * 0.4
        def fr(q):
            dec_ = 1 / (q * 1.06) * rnd.uniform(0.97, 1.04)
            return f"{round((dec_ - 1) * 100)}/100"
        ch = lambda pairs: [{"name": n, "fractionalValue": fr(q)} for n, q in pairs]
        return {"markets": [{"marketName": "Full time", "choices": ch([("1", h), ("X", d), ("2", a)])},
                            {"marketName": "Double chance", "choices": ch([("1X", h + d), ("X2", d + a), ("12", h + a)])},
                            {"marketName": "Both teams to score", "choices": ch([("Yes", .52), ("No", .48)])},
                            {"marketName": "Match goals", "choiceGroup": "2.5", "choices": ch([("Over", .53), ("Under", .47)])},
                            {"marketName": "Match goals", "choiceGroup": "1.5", "choices": ch([("Over", .76), ("Under", .24)])},
                            {"marketName": "Corners 2-Way", "choiceGroup": "9.5", "choices": ch([("Over", .5), ("Under", .5)])},
                            {"marketName": "Cards in match", "choiceGroup": "4.5", "choices": ch([("Over", .45), ("Under", .55)])}]}
    return None

def _probar(url):
    try:
        if SESSION:
            r = SESSION.get(url, headers={"Referer": HEADERS["Referer"]}, timeout=20); code, body = r.status_code, r.content
        else:
            req = urllib.request.Request(url, headers=HEADERS)
            try:
                with urllib.request.urlopen(req, timeout=20) as r: code, body = r.status, r.read()
            except urllib.error.HTTPError as e: code, body = e.code, e.read()
        time.sleep(0.4)
        try: data = json.loads(body.decode("utf-8"))
        except Exception: data = None
        return code, data, body[:300].decode("utf-8", "replace")
    except Exception as e:
        return "error", None, repr(e)[:300]

def diagnostico(fecha):
    """Prueba las direcciones de Sofascore que usa la app y devuelve una tabla HTML."""
    W = BASES[0]; filas = []
    def t(nombre, path):
        code, data, txt = _probar(W + path)
        keys = ", ".join(list(data.keys())[:6]) if isinstance(data, dict) else ""
        filas.append((nombre, path, code, keys, txt))
        return data if code == 200 else None
    t("Partidos del día", f"/sport/football/scheduled-events/{fecha}")
    t("Partidos del día (página)", f"/sport/football/scheduled-events/{fecha}/page/1")
    code, data, txt = _probar(BASES[1] + f"/sport/football/scheduled-events/{fecha}")
    filas.append(("Partidos del día en api.sofascore.com", f"/sport/football/scheduled-events/{fecha}", code, "", txt))
    seas = t("Temporadas de LaLiga", "/unique-tournament/8/seasons")
    if seas and seas.get("seasons"):
        sid = seas["seasons"][0]["id"]
        nxt = t("Próximos partidos de LaLiga", f"/unique-tournament/8/season/{sid}/events/next/0")
        lst = t("Últimos partidos de LaLiga", f"/unique-tournament/8/season/{sid}/events/last/0")
        for kind in ("total", "home", "away"):
            t(f"Clasificación ({kind})", f"/unique-tournament/8/season/{sid}/standings/{kind}")
        if nxt and nxt.get("events"):
            e = nxt["events"][0]
            t("Un partido", f"/event/{e['id']}")
            t("Cuotas del partido", f"/event/{e['id']}/odds/1/all")
            t("Últimos partidos de un equipo", f"/team/{e['homeTeam']['id']}/events/last/0")
        if lst and lst.get("events"):
            e = lst["events"][-1]
            t("Estadísticas de un partido jugado", f"/event/{e['id']}/statistics")
            lu = t("Alineaciones y datos de jugadores", f"/event/{e['id']}/lineups")
            t("Tarjetas (incidencias)", f"/event/{e['id']}/incidents")
            if lu:
                pl = ((lu.get("home") or {}).get("players") or [{}])[0]
                filas.append(("Ejemplo de datos de jugador", "", "", ", ".join(sorted((pl.get("statistics") or {}).keys()))[:300], ""))
    h = ["<!DOCTYPE html><meta charset=utf-8><title>Diagnóstico</title><style>body{font:14px system-ui;margin:20px}td,th{border:1px solid #ccc;padding:6px;vertical-align:top;text-align:left}td.c{font-weight:700}.ok{color:#0a7a3f}.ko{color:#b42318}code{font-size:12px;word-break:break-all}</style>",
         f"<h2>Diagnóstico de Sofascore</h2><p>Motor: {STATE['motor']} · Python {sys.version.split()[0]} · fecha {fecha}</p><table><tr><th>Qué</th><th>Código</th><th>Campos</th><th>Dirección / respuesta</th></tr>"]
    esc = lambda x: str(x).replace("&", "&amp;").replace("<", "&lt;")
    for nombre, path, code, keys, txt in filas:
        cls = "ok" if code == 200 else "ko"
        h.append(f"<tr><td>{esc(nombre)}</td><td class='c {cls}'>{esc(code)}</td><td>{esc(keys)}</td><td><code>{esc(path)}</code><br><code>{esc(txt[:160]) if code != 200 else ''}</code></td></tr>")
    h.append("</table><p>Haz una captura de esta página y mándasela a Claude.</p>")
    return "".join(h)

# ---------------------------------------------------------------- servidor web
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, body, ctype="application/json; charset=utf-8"):
        b = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code); self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store"); self.send_header("Content-Length", str(len(b)))
        self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urllib.parse.urlparse(self.path); q = dict(urllib.parse.parse_qsl(u.query))
        try:
            if u.path in ("/", "/index.html"):
                with open(os.path.join(BASE, "web", "index.html"), "rb") as f:
                    return self.send(200, f.read(), "text/html; charset=utf-8")
            if u.path == "/api/estado":
                return self.send(200, {**STATE, "ligas": LIGAS, "peso_mercado": PESO_MERCADO})
            if u.path == "/api/partidos":
                fecha = q.get("fecha") or dt.date.today().isoformat()
                return self.send(200, {"fecha": fecha, "partidos": day_fixtures(fecha), "estado": STATE})
            if u.path == "/api/analisis":
                return self.send(200, {"analisis": analyze(int(q["id"])), "estado": STATE})
            if u.path == "/api/diagnostico":
                return self.send(200, diagnostico(q.get("fecha") or dt.date.today().isoformat()).encode("utf-8"), "text/html; charset=utf-8")
            if u.path == "/api/limpiar_cache":
                for fn in os.listdir(CACHE_DIR):
                    if fn.endswith(".json"): os.remove(os.path.join(CACHE_DIR, fn))
                return self.send(200, {"ok": True})
            return self.send(404, {"error": "No encontrado"})
        except ApiError as e:
            return self.send(502, {"error": str(e), "estado": STATE})
        except Exception as e:
            return self.send(500, {"error": f"Error interno: {e!r}", "estado": STATE})

def main():
    for fn in os.listdir(CACHE_DIR):   # borra errores guardados por versiones anteriores
        fp = os.path.join(CACHE_DIR, fn)
        try:
            if os.path.getsize(fp) <= 4: os.remove(fp)
        except OSError:
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    url = f"http://localhost:{PORT}"
    print("=" * 62)
    print(" Picks Fútbol en marcha:", url)
    print(" Modo DEMOSTRACIÓN (datos inventados)" if DEMO else " Datos: Sofascore (" + STATE["motor"] + ")")
    if not DEMO and not SESSION:
        print(" Aviso: curl_cffi no está instalado; Sofascore podría bloquear las consultas.")
    print(" Deja esta ventana abierta mientras uses la app. Ciérrala para salir.")
    print("=" * 62)
    if "--no-browser" not in sys.argv:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass

if __name__ == "__main__":
    main()
