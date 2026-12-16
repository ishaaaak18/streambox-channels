#!/usr/bin/env python3
"""Today's matches -> docs/web/web_matches.json (sbx_ channel ids).
Also accumulates docs/web/web_matches_days.json (yesterday/today/tomorrow,
Algiers calendar) from every pulse: the source only lists its current day
and drops finished matches, so yesterday survives only by accumulation and
tomorrow appears as soon as the source announces it.
Kooora primary (Arabic names + broadcasters), Goal.com for English names.
Matches with zero broadcasters are hidden.
"""
import json, os, re, unicodedata, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "docs/web")
os.makedirs(OUT, exist_ok=True)
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"}

def sbx_id(name):
    n = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode()
    n = re.sub(r"[^a-zA-Z0-9]+", "_", n).strip("_").lower()
    n = re.sub(r"_(hd|sd|fhd|uhd|4k|english|french|arabic|digital|mono|ar|fr|en|mena)$", "", n)
    return "sbx_" + (n or "unknown")

def fetch_next_data(url):
    last = None
    for _ in range(2):
        try:
            req = urllib.request.Request(url, headers=UA)
            html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
            break
        except Exception as e:
            last = e
    else:
        raise last
    m = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    return json.loads(m.group(1)) if m else {}

def walk_matches(obj, found):
    if isinstance(obj, dict):
        if "tvChannels" in obj and "teamA" in obj:
            found.append(obj)
        for v in obj.values():
            walk_matches(v, found)
    elif isinstance(obj, list):
        for v in obj:
            walk_matches(v, found)

def team(t):
    t = t or {}
    img = (t.get("image") or {}).get("url") or ""
    return {"name": t.get("name") or "", "logo": img}

ALGIERS = timezone(timedelta(hours=1))

def algiers_date(iso):
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(ALGIERS).date().isoformat()
    except Exception:
        return None

def update_days(matches):
    """Merge this pulse into web_matches_days.json; return True if changed."""
    path = os.path.join(OUT, "web_matches_days.json")
    try:
        with open(path, encoding="utf-8") as f:
            days = (json.load(f) or {}).get("days") or {}
    except Exception:
        days = {}
    today = datetime.now(ALGIERS).date()
    keep = {(today + timedelta(days=d)).isoformat() for d in (-1, 0, 1)}
    merged = {}
    for date, lst in days.items():
        if date in keep and isinstance(lst, list):
            merged[date] = {m.get("id"): m for m in lst if isinstance(m, dict) and m.get("id")}
    for m in matches:
        date = algiers_date(m.get("kickoff_utc") or "")
        if date in keep:
            merged.setdefault(date, {})[m["id"]] = m
    now = datetime.now(timezone.utc)
    out_days = {}
    for date in sorted(keep):
        lst = sorted(merged.get(date, {}).values(), key=lambda x: x.get("kickoff_utc") or "")
        for m in lst:
            # A match the source dropped hours after kickoff is finished,
            # whatever its last-seen status said.
            try:
                kickoff = datetime.fromisoformat((m.get("kickoff_utc") or "").replace("Z", "+00:00"))
            except Exception:
                continue
            if m.get("status") in ("LIVE", "FIXTURE") and now - kickoff > timedelta(hours=3):
                m["status"] = "FINISHED"
                m["minute"] = None
        out_days[date] = lst
    if out_days == {d: days.get(d, []) for d in sorted(keep)} and os.path.exists(path):
        # Content unchanged, but this pulse just re-checked it: refresh
        # generated_at every pulse so the homepage never claims the data
        # is hours old (2026-12-16: label said 9h while pulse was live).
        payload = {"generated_at": now.isoformat(), "timezone": "Africa/Algiers",
                   "days": out_days}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        return False, out_days
    payload = {"generated_at": now.isoformat(), "timezone": "Africa/Algiers",
               "days": out_days}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    print("web_matches_days.json:", {d: len(v) for d, v in out_days.items()})
    return True, out_days


