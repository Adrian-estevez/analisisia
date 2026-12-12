# -*- coding: utf-8 -*-
"""
Picks Fútbol: analizador local de partidos con fuentes gratuitas y oficiales.
  · football-data.org  -> partidos, resultados y clasificaciones (clave gratis)
  · The Odds API       -> cuotas de muchas casas a la vez (clave gratis, 500 créditos al mes)
Solo usa la librería estándar de Python 3.9+. Se abre en http://localhost:8765
"""
import configparser, csv, datetime as dt, difflib, hashlib, io, json, math, os, random, sys, threading, time, unicodedata, zlib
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
FD_KEY = C("clave_football_data")
ODDS_KEY = C("clave_odds_api")
DEMO = C("modo", "real").lower() == "demo" or (not FD_KEY and not ODDS_KEY)
PESO_MERCADO = float(C("peso_mercado", "0.5").replace(",", "."))
REGION = C("region_casas", "eu") or "eu"
CUOTAS_GOLES = C("cuotas_goles", "no").lower() in ("si", "sí", "yes", "1", "true")
HORAS_CUOTAS = float(C("horas_cache_cuotas", "12").replace(",", "."))
JUGADORES_ESPN = C("estadisticas_jugadores", "espn").lower() == "espn"
PORT = int(C("puerto", "8765"))

# código, nombre, código football-data (o None), clave The Odds API (o None)
LEAGUES = [("CL", "Champions League", "CL", "soccer_uefa_champs_league"),
           ("EL", "Europa League", None, "soccer_uefa_europa_league"),
           ("ECL", "Conference League", None, "soccer_uefa_europa_conference_league"),
           ("PD", "LaLiga", "PD", "soccer_spain_la_liga"),
           ("SD", "LaLiga Hypermotion", None, "soccer_spain_segunda_division"),
           ("CDR", "Copa del Rey", None, "soccer_spain_copa_del_rey"),
           ("PL", "Premier League", "PL", "soccer_epl"),
           ("ELC", "Championship", "ELC", "soccer_efl_champ"),
           ("FAC", "FA Cup", None, "soccer_fa_cup"),
           ("SA", "Serie A", "SA", "soccer_italy_serie_a"),
           ("CI", "Coppa Italia", None, "soccer_italy_coppa_italia"),
           ("BL1", "Bundesliga", "BL1", "soccer_germany_bundesliga"),
           ("DFB", "DFB-Pokal", None, "soccer_germany_dfb_pokal"),
           ("FL1", "Ligue 1", "FL1", "soccer_france_ligue_one"),
           ("PPL", "Primeira Liga", "PPL", "soccer_portugal_primeira_liga"),
           ("DED", "Eredivisie", "DED", "soccer_netherlands_eredivisie"),
           ("BSA", "Brasileirão", "BSA", "soccer_brazil_campeonato")]
LG = {l[0]: l for l in LEAGUES}
_lig = [x.strip().upper() for x in C("ligas", "CL, EL, ECL, PD, PL, SA, BL1, FL1, SD, CDR, PPL, DED").split(",") if x.strip()]
LIGAS = [x for x in _lig if x in LG] or [l[0] for l in LEAGUES]
FD_BY_CODE = {l[2]: l[0] for l in LEAGUES if l[2]}

STATE = {"demo": DEMO, "fd": bool(FD_KEY), "odds": bool(ODDS_KEY), "creditos": None, "consultas": 0, "aviso": None}
LOCK = threading.Lock()
FD_LOCK = threading.Lock()
_fd_calls = []          # football-data gratis: máximo 10 consultas por minuto
FIXTURES = {}           # id -> partido (se rellena al listar un día)

class ApiError(Exception):
    pass

def _get_json(url, headers):
    req = urllib.request.Request(url, headers={"User-Agent": "PicksFutbol/1.0", **headers})
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status, json.loads(r.read().decode("utf-8")), dict(r.headers)
    except urllib.error.HTTPError as e:
        try: body = json.loads(e.read().decode("utf-8"))
        except Exception: body = None
        return e.code, body, dict(e.headers or {})
    except urllib.error.URLError:
        raise ApiError("No hay conexión a internet.")

