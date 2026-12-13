#!/usr/bin/env python3
"""Today's matches -> docs/web/web_matches.json (sbx_ channel ids).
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
    if previous.get("matches") == matches:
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