# ---------- match details: goals, events, stats, lineups (big matches) ----------
# Kooora detail page carries everything in Arabic; Goal is the fallback.
# Finished details are cached forever (they never change); live ones are
# refreshed every pulse. Any failure keeps the previous entry and never
# breaks the pulse. Output: docs/web/web_match_details.json keyed by id.
PRIORITY = [
    ("دوري أبطال أوروبا", 100), ("الدوري الإنجليزي الممتاز", 95),
    ("الدوري الإسباني", 90), ("الدوري الإيطالي", 86),
    ("الدوري الألماني", 84), ("الدوري الفرنسي", 82),
    ("دوري روشن", 80), ("كأس الكونفيدرالية", 78), ("دوري أبطال إفريقيا", 78),
    ("الرابطة الجزائرية", 76), ("الدوري المغربي الممتاز", 72),
    ("الدوري الهولندي", 68), ("الدوري البرتغالي الممتاز", 66),
    ("الدوري التركي الممتاز", 62), ("دوري أدنوك", 60), ("الدوري الأمريكي", 50),
]
ALGERIAN = ["بلوزداد", "مولودية", "اتحاد العاصمة", "شبيبة القبائل",
            "وفاق سطيف", "شباب قسنطينة"]
BIG_WEIGHT = 60
MAX_DETAIL_FETCHES = 48

def match_weight(m):
    c = m.get("competition") or ""
    w = 10
    for name, v in PRIORITY:
        if c == name or c.startswith(name + " "):
            w = v
            break
    if re.search(r"درجة (الأولى|الثانية|الثالثة|الرابعة)", c):
        w = min(w, 30)
    home = (m.get("home") or {}).get("name") or ""
    away = (m.get("away") or {}).get("name") or ""
    if any(t in home or t in away for t in ALGERIAN):
        w += 25
    return w

def _person(p):
    return (p or {}).get("name") or ""

def _event(e):
    period = e.get("period") or {}
    out = {"type": e.get("type") or "", "side": e.get("side") or "",
           "minute": period.get("minute"), "extra": period.get("extra") or 0}
    if e.get("scorer"):
        out["player"] = _person(e["scorer"])
        if e.get("assist"):
            out["assist"] = _person(e["assist"])
        sc = e.get("score") or {}
        if sc.get("teamA") is not None:
            out["score"] = {"home": sc.get("teamA"), "away": sc.get("teamB")}
    elif e.get("player"):
        out["player"] = _person(e["player"])
    if e.get("in") or e.get("out"):
        out["player_in"] = _person(e.get("in"))
        out["player_out"] = _person(e.get("out"))
    return out

def _lineup_side(t):
    t = t or {}
    def player(p, with_pos):
        d = {"name": _person(p.get("person")), "number": p.get("shirtNumber")}
        if with_pos:
            d["position"] = p.get("position") or ""
            if p.get("isCaptain"):
                d["captain"] = True
        return d
    return {
        "formation": t.get("formation") or "",
        "manager": _person(t.get("manager")),
        "starting": [player(p, True) for p in t.get("lineup") or []],
        "substitutes": [player(p, False) for p in t.get("substitutes") or []],
        "injuries": [_person(p.get("person")) for p in t.get("injuries") or []],
        "suspensions": [_person(p.get("person")) for p in t.get("suspensions") or []],
    }