def cached(key, ttl, loader):
    fn = os.path.join(CACHE_DIR, hashlib.sha1(key.encode()).hexdigest() + ".json")
    if os.path.exists(fn) and time.time() - os.path.getmtime(fn) < ttl:
        with open(fn, encoding="utf-8") as f:
            return json.load(f)
    data = loader()
    with open(fn, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    return data

def fd(path, ttl):
    """football-data.org v4 con caché y respetando 10 consultas por minuto."""
    def load():
        if DEMO: return demo_fd(path)
        if not FD_KEY: raise ApiError("Falta la clave de football-data.org en config.ini.")
        with FD_LOCK:
            now = time.time()
            while len(_fd_calls) >= 9 and now - _fd_calls[0] < 61:
                time.sleep(61 - (now - _fd_calls[0])); now = time.time()
                while _fd_calls and now - _fd_calls[0] >= 61: _fd_calls.pop(0)
            _fd_calls.append(time.time())
            code, body, _ = _get_json("https://api.football-data.org/v4" + path, {"X-Auth-Token": FD_KEY})
        with LOCK: STATE["consultas"] += 1
        if code == 200: return body
        msg = (body or {}).get("message", "")
        if code in (400, 401, 403) and "token" in msg.lower(): raise ApiError("La clave de football-data.org no es válida. Revísala en config.ini.")
        if code == 403: raise ApiError("Esta competición no está en el plan gratis de football-data.org.")
        if code == 429: raise ApiError("football-data.org: demasiadas consultas seguidas. Espera un minuto.")
        if code == 404: return None
        raise ApiError(f"football-data.org respondió {code}: {msg}")
    return cached("fd" + path, ttl, load)

def odds_sport(sport):
    """Cuotas de todos los próximos partidos de una competición (cuesta 1 crédito por mercado)."""
    markets = "h2h,totals" if CUOTAS_GOLES else "h2h"
    def load():
        if DEMO: return demo_odds(sport)
        if not ODDS_KEY: return []
        q = urllib.parse.urlencode({"apiKey": ODDS_KEY, "regions": REGION, "markets": markets, "oddsFormat": "decimal", "dateFormat": "iso"})
        code, body, hdr = _get_json(f"https://api.the-odds-api.com/v4/sports/{sport}/odds?{q}", {})
        with LOCK:
            STATE["consultas"] += 1
            rem = {k.lower(): v for k, v in hdr.items()}.get("x-requests-remaining")
            if rem is not None: STATE["creditos"] = int(float(rem))
        if code == 200: return body or []
        msg = (body or {}).get("message", "") if isinstance(body, dict) else ""
        if code == 401: raise ApiError("La clave de The Odds API no es válida o se han gastado los créditos del mes. " + msg)
        if code == 422 or code == 404: return []      # competición sin cuotas ahora mismo
        if code == 429: raise ApiError("The Odds API: demasiadas consultas seguidas. Espera un momento.")
        raise ApiError(f"The Odds API respondió {code}: {msg}")
    return cached(f"odds/{sport}/{markets}/{REGION}", HORAS_CUOTAS * 3600, load)

# ---------------------------------------------------------------- nombres de equipos
STOP = {"fc", "cf", "ac", "afc", "sc", "cd", "ud", "sd", "rcd", "club", "de", "del", "la", "sv", "fk", "sk", "ssc", "as", "us", "rc",
        "calcio", "futbol", "football", "1", "04", "05", "07", "1899", "1900", "1909", "bc", "ca", "cp", "sad", "if", "bk", "vfb", "vfl", "tsg", "rb"}
ALIAS = {"internazionale": "inter", "manchester united": "man united", "manchester city": "man city", "wolverhampton wanderers": "wolves",
         "tottenham hotspur": "tottenham", "paris saint germain": "psg", "bayern munchen": "bayern munich", "atletico madrid": "atletico",
         "club atletico de madrid": "atletico", "athletic club": "athletic bilbao", "borussia monchengladbach": "gladbach",
         "nottingham forest": "nottm forest", "brighton hove albion": "brighton", "sporting clube de portugal": "sporting",
         "ath madrid": "atletico", "ath bilbao": "athletic bilbao", "paris sg": "psg", "m gladbach": "gladbach", "nott m forest": "nottm forest",
         "espanol": "espanyol", "sp lisbon": "sporting", "sporting lisbon": "sporting", "fc porto": "porto", "ein frankfurt": "frankfurt",
         "eintracht frankfurt": "frankfurt", "olympique lyonnais": "lyon", "olympique de marseille": "marseille", "olympique marseille": "marseille", "fc koln": "koln", "fc cologne": "koln", "leverkusen": "bayer leverkusen", "bayer bayer leverkusen": "bayer leverkusen"}
def norm(name):
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = "".join(ch if ch.isalnum() else " " for ch in s)
    s = " ".join(s.split())
    for a, b in ALIAS.items():
        if a in s: s = s.replace(a, b)
    return " ".join(t for t in s.split() if t not in STOP) or s

def same_team(a, b):
    x, y = norm(a), norm(b)
    if not x or not y: return 0.0
    if x == y or x in y or y in x: return 1.0
    tx, ty = set(x.split()), set(y.split())
    jac = len(tx & ty) / max(len(tx | ty), 1)
    return max(jac, difflib.SequenceMatcher(None, x, y).ratio())

def local_day(iso):
    return dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone().date().isoformat()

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

DISP = {"corners": 14, "yellow": 9, "fouls": 25, "sot": 14, "shots": 18}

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


# ---------------------------------------------------------------- partidos del día
ESTADOS = {"SCHEDULED": "notstarted", "TIMED": "notstarted", "IN_PLAY": "inprogress", "PAUSED": "inprogress",
           "LIVE": "inprogress", "FINISHED": "finished", "AWARDED": "finished"}
ESTADO_TXT = {"POSTPONED": "Aplazado", "SUSPENDED": "Suspendido", "CANCELLED": "Cancelado", "PAUSED": "Descanso"}

def day_fixtures(fecha):
    d0 = dt.date.fromisoformat(fecha)
    hoy = dt.date.today()
    STATE["aviso"] = None
    by_lg = {}
    fd_codes = [LG[c][2] for c in LIGAS if LG[c][2]]
    if (FD_KEY or DEMO) and fd_codes:
        ttl = 1800 if d0 >= hoy - dt.timedelta(days=1) else 7 * 86400
        r = fd(f"/matches?dateFrom={d0 - dt.timedelta(days=1)}&dateTo={d0 + dt.timedelta(days=1)}&competitions={','.join(fd_codes)}", ttl)
        for m in (r or {}).get("matches", []):
            code = FD_BY_CODE.get((m.get("competition") or {}).get("code"))
            if code and local_day(m["utcDate"]) == fecha:
                by_lg.setdefault(code, []).append(m)
    out = []
    for code in LIGAS:
        _, nombre, fdc, osport = LG[code]
        evs = []
        tiene_fd = bool(fdc and (FD_KEY or DEMO))
        # solo se gastan créditos de cuotas si hay partidos ese día (o si football-data no cubre la competición)
        if osport and (ODDS_KEY or DEMO) and d0 >= hoy and (not tiene_fd or code in by_lg):
            try:
                evs = [e for e in odds_sport(osport) if local_day(e["commence_time"]) == fecha]
            except ApiError as e:
                STATE["aviso"] = str(e)
        usados = set()
        for m in by_lg.get(code, []):
            t0 = dt.datetime.fromisoformat(m["utcDate"].replace("Z", "+00:00"))
            mejor, score = None, 0
            for e in evs:
                if e["id"] in usados: continue
                t1 = dt.datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00"))
                if abs((t1 - t0).total_seconds()) > 3 * 3600: continue
                sc = min(same_team(m["homeTeam"].get("name"), e["home_team"]), same_team(m["awayTeam"].get("name"), e["away_team"]))
                sc2 = min(same_team(m["homeTeam"].get("shortName") or "", e["home_team"]), same_team(m["awayTeam"].get("shortName") or "", e["away_team"]))
                sc = max(sc, sc2)
                if sc > score: mejor, score = e, sc
            ev = mejor if score >= 0.75 else None
            if ev: usados.add(ev["id"])
            ft = (m.get("score") or {}).get("fullTime") or {}
            fid = f"fd{m['id']}"
            item = {"id": fid, "inicio": m["utcDate"], "estado": ESTADOS.get(m["status"], "notstarted"),
                    "estado_txt": ESTADO_TXT.get(m["status"], ""), "liga": nombre, "liga_id": code, "pais": "",
                    "ronda": f"Jornada {m['matchday']}" if m.get("matchday") else "",
                    "local": m["homeTeam"].get("shortName") or m["homeTeam"].get("name"),
                    "visitante": m["awayTeam"].get("shortName") or m["awayTeam"].get("name"),
                    "goles": [ft.get("home"), ft.get("away")], "cuotas": bool(ev)}
            FIXTURES[fid] = {"item": item, "code": code, "fd": m, "ev": ev}
            out.append(item)
        if not (tiene_fd and code in by_lg):          # competiciones que solo vienen de The Odds API
            for e in evs:
                if e["id"] in usados: continue
                fid = f"od{e['id']}"
                item = {"id": fid, "inicio": e["commence_time"], "estado": "notstarted", "estado_txt": "", "liga": nombre,
                        "liga_id": code, "pais": "", "ronda": "", "local": e["home_team"], "visitante": e["away_team"],
                        "goles": [None, None], "cuotas": True}
                FIXTURES[fid] = {"item": item, "code": code, "fd": None, "ev": e}
                out.append(item)
    orden = {c: i for i, c in enumerate(LIGAS)}
    out.sort(key=lambda x: (orden.get(x["liga_id"], 99), x["inicio"]))
    return out

# ---------------------------------------------------------------- estadísticas de partido (football-data.co.uk, CSV gratuitos)
DIV = {"PD": "SP1", "SD": "SP2", "PL": "E0", "ELC": "E1", "SA": "I1", "BL1": "D1", "FL1": "F1", "PPL": "P1", "DED": "N1"}
DIV_FD = {v: LG[k][2] for k, v in DIV.items() if LG[k][2]}
ALL_DIVS = ["SP1", "E0", "I1", "D1", "F1", "P1", "N1", "SP2", "E1", "B1", "T1", "SC0", "G1"]
N_RECIENTES = int(C("partidos_recientes", "8"))

def season_code(d=None):
    d = d or dt.date.today()
    y = d.year if d.month >= 7 else d.year - 1
    return f"{y % 100:02d}{(y + 1) % 100:02d}"

def load_div(div):
    """Partidos jugados de una liga esta temporada, con tiros, córners, faltas y tarjetas."""
    def load():
        if DEMO: return demo_csv(div)
        for sc in (season_code(), season_code(dt.date.today() - dt.timedelta(days=200))):
            url = f"https://www.football-data.co.uk/mmz4281/{sc}/{div}.csv"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "PicksFutbol/1.0"})
                with urllib.request.urlopen(req, timeout=25) as r:
                    raw = r.read().decode("utf-8-sig", "replace")
            except Exception:
                continue
            rows = []
            for row in csv.DictReader(io.StringIO(raw)):
                if not row.get("HomeTeam") or not row.get("FTHG"): continue
                rows.append({k: row.get(k, "") for k in ("Date", "HomeTeam", "AwayTeam", "FTHG", "FTAG", "HS", "AS", "HST", "AST", "HF", "AF", "HC", "AC", "HY", "AY", "HR", "AR")})
            if rows: return rows
        return []
    return cached(f"csv/{div}/{season_code()}", 12 * 3600, load)

