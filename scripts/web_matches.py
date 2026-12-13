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
    req = urllib.request.Request(url, headers=UA)
    html = urllib.request.urlopen(req, timeout=30).read().decode("utf-8", "ignore")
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
        return False
    payload = {"generated_at": now.isoformat(), "timezone": "Africa/Algiers",
               "days": out_days}
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    print("web_matches_days.json:", {d: len(v) for d, v in out_days.items()})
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
    days_changed = update_days(matches)
    if previous.get("matches") == matches and not days_changed:
        # Heartbeat: refresh generated_at at least every 25 minutes so the
        # page never claims data is hours old when it was just re-checked.
        try:
            age = datetime.now(timezone.utc) - datetime.fromisoformat(previous.get("generated_at"))
        except Exception:
            age = timedelta(days=1)
        if age < timedelta(minutes=25):
            print(f"web_matches.json unchanged: {len(matches)} matches")
            return
        print(f"web_matches.json heartbeat: data unchanged, refreshing generated_at (age {age})")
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