def parse_detail(mm, source):
    """Normalise a Kooora/Goal match object into the published detail."""
    # Events: keyEvents (goals/cards) + lineup player events (substitutions
    # and any card the key list missed), deduplicated.
    raw, seen = [], set()
    def add(e):
        if not isinstance(e, dict) or not e.get("type"):
            return
        who = (_person(e.get("scorer")) or _person(e.get("player"))
               or _person(e.get("in")) + ">" + _person(e.get("out")))
        key = (e.get("type"), (e.get("period") or {}).get("minute"), who)
        if key not in seen:
            seen.add(key)
            raw.append(e)
    for e in mm.get("keyEvents") or []:
        add(e)
    lineups = mm.get("lineups") or {}
    for side in ("teamA", "teamB"):
        t = lineups.get(side) or {}
        for p in (t.get("lineup") or []) + (t.get("substitutes") or []):
            for e in p.get("events") or []:
                add(e)
    events = [_event(e) for e in raw]
    events.sort(key=lambda e: ((e["minute"] or 0), e["extra"]))
    stats = {}
    for group, rows in (mm.get("stats") or {}).items():
        clean = [{"type": r.get("type"), "home": r.get("teamA"), "away": r.get("teamB")}
                 for r in rows or [] if isinstance(r, dict) and r.get("type")]
        if clean:
            stats[group] = clean
    # Commentary highlights only: VAR checks and period milestones.
    # The full minute-by-minute text is the source's editorial copy.
    highlights = []
    for c in mm.get("commentary") or []:
        text = (c.get("text") or "").strip()
        if not text:
            continue
        if ("VAR" in text or "الڤار" in text or "الفار" in text
                or "بداية الشوط" in text or "نهاية الشوط" in text
                or "صفارة بداية" in text or "نهاية المباراة" in text):
            period = c.get("period") or {}
            highlights.append({"minute": period.get("minute"),
                               "extra": period.get("extra") or 0, "text": text})
    highlights.sort(key=lambda h: ((h["minute"] or 0), h["extra"]))
    def score_pair(d):
        d = d or {}
        return {"home": d.get("teamA"), "away": d.get("teamB")} \
            if d.get("teamA") is not None else None
    form = {}
    for key, side in (("totalTeamA", "home"), ("totalTeamB", "away")):
        f = (mm.get("form") or {}).get(key) or {}
        if f:
            st = f.get("stats") or {}
            form[side] = {"wdl": [x.get("wdl") for x in f.get("matches") or []],
                          "scored": st.get("goalsScored"),
                          "conceded": st.get("goalsConceded")}
    status = mm.get("status") or ""
    period = mm.get("period") or {}
    return {
        "source": source,
        "status": status,
        "final": status in ("RESULT", "FINISHED"),
        "score": score_pair(mm.get("score")),
        "half_time": score_pair(mm.get("halfTime")),
        "full_time": score_pair(mm.get("fullTime")),
        "agg": score_pair(mm.get("agg")),
        "penalty": score_pair(mm.get("penalty")),
        "minute": period.get("minute"),
        "venue": (mm.get("venue") or {}).get("name") or "",
        "round": (mm.get("gameset") or {}).get("name") or "",
        "events": events,
        "stats": stats,
        "highlights": highlights,
        "lineups": {"confirmed": bool(lineups.get("confirmed")),
                    "home": _lineup_side(lineups.get("teamA")),
                    "away": _lineup_side(lineups.get("teamB"))}
                   if lineups else None,
        "form": form or None,
    }

def find_match_obj(obj):
    """First dict that looks like a match detail (has keyEvents list)."""
    if isinstance(obj, dict):
        if isinstance(obj.get("keyEvents"), list) and "teamA" in obj:
            return obj
        for v in obj.values():
            hit = find_match_obj(v)
            if hit:
                return hit
    elif isinstance(obj, list):
        for v in obj:
            hit = find_match_obj(v)
            if hit:
                return hit
    return None

def fetch_detail(m):
    slug = urllib.parse.quote((m["home"]["name"]) + "-v-" + (m["away"]["name"]))
    url = ("https://www.kooora.com/" + urllib.parse.quote("كرة-القدم/مباراة")
           + f"/{slug}/{m['id']}")
    mm = find_match_obj(fetch_next_data(url))
    if mm and (mm.get("keyEvents") or mm.get("stats")):
        return parse_detail(mm, "kooora")
    # Goal fallback (English names, same match id)
    en = ((m.get("home_en") or m["home"]["name"]) + "-vs-"
          + (m.get("away_en") or m["away"]["name"])).lower()
    en = re.sub(r"[^a-z0-9]+", "-", en).strip("-")
    mm = find_match_obj(fetch_next_data(f"https://www.goal.com/en/match/{en}/{m['id']}"))
    if mm:
        return parse_detail(mm, "goal")
    raise ValueError("no detail object from either source")