def _date(s):
    for f in ("%d/%m/%Y", "%d/%m/%y"):
        try: return dt.datetime.strptime(s, f).date()
        except Exception: pass
    return dt.date.min

def team_recent(name, divs):
    """Medias de los últimos partidos de un equipo, buscándolo en las ligas indicadas."""
    best, bdiv, bname = 0, None, None
    for div in divs:
        try: rows = load_div(div)
        except Exception: continue
        for t in {r["HomeTeam"] for r in rows}:
            sc = same_team(name, t)
            if sc > best: best, bdiv, bname = sc, div, t
        if best >= 0.95: break
    if best < 0.75: return None
    ms = [r for r in load_div(bdiv) if bname in (r["HomeTeam"], r["AwayTeam"])]
    ms.sort(key=lambda r: _date(r["Date"]))
    ms = ms[-N_RECIENTES:]
    f = lambda v: float(v) if str(v).strip() not in ("", "NA") else None
    keys = {"corners": ("HC", "AC"), "fouls": ("HF", "AF"), "sot": ("HST", "AST"), "shots": ("HS", "AS"), "goals": ("FTHG", "FTAG")}
    agg = {k: [0.0, 0.0, 0] for k in list(keys) + ["yellow"]}
    for r in ms:
        home = r["HomeTeam"] == bname
        for k, (h, a) in keys.items():
            vh, va = f(r[h]), f(r[a])
            if vh is None or va is None: continue
            mine, opp = (vh, va) if home else (va, vh)
            agg[k][0] += mine; agg[k][1] += opp; agg[k][2] += 1
        yh, ya, rh, ra = f(r["HY"]), f(r["AY"]), f(r["HR"]) or 0, f(r["AR"]) or 0
        if yh is not None and ya is not None:
            mine, opp = (yh + rh, ya + ra) if home else (ya + ra, yh + rh)
            agg["yellow"][0] += mine; agg["yellow"][1] += opp; agg["yellow"][2] += 1
    out = {"n": len(ms), "div": bdiv, "nombre_csv": bname}
    for k, (a, b, n) in agg.items():
        if n: out[k] = {"favor": a / n, "contra": b / n}
    return out if "corners" in out else None

def scorers(fdc):
    if not fdc or not (FD_KEY or DEMO): return []
    try:
        d = fd(f"/competitions/{fdc}/scorers?limit=60", 12 * 3600)
    except ApiError:
        return []
    return (d or {}).get("scorers", [])

# ---------------------------------------------------------------- jugadores (ESPN, API pública sin clave)
ESPN_LG = {"CL": "uefa.champions", "EL": "uefa.europa", "ECL": "uefa.europa.conf", "PD": "esp.1", "SD": "esp.2", "CDR": "esp.copa_del_rey",
           "PL": "eng.1", "ELC": "eng.2", "FAC": "eng.fa", "SA": "ita.1", "CI": "ita.coppa_italia", "BL1": "ger.1", "DFB": "ger.dfb_pokal",
           "FL1": "fra.1", "PPL": "por.1", "DED": "ned.1", "BSA": "bra.1"}
ESPN_API = "https://site.api.espn.com/apis/site/v2/sports/soccer"
_espn_last = [0.0]
ESPN_LOCK = threading.Lock()

def espn(path, ttl):
    def load():
        if DEMO: return demo_espn(path)
        with ESPN_LOCK:
            w = 0.25 - (time.time() - _espn_last[0])
            if w > 0: time.sleep(w)
            code, body, _ = _get_json(ESPN_API + path, {})
            _espn_last[0] = time.time()
        with LOCK: STATE["consultas"] += 1
        return body if code == 200 else None
    return cached("espn" + path, ttl, load)

STAT_NAMES = {"totalShots": "shots", "SH": "shots", "shotsOnTarget": "sot", "ST": "sot", "foulsCommitted": "fc", "FC": "fc",
              "foulsSuffered": "fd", "FA": "fd", "yellowCards": "y", "YC": "y", "redCards": "r", "RC": "r",
              "totalGoals": "goles", "G": "goles", "goalAssists": "asist", "A": "asist"}

def _stats(entry):
    out = {}
    for st in entry.get("stats") or []:
        k = STAT_NAMES.get(st.get("name")) or STAT_NAMES.get(st.get("abbreviation"))
        if not k: continue
        v = st.get("value", st.get("displayValue"))
        try: out[k] = float(v)
        except Exception: pass
    return out

def espn_find(code, inicio, hn, an):
    """Busca el partido en el calendario de ESPN y devuelve (liga, id de evento, id local, id visitante)."""
    lg = ESPN_LG.get(code)
    if not lg: return None
    t0 = dt.datetime.fromisoformat(inicio.replace("Z", "+00:00"))
    best, bsc = None, 0
    for dd in (0, -1, 1):
        day = (t0 + dt.timedelta(days=dd)).strftime("%Y%m%d")
        sb = espn(f"/{lg}/scoreboard?dates={day}", 3 * 3600) or {}
        for ev in sb.get("events", []):
            comp = (ev.get("competitions") or [{}])[0]
            cs = {c.get("homeAway"): c.get("team", {}) for c in comp.get("competitors", [])}
            if "home" not in cs or "away" not in cs: continue
            sh = max(same_team(cs["home"].get(k, "") or "", hn) for k in ("displayName", "shortDisplayName", "name"))
            sa = max(same_team(cs["away"].get(k, "") or "", an) for k in ("displayName", "shortDisplayName", "name"))
            sc = min(sh, sa)
            if sc > bsc: best, bsc = (lg, ev["id"], cs["home"].get("id"), cs["away"].get("id")), sc
        if bsc >= 0.95: break
    return best if bsc >= 0.75 else None

def espn_team_games(lg, team_id):
    """Últimos partidos terminados del equipo (todas las competiciones si ESPN lo permite)."""
    evs = []
    for liga in ("all", lg):
        d = espn(f"/{liga}/teams/{team_id}/schedule", 6 * 3600) or {}
        for ev in d.get("events", []):
            comp = (ev.get("competitions") or [{}])[0]
            st = ((comp.get("status") or ev.get("status") or {}).get("type") or {})
            if st.get("completed") or st.get("state") == "post":
                lslug = ((ev.get("league") or {}).get("slug")) or liga if liga != "all" else ((ev.get("league") or {}).get("slug") or lg)
                evs.append((ev.get("date", ""), ev["id"], lslug))
        if evs: break
    evs.sort()
    seen, out = set(), []
    for d, i, l in reversed(evs):
        if i in seen: continue
        seen.add(i); out.append((i, l))
        if len(out) >= N_RECIENTES: break
    return out

def espn_players(lg, team_id, games):
    agg, n = {}, 0
    for eid, liga in games:
        sm = espn(f"/{liga}/summary?event={eid}", 10 ** 9)
        if not sm and liga != lg: sm = espn(f"/{lg}/summary?event={eid}", 10 ** 9)
        if not sm: continue
        ros = next((r for r in sm.get("rosters", []) if str((r.get("team") or {}).get("id")) == str(team_id)), None)
        if not ros: continue
        n += 1
        for p in ros.get("roster", []):
            st = _stats(p)
            starter = bool(p.get("starter")); sin = bool(p.get("subbedIn")); sout = bool(p.get("subbedOut"))
            if not starter and not sin: continue
            mins = (68 if sout else 90) if starter else 22
            ath = p.get("athlete") or {}
            pid = ath.get("id") or ath.get("displayName")
            a = agg.setdefault(pid, {"nombre": ath.get("displayName", ""), "pos": (p.get("position") or {}).get("abbreviation", ""),
                                     "pj": 0, "titular": 0, "min": 0, "sot": 0, "shots": 0, "fc": 0, "fd": 0, "goles": 0, "y": 0})
            a["pj"] += 1; a["titular"] += starter; a["min"] += mins
            for k in ("sot", "shots", "fc", "fd", "goles", "y"): a[k] += st.get(k, 0)
    return agg, n

POS_ES = {"G": "Portero", "GK": "Portero", "D": "Defensa", "CB": "Defensa", "LB": "Defensa", "RB": "Defensa", "M": "Centrocampista",
          "CM": "Centrocampista", "DM": "Centrocampista", "AM": "Centrocampista", "F": "Delantero", "FW": "Delantero", "ST": "Delantero",
          "LW": "Delantero", "RW": "Delantero", "CF": "Delantero"}

def players_from_espn(code, it, lh, la, rs_h, rs_a, notas):
    if not JUGADORES_ESPN: return None
    found = espn_find(code, it["inicio"], it["local"], it["visitante"])
    if not found: return None
    lg, eid, hid, aid = found
    xi = set()
    mins_to_ko = (dt.datetime.fromisoformat(it["inicio"].replace("Z", "+00:00")) - dt.datetime.now(dt.timezone.utc)).total_seconds() / 60
    if -130 < mins_to_ko < 100:
        sm = espn(f"/{lg}/summary?event={eid}", 600) or {}
        xi = {(p.get("athlete") or {}).get("id") for r in sm.get("rosters", []) for p in r.get("roster", []) if p.get("starter")}
        xi.discard(None)
        if xi: notas.append("Alineaciones oficiales cargadas: los titulares están marcados con ★.")
    jug = []
    for side, team, lam_t, rs in (("local", hid, lh, rs_h), ("visitante", aid, la, rs_a)):
        agg, n = espn_players(lg, team, espn_team_games(lg, team))
        if not n: continue
        avg_gf = rs["goals"]["favor"] if rs and rs.get("goals") else None
        ctx = min(max(lam_t / max(avg_gf, 0.4), 0.6), 1.6) if avg_gf else 1.0
        for pid, a in agg.items():
            if a["min"] < 90 or a["pj"] < 2: continue
            per = lambda v: v / a["min"] * 90
            m_exp = min(a["min"] / n, 90)
            if xi: m_exp = max(m_exp, 82) if pid in xi else min(m_exp, 22)
            f90 = m_exp / 90
            r_sot, r_sh, r_gl = per(a["sot"]) * ctx, per(a["shots"]) * ctx, per(a["goles"]) * ctx
            r_fc, r_fd, r_y = per(a["fc"]), per(a["fd"]), per(a["y"])
            jug.append({"equipo": side, "nombre": a["nombre"], "posicion": POS_ES.get(a["pos"], a["pos"]), "titular": pid in xi,
                        "pj": a["pj"], "minutos": a["min"], "min_esperados": round(m_exp), "muestra": n,
                        "por90": {"tiros_puerta": round(r_sot, 2), "tiros": round(r_sh, 2), "goles": round(r_gl, 2),
                                  "faltas_hechas": round(r_fc, 2), "faltas_recibidas": round(r_fd, 2), "amarillas": round(r_y, 2)},
                        "p": {"gol": round(p_at_least(r_gl * f90, 1), 4),
                              "tiro_puerta_1": round(p_at_least(r_sot * f90, 1), 4), "tiro_puerta_2": round(p_at_least(r_sot * f90, 2), 4),
                              "tiro_1": round(p_at_least(r_sh * f90, 1), 4), "tiro_2": round(p_at_least(r_sh * f90, 2), 4),
                              "falta_hecha_1": round(p_at_least(r_fc * f90, 1), 4), "falta_hecha_2": round(p_at_least(r_fc * f90, 2), 4),
                              "falta_recibida_1": round(p_at_least(r_fd * f90, 1), 4), "falta_recibida_2": round(p_at_least(r_fd * f90, 2), 4),
                              "amarilla": round(p_at_least(r_y * f90, 1), 4)}})
    if not jug: return None
    jug.sort(key=lambda j: -j["min_esperados"] * (j["por90"]["tiros"] + j["por90"]["faltas_hechas"] + 0.1))
    return jug

# ---------------------------------------------------------------- análisis
def market(id_, grupo, nombre, p, cuota=None, ok=True, casa=None):
    p = max(min(p, 0.999), 0.001)
    ev = (p * cuota - 1) if cuota else None
    return {"id": id_, "grupo": grupo, "nombre": nombre, "p": round(p, 4), "justa": round(1 / p, 2),
            "cuota": cuota, "casa": casa if cuota else None, "valor": round(ev, 4) if ev is not None else None, "pick": ok}

def devig(prices):
    inv = [1 / x for x in prices]
    s = sum(inv)
    return [v / s for v in inv], s - 1

def standings_model(fdc, m):
    st = fd(f"/competitions/{fdc}/standings", 6 * 3600)
    if not st or not st.get("standings"): return None, {}
    tabs = {}
    for s in st["standings"]:
        tabs.setdefault(s.get("type", "TOTAL"), []).extend(s.get("table", []))
    total, home, away = tabs.get("TOTAL", []), tabs.get("HOME", []), tabs.get("AWAY", [])
    def avg(rows, k="goalsFor"):
        pj = sum(r.get("playedGames", 0) for r in rows)
        return sum(r.get(k, 0) for r in rows) / pj if pj else None
    lh, la = avg(home), avg(away)
    if not lh or not la:
        a = avg(total) or 1.35
        lh, la = a * 1.12, a * 0.88
    row = lambda rows, t: next((r for r in rows if r["team"]["id"] == t), None)
    hid, aid = m["homeTeam"]["id"], m["awayTeam"]["id"]
    th, ta = row(total, hid), row(total, aid)
    rh, ra = row(home, hid) or th, row(away, aid) or ta
    if not rh or not ra: return None, {}
    hp, ap = rh.get("playedGames", 0), ra.get("playedGames", 0)
    h_for = shrink(rh["goalsFor"] / hp if hp else lh, hp, lh)
    h_ag = shrink(rh["goalsAgainst"] / hp if hp else la, hp, la)
    a_for = shrink(ra["goalsFor"] / ap if ap else la, ap, la)
    a_ag = shrink(ra["goalsAgainst"] / ap if ap else lh, ap, lh)
    lam = ((h_for / lh) * (a_ag / lh) * lh, (a_for / la) * (h_ag / la) * la)
    tabla = {}
    for side, r in (("local", th), ("visitante", ta)):
        if r:
            forma = (r.get("form") or "").replace(",", "").replace("W", "V").replace("D", "E").replace("L", "D")
            tabla[side] = {"puesto": r.get("position"), "puntos": r.get("points"),
                           "forma": forma or f"{r.get('won', 0)}V {r.get('draw', 0)}E {r.get('lost', 0)}D"}
    return lam, tabla