def update_details(out_days):
    """Fetch/cache details for big live/finished matches in the day window.

    Returns (changed, patched_days): patched_days is True when a final
    detail repaired a score/status in out_days (caller rewrites the file).
    """
    from concurrent.futures import ThreadPoolExecutor
    path = os.path.join(OUT, "web_match_details.json")
    try:
        with open(path, encoding="utf-8") as f:
            cached = (json.load(f) or {}).get("details") or {}
    except Exception:
        cached = {}
    window = {}
    for lst in out_days.values():
        for m in lst:
            window[m["id"]] = m
    # Keep only the current window; finished entries inside it are final.
    details = {mid: d for mid, d in cached.items() if mid in window}
    todo = []
    for mid, m in window.items():
        if m.get("status") not in ("LIVE", "FINISHED", "RESULT"):
            continue
        if match_weight(m) < BIG_WEIGHT:
            continue
        old = details.get(mid)
        if old and old.get("final"):
            continue
        todo.append(m)
    todo.sort(key=lambda m: (m.get("status") != "LIVE", -match_weight(m),
                             m.get("kickoff_utc") or ""))
    todo = todo[:MAX_DETAIL_FETCHES]
    fetched = {}
    if todo:
        def one(m):
            try:
                return m["id"], fetch_detail(m)
            except Exception as e:
                print(f"detail {m['id']} failed, keeping previous: {e}")
                return m["id"], None
        with ThreadPoolExecutor(max_workers=6) as pool:
            for mid, d in pool.map(one, todo):
                if d:
                    d["fetched_at"] = datetime.now(timezone.utc).isoformat()
                    fetched[mid] = d
    details.update(fetched)
    # A final detail also repairs the day entry (score the source dropped
    # before accumulation captured it).
    patched = False
    for mid, d in details.items():
        m = window.get(mid)
        if not m or not d.get("final") or not d.get("score"):
            continue
        if m.get("score") != d["score"] or m.get("status") != "FINISHED":
            m["score"] = d["score"]
            m["status"] = "FINISHED"
            m["minute"] = None
            patched = True
    changed = details != cached
    if not changed and os.path.exists(path):
        # Fresh generated_at every pulse (see update_days).
        payload = {"generated_at": datetime.now(timezone.utc).isoformat(),
                   "total": len(details), "details": details}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
    if changed:
        payload = {"generated_at": datetime.now(timezone.utc).isoformat(),
                   "total": len(details), "details": details}
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        finals = sum(1 for d in details.values() if d.get("final"))
        print(f"web_match_details.json: {len(details)} details "
              f"({finals} final cached, {len(fetched)} fetched this pulse)")
    return changed, patched


# ---------- league standings (big competitions) ----------
# A Kooora match page also carries its competition table. Extract it
# defensively (key aliases, longest plausible table) and publish
# docs/web/web_standings.json keyed by competition name. Facts only:
# position/played/won/drawn/lost/goals/points/form. Refresh at most
# every 30 minutes per competition; any failure keeps the previous table.
def _num(v):
    try:
        f = float(v)
        return int(f) if f == int(f) else f
    except Exception:
        return None

def _first(d, keys):
    for k in keys:
        if isinstance(d, dict) and d.get(k) is not None:
            return d.get(k)
    return None

def _standing_row(r):
    if not isinstance(r, dict):
        return None
    team = _first(r, ("team", "club", "participant", "side"))
    if isinstance(team, dict):
        name = team.get("name") or ""
        logo = ((team.get("image") or {}).get("url")
                or (team.get("logo") or {}).get("url") or team.get("logo") or "")
        if not isinstance(logo, str):
            logo = ""
    else:
        name = team or r.get("name") or r.get("teamName") or ""
        logo = r.get("logo") or ""
        if isinstance(logo, dict):
            logo = logo.get("url") or ""
    points = _num(_first(r, ("points", "pts", "totalPoints", "point")))
    played = _num(_first(r, ("played", "matchesPlayed", "gamesPlayed",
                             "appearances", "playedMatches", "matches")))
    if not name or points is None or played is None:
        return None
    form = []
    for x in _first(r, ("form", "recentForm", "lastMatches", "results")) or []:
        w = x.get("wdl") or x.get("result") if isinstance(x, dict) else x
        if isinstance(w, str) and w:
            form.append(w.upper()[:1] if len(w) == 1 else w.upper())
    gf = _num(_first(r, ("goalsFor", "gf", "scored", "goalsScored", "for")))
    ga = _num(_first(r, ("goalsAgainst", "ga", "conceded", "goalsConceded", "against")))
    gd = _num(_first(r, ("goalDifference", "gd", "diff", "difference")))
    if gd is None and gf is not None and ga is not None:
        gd = gf - ga
    return {
        "position": _num(_first(r, ("position", "rank", "place", "pos"))),
        "team": name, "logo": logo, "played": played,
        "won": _num(_first(r, ("won", "wins", "win"))),
        "drawn": _num(_first(r, ("drawn", "draws", "draw", "tied"))),
        "lost": _num(_first(r, ("lost", "losses", "lose", "defeats"))),
        "goals_for": gf, "goals_against": ga, "goal_diff": gd,
        "points": points, "form": form[-5:],
    }

def find_standings(obj):
    """Longest list in the payload that parses as a league table."""
    best = []
    def walk(o):
        nonlocal best
        if isinstance(o, list):
            if len(o) >= 4 and all(isinstance(x, dict) for x in o):
                rows = [_standing_row(x) for x in o]
                good = [r for r in rows if r]
                if len(good) >= 4 and len(good) >= 0.8 * len(o) \
                        and len(good) > len(best):
                    # A table has distinct teams and mostly distinct positions.
                    if len({r["team"] for r in good}) == len(good):
                        best = good
            for v in o:
                walk(v)
        elif isinstance(o, dict):
            for v in o.values():
                walk(v)
    walk(obj)
    for i, r in enumerate(best):
        if r["position"] is None:
            r["position"] = i + 1
    best.sort(key=lambda r: (r["position"] or 999, -(r["points"] or 0)))
    return best

def fetch_standings(m):
    slug = urllib.parse.quote((m["home"]["name"]) + "-v-" + (m["away"]["name"]))
    url = ("https://www.kooora.com/" + urllib.parse.quote("كرة-القدم/مباراة")
           + f"/{slug}/{m['id']}")
    return find_standings(fetch_next_data(url))

def update_standings(out_days):
    """Refresh big-competition tables at most every 30 minutes."""
    from concurrent.futures import ThreadPoolExecutor
    path = os.path.join(OUT, "web_standings.json")
    try:
        with open(path, encoding="utf-8") as f:
            leagues = (json.load(f) or {}).get("leagues") or {}
    except Exception:
        leagues = {}
    # One representative live/finished match per big competition.
    reps = {}
    for lst in out_days.values():
        for m in lst:
            comp = m.get("competition") or ""
            if not comp or match_weight(m) < BIG_WEIGHT:
                continue
            if m.get("status") not in ("LIVE", "FINISHED", "RESULT"):
                continue
            if comp not in reps or (m.get("kickoff_utc") or "") > (reps[comp].get("kickoff_utc") or ""):
                reps[comp] = m
    now = datetime.now(timezone.utc)
    todo = []
    for comp, m in reps.items():
        updated = (leagues.get(comp) or {}).get("updated_at")
        try:
            age = now - datetime.fromisoformat(updated)
        except Exception:
            age = timedelta(days=1)
        if age >= timedelta(minutes=30):
            todo.append((comp, m))
    fetched = {}
    if todo:
        def one(cm):
            comp, m = cm
            try:
                rows = fetch_standings(m)
                return comp, rows if len(rows) >= 4 else None
            except Exception as e:
                print(f"standings {comp} failed, keeping previous: {e}")
                return comp, None
        with ThreadPoolExecutor(max_workers=6) as pool:
            for comp, rows in pool.map(one, todo):
                if rows:
                    fetched[comp] = {
                        "competition": comp,
                        "logo": reps[comp].get("competition_logo") or "",
                        "updated_at": now.isoformat(),
                        "rows": rows,
                    }
    if not fetched:
        if leagues and os.path.exists(path):
            # Fresh generated_at every pulse (see update_days).
            payload = {"generated_at": now.isoformat(), "total": len(leagues),
                       "leagues": leagues}
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
        return False
    leagues.update(fetched)
    payload = {"generated_at": now.isoformat(), "total": len(leagues),
               "leagues": leagues}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    print(f"web_standings.json: {len(leagues)} leagues "
          f"({len(fetched)} refreshed this pulse: {', '.join(sorted(fetched))})")
    return True