def market_odds(ev):
    """Consenso sin margen (Pinnacle si está; si no, media de casas) y mejor cuota de cada resultado."""
    res = {"cons": None, "fuente": "", "margen": None, "best": {}, "tot_best": {}, "over25": None, "n": 0}
    if not ev: return res
    h2h, margins, ov = [], [], []
    for b in ev.get("bookmakers", []):
        for mk in b.get("markets", []):
            if mk["key"] == "h2h":
                o = {x["name"]: x["price"] for x in mk["outcomes"]}
                trio = (o.get(ev["home_team"]), o.get("Draw"), o.get(ev["away_team"]))
                if all(trio):
                    h2h.append((b["key"], trio)); margins.append(sum(1 / x for x in trio) - 1)
                    for k, v in zip(("1", "X", "2"), trio):
                        if v > res["best"].get(k, (0, ""))[0]: res["best"][k] = (v, b["title"])
            elif mk["key"] == "totals":
                pair = {}
                for x in mk["outcomes"]:
                    key = (x["name"], float(x.get("point", 0)))
                    if x["price"] > res["tot_best"].get(key, (0, ""))[0]: res["tot_best"][key] = (x["price"], b["title"])
                    if float(x.get("point", 0)) == 2.5: pair[x["name"]] = x["price"]
                if "Over" in pair and "Under" in pair: ov.append(devig([pair["Over"], pair["Under"]])[0][0])
    res["n"] = len(h2h)
    if h2h:
        pin = [t for k, t in h2h if k == "pinnacle"]
        if pin:
            res["cons"], _ = devig(list(pin[0])); res["fuente"] = "Pinnacle"
        else:
            ps = [devig(list(t))[0] for _, t in h2h]
            res["cons"] = [sum(p[i] for p in ps) / len(ps) for i in range(3)]
            res["fuente"] = f"media de {len(h2h)} casas"
        res["margen"] = sorted(margins)[len(margins) // 2]
    if ov: res["over25"] = sum(ov) / len(ov)
    return res

def _more(a, b):
    """P(X > Y) con X, Y independientes de Poisson (quién saca más córners)."""
    pa, pb = pois(a, 30), pois(b, 30)
    return sum(pa[i] * sum(pb[:i]) for i in range(31))

def analyze(fid):
    f = FIXTURES.get(fid)
    if not f: raise ApiError("Vuelve a cargar la lista de partidos y elige el partido otra vez.")
    it, code, m, ev = f["item"], f["code"], f["fd"], f["ev"]
    hn, an = it["local"], it["visitante"]
    fdc = LG[code][2]
    notas = []
    lam_model, tabla = (None, {})
    if m and fdc:
        try: lam_model, tabla = standings_model(fdc, m)
        except ApiError as e: notas.append(str(e))
    mo = market_odds(ev)
    p_model = hda(score_matrix(*lam_model)) if lam_model else None
    if mo["cons"] and p_model:
        target = [PESO_MERCADO * mo["cons"][i] + (1 - PESO_MERCADO) * p_model[i] for i in range(3)]
    elif mo["cons"]:
        target = mo["cons"]
        notas.append("Probabilidades sacadas del consenso de las casas: esta competición no tiene clasificación en el plan gratis de football-data.")
    elif p_model:
        target = None
    else:
        target = None
        notas.append("Sin clasificación ni cuotas para este partido: el modelo usa valores medios.")
    lam = fit_lambdas(target, lam_model or (1.4, 1.1)) if target else (lam_model or (1.4, 1.1))
    if mo["over25"] is not None:              # nivel de goles: el del mercado de más/menos 2,5
        M = score_matrix(*lam)
        cur = sum(M[i][j] for i in range(11) for j in range(11) if i + j > 2)
        tgt = (PESO_MERCADO if lam_model else 1.0) * mo["over25"] + (1 - (PESO_MERCADO if lam_model else 1.0)) * cur
        for _ in range(30):
            M = score_matrix(*lam)
            cur = sum(M[i][j] for i in range(11) for j in range(11) if i + j > 2)
            if abs(cur - tgt) < 0.003: break
            k = 1.03 if cur < tgt else 0.97
            lam = (lam[0] * k, lam[1] * k)
    if not ev:
        notas.append("Sin cuotas de las casas para este partido. Escribe las de tu casa para ver el valor." if (ODDS_KEY or DEMO)
                     else "Añade tu clave gratuita de The Odds API en config.ini para ver cuotas y valor.")
    lh, la = lam
    M = score_matrix(lh, la)
    N = len(M) - 1
    def S(cond):
        return sum(M[i][j] for i in range(N + 1) for j in range(N + 1) if cond(i, j))
    H, X, A = hda(M)
    b = mo["best"]
    bo = lambda k: {"cuota": b[k][0], "casa": b[k][1]} if k in b else {}
    mk = [market("1", "Resultado", f"Gana {hn}", H, **bo("1")),
          market("X", "Resultado", "Empate", X, **bo("X")),
          market("2", "Resultado", f"Gana {an}", A, **bo("2")),
          market("1X", "Doble oportunidad", f"{hn} o empate", H + X),
          market("X2", "Doble oportunidad", f"Empate o {an}", X + A),
          market("12", "Doble oportunidad", "No hay empate", H + A),
          market("DNB1", "Doble oportunidad", f"{hn} (empate no válido)", H / (H + A)),
          market("DNB2", "Doble oportunidad", f"{an} (empate no válido)", A / (H + A))]
    for g in (0.5, 1.5, 2.5, 3.5, 4.5):
        o = S(lambda i, j: i + j > g); s = str(g).replace(".", ",")
        bov = mo["tot_best"].get(("Over", g), (None, None)); bun = mo["tot_best"].get(("Under", g), (None, None))
        mk.append(market(f"O{g}", "Goles", f"Más de {s} goles", o, bov[0], g >= 1.5, bov[1]))
        mk.append(market(f"U{g}", "Goles", f"Menos de {s} goles", 1 - o, bun[0], 2 <= g <= 3.5, bun[1]))
    by = S(lambda i, j: i > 0 and j > 0)
    mk += [market("BTTS", "Goles", "Ambos marcan: sí", by), market("NOBTTS", "Goles", "Ambos marcan: no", 1 - by),
           market("HS", "Goles", f"{hn} marca", S(lambda i, j: i > 0)), market("AS", "Goles", f"{an} marca", S(lambda i, j: j > 0)),
           market("H15", "Goles", f"{hn} más de 1,5 goles", S(lambda i, j: i > 1)), market("A15", "Goles", f"{an} más de 1,5 goles", S(lambda i, j: j > 1)),
           market("HW0", "Resultado", f"{hn} gana sin recibir gol", S(lambda i, j: i > j and j == 0)),
           market("AW0", "Resultado", f"{an} gana sin recibir gol", S(lambda i, j: j > i and i == 0))]
    # córners, tarjetas, faltas y tiros (por equipo)
    divs = ([DIV[code]] if code in DIV else []) + [d for d in ALL_DIVS if d != DIV.get(code)]
    rs_h, rs_a = team_recent(hn, divs), team_recent(an, divs)
    if (not rs_h or not rs_a) and m:
        rs_h = rs_h or team_recent(m["homeTeam"].get("name", ""), divs)
        rs_a = rs_a or team_recent(m["awayTeam"].get("name", ""), divs)
    stats_out = {}
    if rs_h and rs_a:
        specs = [("corners", "Córners", (7.5, 8.5, 9.5, 10.5, 11.5), (3.5, 4.5, 5.5)),
                 ("yellow", "Tarjetas", (2.5, 3.5, 4.5, 5.5, 6.5), (1.5, 2.5)),
                 ("fouls", "Faltas", (19.5, 21.5, 23.5, 25.5), (9.5, 11.5)),
                 ("sot", "Tiros a puerta", (6.5, 7.5, 8.5, 9.5, 10.5), (3.5, 4.5, 5.5)),
                 ("shots", "Tiros", (20.5, 22.5, 24.5, 26.5), (10.5, 12.5, 14.5))]
        for k, label, lines, tlines in specs:
            if k not in rs_h or k not in rs_a: continue
            eh = (rs_h[k]["favor"] + rs_a[k]["contra"]) / 2
            ea = (rs_a[k]["favor"] + rs_h[k]["contra"]) / 2
            if k in ("sot", "shots"):             # más ataque esperado, más tiros
                gh, ga = rs_h.get("goals"), rs_a.get("goals")
                if gh and ga:
                    eh *= min(max(lh / max((gh["favor"] + ga["contra"]) / 2, 0.4), 0.75), 1.35)
                    ea *= min(max(la / max((ga["favor"] + gh["contra"]) / 2, 0.4), 0.75), 1.35)
            tot = eh + ea
            stats_out[k] = {"local": round(eh, 2), "visitante": round(ea, 2), "total": round(tot, 2)}
            lab = label.lower()
            for g in lines:
                po = nb_at_least(tot, int(g) + 1, DISP[k]); s = str(g).replace(".", ",")
                mk.append(market(f"{k}O{g}", label, f"Más de {s} {lab}", po))
                mk.append(market(f"{k}U{g}", label, f"Menos de {s} {lab}", 1 - po))
            for side, e, nm in (("H", eh, hn), ("A", ea, an)):
                for g in tlines:
                    s = str(g).replace(".", ",")
                    mk.append(market(f"{k}{side}{g}", label, f"{nm}: más de {s} {lab}", nb_at_least(e, int(g) + 1, DISP[k] / 2)))
            if k == "corners":
                mk.append(market("cornH", label, f"Más córners: {hn}", _more(eh, ea)))
                mk.append(market("cornA", label, f"Más córners: {an}", _more(ea, eh)))
        stats_out["muestra"] = {"local": rs_h["n"], "visitante": rs_a["n"]}
    else:
        notas.append("Sin estadísticas de córners, tarjetas y tiros para algún equipo (football-data.co.uk cubre las ligas nacionales principales).")

    # jugadores: ESPN (tiros, faltas, tarjetas) y, si no, la tabla de goleadores
    try:
        jug_espn = players_from_espn(code, it, lh, la, rs_h, rs_a, notas)
    except Exception:
        jug_espn = None
    jug = []
    for side, team_fd, rs, lam_t, nm in (("local", (m or {}).get("homeTeam"), rs_h, lh, hn), ("visitante", (m or {}).get("awayTeam"), rs_a, la, an)):
        fdc_t = fdc if fdc and code in DIV else (DIV_FD.get(rs["div"]) if rs else None)
        lst = scorers(fdc_t)
        avg_gf = rs["goals"]["favor"] if rs and rs.get("goals") else None
        ctx = min(max(lam_t / avg_gf, 0.6), 1.6) if avg_gf else 1.0
        for sc_ in lst:
            t = sc_.get("team") or {}
            if team_fd and fdc_t == fdc and t.get("id") != team_fd.get("id"): continue
            if not (team_fd and fdc_t == fdc) and same_team(t.get("name", ""), nm) < 0.75 and same_team(t.get("shortName") or "", nm) < 0.75: continue
            pj, gl = sc_.get("playedMatches") or 0, sc_.get("goals") or 0
            if pj < 2 or gl < 1: continue
            r = gl / pj * ctx
            jug.append({"equipo": side, "nombre": (sc_.get("player") or {}).get("name", ""), "posicion": (sc_.get("player") or {}).get("position") or "",
                        "pj": pj, "goles": gl, "asistencias": sc_.get("assists") or 0, "penaltis": sc_.get("penalties") or 0,
                        "min_esperados": 90, "titular": False, "muestra": pj,
                        "por90": {"goles": round(gl / pj, 2)},
                        "p": {"gol": round(p_at_least(r, 1), 4), "gol2": round(p_at_least(r, 2), 4)}})
    jug.sort(key=lambda j: -j["p"]["gol"])
    if jug_espn:
        jug = jug_espn
        for j in jug:
            nm, ok = j["nombre"], j["min_esperados"] >= 60 and j["pj"] >= 3
            mk.append(market(f"G-{nm}", "Goleador", f"{nm} marca", j["p"]["gol"], None, ok))
            mk.append(market(f"SOT-{nm}", "Jugador", f"{nm}: 1+ tiro a puerta", j["p"]["tiro_puerta_1"], None, ok))
            mk.append(market(f"SOT2-{nm}", "Jugador", f"{nm}: 2+ tiros a puerta", j["p"]["tiro_puerta_2"], None, False))
            mk.append(market(f"SH2-{nm}", "Jugador", f"{nm}: 2+ tiros", j["p"]["tiro_2"], None, ok))
            mk.append(market(f"FC-{nm}", "Jugador", f"{nm}: 2+ faltas cometidas", j["p"]["falta_hecha_2"], None, ok))
            mk.append(market(f"FD-{nm}", "Jugador", f"{nm}: 2+ faltas recibidas", j["p"]["falta_recibida_2"], None, ok))
            mk.append(market(f"Y-{nm}", "Jugador", f"{nm}: ve tarjeta", j["p"]["amarilla"], None, ok))
    for j in ([] if jug_espn else jug):
        mk.append(market(f"G-{j['nombre']}", "Goleador", f"{j['nombre']} marca", j["p"]["gol"], None, j["pj"] >= 4))
        mk.append(market(f"G2-{j['nombre']}", "Goleador", f"{j['nombre']} marca 2 o más", j["p"]["gol2"], None, False))

    sc = sorted(((i, j, M[i][j]) for i in range(N + 1) for j in range(N + 1)), key=lambda t: -t[2])[:5]
    return {"id": fid, "liga": it["liga"], "pais": "", "ronda": it.get("ronda", ""), "inicio": it["inicio"], "estado": it["estado"],
            "local": hn, "visitante": an, "tabla": tabla,
            "goles_esperados": {"local": round(lh, 2), "visitante": round(la, 2)},
            "modelo_1x2": [round(x, 4) for x in p_model] if p_model else None,
            "mercado_1x2": [round(x, 4) for x in mo["cons"]] if mo["cons"] else None,
            "consenso": mo["fuente"], "casas": mo["n"],
            "margen_casa": round(mo["margen"], 4) if mo["margen"] is not None else None,
            "final_1x2": [round(H, 4), round(X, 4), round(A, 4)],
            "marcadores": [[i, j, round(v, 4)] for i, j, v in sc],
            "matriz": [[round(M[i][j], 4) for j in range(6)] for i in range(6)],
            "estadisticas": stats_out, "jugadores": jug, "mercados": mk, "notas": notas, "con_cuotas": bool(mo["cons"])}

# ---------------------------------------------------------------- modo demostración (imita los formatos reales)
_h = lambda x: zlib.crc32(str(x).encode())
DEMO_T = {"CL": ["Real Madrid", "Arsenal", "Bayern München", "Inter", "Liverpool", "Paris Saint-Germain"],
          "PD": ["FC Barcelona", "Club Atlético de Madrid", "Real Betis Balompié", "Sevilla FC", "Villarreal CF", "Athletic Club"],
          "PL": ["Arsenal FC", "Manchester City FC", "Chelsea FC", "Brighton & Hove Albion FC", "Newcastle United FC", "Aston Villa FC"],
          "EL": ["Olympique Lyonnais", "Celta Vigo", "Bayer Leverkusen", "Besiktas JK", "AC Milan", "Benfica"],
          "ECL": ["Fiorentina", "Rapid Wien", "RC Lens", "Legia Warsaw", "Hearts", "KAA Gent"]}
ODDS_NAME = lambda n: n.replace(" FC", "").replace("Club Atlético de Madrid", "Atlético Madrid").replace("Real Betis Balompié", "Real Betis").replace("Bayern München", "Bayern Munich")
def demo_fd(path):
    rnd = random.Random(path)
    if path.startswith("/matches"):
        q = dict(urllib.parse.parse_qsl(path.split("?", 1)[1]))
        d0 = dt.date.fromisoformat(q["dateFrom"]) + dt.timedelta(days=1)
        out = []
        for code in ("CL", "PD", "PL"):
            for k in range(0, 6, 2):
                t = dt.datetime.combine(d0, dt.time(17 + k, 0)).astimezone(dt.timezone.utc)
                out.append({"id": _h(f'{code}{k}{d0}') % 10 ** 7, "utcDate": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "status": "TIMED", "matchday": 16,
                            "competition": {"code": code}, "homeTeam": {"id": _h(DEMO_T[code][k]) % 10 ** 6, "name": DEMO_T[code][k], "shortName": DEMO_T[code][k].replace(" FC", "")},
                            "awayTeam": {"id": _h(DEMO_T[code][k + 1]) % 10 ** 6, "name": DEMO_T[code][k + 1], "shortName": DEMO_T[code][k + 1].replace(" FC", "")},
                            "score": {"fullTime": {"home": None, "away": None}}})
        return {"matches": out}
    if path.startswith("/competitions/") and "/scorers" in path:
        return demo_scorers(path.split("/")[2])
    if path.startswith("/competitions/"):
        code = path.split("/")[2]
        def rows(kind):
            r = []
            for k, n in enumerate(DEMO_T.get(code, [])):
                s = 1.35 - k * 0.08; pj = 15 if kind == "TOTAL" else 8
                gf = {"TOTAL": 26 * s, "HOME": 8 * 1.7 * s, "AWAY": 7 * 1.3 * s}[kind]; gc = {"TOTAL": 17 / s, "HOME": 8 * 1.0 / s, "AWAY": 7 * 1.4 / s}[kind]
                r.append({"position": k + 1, "team": {"id": _h(n) % 10 ** 6, "name": n}, "playedGames": pj, "won": 9 - k, "draw": 3, "lost": k + 2,
                          "points": 30 - 3 * k, "goalsFor": int(gf), "goalsAgainst": int(gc), "form": "W,W,D,L,W" if k < 3 else "L,D,W,L,D"})
            return r
        return {"standings": [{"type": t, "table": rows(t)} for t in ("TOTAL", "HOME", "AWAY")]}
    return None
def demo_csv(div):
    code = next((k for k, v in DIV.items() if v == div), None)
    names = [n.replace(" FC", "").replace("Club Atlético de Madrid", "Ath Madrid").replace("Real Betis Balompié", "Betis") for n in DEMO_T.get(code, [])]
    if div == "SP1": names += ["Real Madrid"]
    if div == "E0": names += ["Liverpool", "Arsenal"]
    if div == "D1": names += ["Bayern Munich", "Leverkusen"]
    if div == "I1": names += ["Inter", "Milan", "Fiorentina"]
    if div == "F1": names += ["Paris SG", "Lyon", "Lens"]
    if div == "P1": names += ["Benfica"]
    if not names: return []
    rnd = random.Random(div); rows = []
    for w in range(12):
        d = dt.date.today() - dt.timedelta(days=7 * (w + 1))
        order = names[:]; rnd.shuffle(order)
        for i in range(0, len(order) - 1, 2):
            g = lambda m, sd: str(max(0, round(rnd.gauss(m, sd))))
            rows.append({"Date": d.strftime("%d/%m/%Y"), "HomeTeam": order[i], "AwayTeam": order[i + 1], "FTHG": g(1.5, 1), "FTAG": g(1.1, 1),
                         "HS": g(13, 3.5), "AS": g(10.5, 3.5), "HST": g(4.8, 1.8), "AST": g(3.9, 1.8), "HF": g(11.5, 3), "AF": g(12, 3),
                         "HC": g(5.4, 2), "AC": g(4.4, 2), "HY": g(2, 1.1), "AY": g(2.3, 1.1), "HR": "0", "AR": "0"})
    return rows

DEMO_SCORERS = {"PD": [("Robert Lewandowski", "FC Barcelona"), ("Lamine Yamal", "FC Barcelona"), ("Julián Álvarez", "Club Atlético de Madrid"), ("Isaac Romero", "Sevilla FC"), ("Ayoze Pérez", "Villarreal CF"), ("Oihan Sancet", "Athletic Club")],
                "PL": [("Erling Haaland", "Manchester City FC"), ("Bukayo Saka", "Arsenal FC"), ("Cole Palmer", "Chelsea FC"), ("Alexander Isak", "Newcastle United FC"), ("Ollie Watkins", "Aston Villa FC")]}
def demo_scorers(code):
    rnd = random.Random("sc" + code); out = []
    for name, team in DEMO_SCORERS.get(code, []):
        pj = rnd.randint(10, 15)
        out.append({"player": {"name": name, "position": "Offence"}, "team": {"id": _h(team) % 10 ** 6, "name": team}, "playedMatches": pj, "goals": rnd.randint(3, 13), "assists": rnd.randint(0, 6), "penalties": rnd.randint(0, 3)})
    return {"scorers": out}

DEMO_NAMES = ["Álvaro Ruiz", "Marco Rossi", "Lucas Silva", "Jonas Müller", "Iker Mora", "Théo Martin", "Nico Vega", "Dani Costa",
              "Sergi Roca", "Luka Novak", "Mateo Pérez", "Bruno Lima", "Ansu Gil", "Rafa Sanz", "Pedro Duro", "Hugo Berg"]
DEMO_POS = ["G", "D", "D", "D", "D", "M", "M", "M", "F", "F", "F", "D", "M", "M", "F", "F"]
def demo_espn(path):
    parts = path.strip("/").split("/")
    lg = parts[0]
    code = next((k for k, v in ESPN_LG.items() if v == lg), None)
    rnd = random.Random(path)
    if "scoreboard" in path:
        evs = []
        for k in range(0, 6, 2):
            names = DEMO_T.get(code, [])
            if not names: break
            h, a = names[k], names[k + 1]
            evs.append({"id": f"{code}{k}", "competitions": [{"competitors": [
                {"homeAway": "home", "team": {"id": str(_h(h) % 10 ** 6), "displayName": ODDS_NAME(h), "shortDisplayName": ODDS_NAME(h)}},
                {"homeAway": "away", "team": {"id": str(_h(a) % 10 ** 6), "displayName": ODDS_NAME(a), "shortDisplayName": ODDS_NAME(a)}}]}]})
        return {"events": evs}
    if "schedule" in path:
        tid = parts[2]
        return {"events": [{"id": f"{tid}-{i}", "date": f"2026-11-{10 + i:02d}T20:00Z", "league": {"slug": "esp.1"},
                            "competitions": [{"status": {"type": {"completed": True, "state": "post"}}}]} for i in range(8)]}
    if "summary" in path:
        eid = path.split("event=")[1]
        if "-" not in eid: return {"rosters": []}
        tid = eid.split("-")[0]
        roster = []
        for i in range(16):
            pos = DEMO_POS[i]; starter = i < 11
            sub_in = (not starter) and rnd.random() < 0.6
            if not starter and not sub_in: continue
            att = {"F": 1.0, "M": 0.45, "D": 0.15, "G": 0}[pos]; f = 0.9 if starter else 0.25
            po = lambda l: sum(1 for _ in range(12) if rnd.random() < l / 12)
            stats = [{"name": "totalShots", "value": po(2.6 * att * f)}, {"name": "shotsOnTarget", "value": po(1.1 * att * f)},
                     {"name": "foulsCommitted", "value": po((1.4 if pos in "DM" else 0.9 if pos == "F" else 0.05) * f)},
                     {"name": "foulsSuffered", "value": po((1.6 if pos == "F" else 1.1 if pos == "M" else 0.5) * f)},
                     {"name": "yellowCards", "value": 1 if rnd.random() < 0.12 * f else 0}, {"name": "totalGoals", "value": po(0.4 * att * f)}]
            roster.append({"starter": starter, "subbedIn": sub_in, "subbedOut": starter and rnd.random() < 0.3,
                           "athlete": {"id": f"{tid}p{i}", "displayName": DEMO_NAMES[(i + int(tid) % 7) % 16]}, "position": {"abbreviation": pos}, "stats": stats})
        return {"rosters": [{"team": {"id": tid}, "roster": roster}]}
    return None

def demo_odds(sport):
    code = next((l[0] for l in LEAGUES if l[3] == sport), None)
    if code not in DEMO_T: return []
    rnd = random.Random(sport)
    out = []
    for dd in range(0, 3):
        d0 = dt.date.today() + dt.timedelta(days=dd)
        for k in range(0, 6, 2):
            t = dt.datetime.combine(d0, dt.time(17 + k, 0)).astimezone(dt.timezone.utc)
            h, a = ODDS_NAME(DEMO_T[code][k]), ODDS_NAME(DEMO_T[code][k + 1])
            ph, pdw = 0.48 - k * 0.04, 0.26
            books = []
            for key, title, mg in (("pinnacle", "Pinnacle", 1.03), ("unibet_eu", "Unibet", 1.06), ("williamhill", "William Hill", 1.07), ("betfair_ex_eu", "Betfair", 1.02), ("marathonbet", "Marathon Bet", 1.05)):
                f = lambda q: round(1 / (q * mg) * rnd.uniform(0.96, 1.05), 2)
                mks = [{"key": "h2h", "outcomes": [{"name": h, "price": f(ph)}, {"name": a, "price": f(1 - ph - pdw)}, {"name": "Draw", "price": f(pdw)}]}]
                if CUOTAS_GOLES:
                    mks.append({"key": "totals", "outcomes": [{"name": "Over", "price": f(.54), "point": 2.5}, {"name": "Under", "price": f(.46), "point": 2.5}]})
                books.append({"key": key, "title": title, "markets": mks})
            out.append({"id": f"{sport}-{dd}{k}", "commence_time": t.strftime("%Y-%m-%dT%H:%M:%SZ"), "home_team": h, "away_team": a, "bookmakers": books})
    return out

# ---------------------------------------------------------------- diagnóstico
def diagnostico():
    filas = []
    def fila(q, code, det): filas.append((q, code, det))
    if DEMO: fila("Modo", "demo", "Sin claves en config.ini: la app usa datos inventados.")
    if FD_KEY:
        code, body, _ = _get_json("https://api.football-data.org/v4/competitions/PD", {"X-Auth-Token": FD_KEY})
        fila("football-data.org (LaLiga)", code, (body or {}).get("name") or (body or {}).get("message", ""))
    else:
        fila("football-data.org", "sin clave", "Pon clave_football_data en config.ini.")
    if ODDS_KEY:
        code, body, hdr = _get_json("https://api.the-odds-api.com/v4/sports?" + urllib.parse.urlencode({"apiKey": ODDS_KEY}), {})
        rem = {k.lower(): v for k, v in hdr.items()}.get("x-requests-remaining", "?")
        n = len([s for s in (body or []) if isinstance(s, dict) and str(s.get("key", "")).startswith("soccer")]) if isinstance(body, list) else 0
        fila("The Odds API", code, f"{n} competiciones de fútbol disponibles · créditos restantes: {rem}" if code == 200 else str(body)[:200])
    else:
        fila("The Odds API", "sin clave", "Pon clave_odds_api en config.ini.")
    esc = lambda x: str(x).replace("&", "&amp;").replace("<", "&lt;")
    h = ["<!DOCTYPE html><meta charset=utf-8><title>Diagnóstico</title><style>body{font:15px system-ui;margin:24px;max-width:900px}td,th{border:1px solid #ccc;padding:8px;text-align:left}.ok{color:#0a7a3f;font-weight:700}.ko{color:#b42318;font-weight:700}</style>",
         f"<h2>Diagnóstico</h2><p>Python {sys.version.split()[0]} · competiciones: {', '.join(LIGAS)}</p><table><tr><th>Fuente</th><th>Resultado</th><th>Detalle</th></tr>"]
    for q, code, det in filas:
        h.append(f"<tr><td>{esc(q)}</td><td class='{'ok' if code == 200 else 'ko'}'>{esc(code)}</td><td>{esc(det)}</td></tr>")
    h.append("</table><p>Si algo sale en rojo, haz una captura y mándasela a Claude.</p>")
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
                return self.send(200, {"analisis": analyze(q["id"]), "estado": STATE})
            if u.path == "/api/diagnostico":
                return self.send(200, diagnostico().encode("utf-8"), "text/html; charset=utf-8")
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
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
    url = f"http://localhost:{PORT}"
    print("=" * 62)
    print(" Picks Fútbol en marcha:", url)
    if DEMO: print(" Modo DEMOSTRACIÓN (datos inventados): pon tus claves en config.ini")
    else: print(" Partidos:", "football-data.org" if FD_KEY else "sin clave", "· Cuotas:", "The Odds API" if ODDS_KEY else "sin clave")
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