def main():
    kooora_url = "https://www.kooora.com/" + urllib.parse.quote("كرة-القدم/مباريات-اليوم")
    found = []
    walk_matches(fetch_next_data(kooora_url), found)
    goal = {}
    try:
        gfound = []
        walk_matches(fetch_next_data("https://www.goal.com/en/live-scores"), gfound)
        for m in gfound:
            goal[str(m.get("id"))] = m
    except Exception as e:
        print(f"Goal enrichment skipped: {e}")
    matches, seen = [], set()
    for m in found:
        mid = str(m.get("id") or "")
        if not mid or mid in seen:
            continue
        seen.add(mid)
        channels = []
        for c in m.get("tvChannels") or []:
            name = re.sub(r"\s+MENA\s*$", "", (c.get("name") or "").strip(), flags=re.I)
            if name:
                channels.append({"name": name, "sbx_id": sbx_id(name),
                                 "logo": (c.get("logo") or {}).get("url") or ""})
        if not channels:
            continue
        g = goal.get(mid, {})
        comp = m.get("competition") or {}
        score = m.get("score") or {}
        period = m.get("period") or {}
        matches.append({
            "id": mid,
            "home": team(m.get("teamA")), "away": team(m.get("teamB")),
            "home_en": (g.get("teamA") or {}).get("name") or "",
            "away_en": (g.get("teamB") or {}).get("name") or "",
            "competition": comp.get("name") or "",
            "competition_logo": f"https://cdn.sportfeeds.io/sdl/images/competition/badge/large/{comp.get('id')}.png" if comp.get("id") else "",
            "kickoff_utc": m.get("startDate") or "",
            "status": m.get("status") or "",
            "minute": period.get("minute"),
            "score": {"home": score.get("teamA"), "away": score.get("teamB")},
            "broadcasters": channels,
        })
    matches.sort(key=lambda x: x["kickoff_utc"])
    if not matches:
        raise SystemExit("web_matches: no matches with broadcasters; keeping previous file")
    out_path = os.path.join(OUT, "web_matches.json")
    try:
        with open(out_path, encoding="utf-8") as f:
            previous = json.load(f)
    except Exception:
        previous = {}
    days_changed, out_days = update_days(matches)
    try:
        details_changed, patched = update_details(out_days)
    except Exception as e:
        print(f"match details skipped this pulse: {e}")
        details_changed, patched = False, False
    try:
        standings_changed = update_standings(out_days)
    except Exception as e:
        print(f"standings skipped this pulse: {e}")
        standings_changed = False
    if patched:
        # Final details repaired scores in the day window; rewrite it.
        payload_days = {"generated_at": datetime.now(timezone.utc).isoformat(),
                        "timezone": "Africa/Algiers", "days": out_days}
        with open(os.path.join(OUT, "web_matches_days.json"), "w", encoding="utf-8") as f:
            json.dump(payload_days, f, ensure_ascii=False)
        days_changed = True
    if previous.get("matches") == matches and not days_changed and not details_changed and not standings_changed:
        # Heartbeat: refresh generated_at every pulse (30s) so the page
        # never claims data is old when it was just re-checked. The pulse
        # script does not commit timestamp-only diffs to git.
        print(f"web_matches.json heartbeat: {len(matches)} matches unchanged, refreshing generated_at")
    payload = {"generated_at": datetime.now(timezone.utc).isoformat(),
               "total": len(matches), "matches": matches}
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    print(f"web_matches.json: {len(matches)} matches with broadcasters")
    if matches:
        m = matches[0]
        print("sample:", m["home"]["name"], "vs", m["away"]["name"], "|", m["home_en"], "vs", m["away_en"],
              "|", m["competition"], "|", m["kickoff_utc"], m["status"],
              "|", [c["sbx_id"] for c in m["broadcasters"][:3]])

if __name__ == "__main__":
    main()
