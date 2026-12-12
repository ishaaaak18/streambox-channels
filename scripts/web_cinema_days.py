#!/usr/bin/env python3
"""Split web_epg.json cinema/drama channels into one small file per day.

Goal: a full week on the website. Reality today (measured 2026-12-12):
original epgshare01 sources cover ~2-3.6 days, the aggregator prunes to
+4 days, and web_epg.json truncates to ~1.5-2.3 days. This script therefore
publishes exactly the days that exist -- no promised week -- and will emit
more day files automatically once the upstream windows widen.

Usage (in streambox-channels repo, after web_epg.json is generated):
    python3 scripts/web_cinema_days.py docs/web/web_epg.json docs/web/cinema
Writes: <out>/index.json and <out>/cinema-YYYY-MM-DD.json per available day
(Africa/Algiers dates). The cinema page fetches index.json, then only the
selected day's file.
"""
import json, os, re, sys
from datetime import datetime, timezone, timedelta

ALG = timezone(timedelta(hours=1))  # Africa/Algiers, no DST
GOAL_DAYS = 7

ARABIC_BRANDS = ["rotana cinema","rotana aflam","rotana drama","rotana comedy",
 "rotana classic","rotana khal","art aflam","art cinema","zee aflam","zee alwan",
 "mbc 2","mbc 4","mbc drama","mbc bollywood","mbc action","on drama","cbc drama",
 "dmc drama","bein movies","osn","aflam","سينما","أفلام","افلام","مسلسل","دراما"]
SERIES = ["drama","series","alwan","mbc 4","mbc drama","on drama","cbc drama",
 "dmc drama","rotana drama","rotana khal","zee alwan","atreseries","u and drama",
 "sky drama","hbo drama","téléfilms","telefilms","مسلسل","دراما"]
MOVIE = ["movie","movies","cinema","cinéma","film","aflam","hbo","cinemax","starz",
 "showtime","paramount+","sky cinema","filmbox","movieplex","screenpix","epix",
 "mgm","tcm","turner classic","sony movie","fx movie","سينما","أفلام","افلام"]
EXCLUDE = ["hustler","playboy","xxx","erotic","brazzers","adult","kids","music",
 "clip","starzplay","golf","tarab","radio","fm ","news","sport","quran","relig",
 "shopping","weather"]

def clean(name):
    return re.sub(r"\s+", " ", re.sub(
        r"^(en|ar|fr|de|it|es|pt|tr|nl|pl|ro|bg|hr|sr|mk|al|gr|uk|ru)\s*:\s*",
        "", name or "", flags=re.I)).strip()

def classify(name):
    n = clean(name).lower()
    if any(x in n for x in EXCLUDE):
        return None
    arabic = any(x in n for x in ARABIC_BRANDS)
    series = any(x in n for x in SERIES)
    movie = any(x in n for x in MOVIE)
    if not (arabic or series or movie):
        return None
    return arabic

def main(src, outdir):
    d = json.load(open(src, encoding="utf-8"))
    os.makedirs(outdir, exist_ok=True)
    days = {}  # date -> {sbx_id: channel dict}
    for ch in d.get("channels", []):
        arabic = classify(ch.get("name"))
        if arabic is None:
            continue
        for p in ch.get("programmes", []):
            start = datetime.fromisoformat(p["start"])
            stop = datetime.fromisoformat(p["stop"])
            # a programme belongs to the Algiers day it starts on
            day = start.astimezone(ALG).date()
            last = day
            while day <= last:
                bucket = days.setdefault(day.isoformat(), {})
                entry = bucket.setdefault(ch.get("sbx_id") or clean(ch["name"]), {
                    "sbx_id": ch.get("sbx_id", ""), "name": clean(ch["name"]),
                    "arabic": arabic, "programmes": []})
                if p not in entry["programmes"]:
                    entry["programmes"].append(p)
                day += timedelta(days=1)
    index_days = []
    for date in sorted(days):
        chans = sorted(days[date].values(), key=lambda c: c["name"].lower())
        for c in chans:
            c["programmes"].sort(key=lambda p: p["start"])
        fname = f"cinema-{date}.json"
        payload = {"date": date, "timezone": "Africa/Algiers",
                   "source_generated_at": d.get("generated_at"),
                   "channels": chans}
        with open(os.path.join(outdir, fname), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        allp = [p for c in chans for p in c["programmes"]]
        index_days.append({
            "date": date, "file": fname, "channels": len(chans),
            "first_start": min(p["start"] for p in allp),
            "last_stop": max(p["stop"] for p in allp),
            "arabic_channels": sum(1 for c in chans if c["arabic"]),
            "programmes": sum(len(c["programmes"]) for c in chans)})
    keep = {d["file"] for d in index_days}
    for old in os.listdir(outdir):  # drop stale day files from earlier runs
        if old.startswith("cinema-") and old.endswith(".json") and old not in keep:
            os.remove(os.path.join(outdir, old))
    index = {"generated_at": datetime.now(timezone.utc).isoformat(),
             "source_generated_at": d.get("generated_at"),
             "timezone": "Africa/Algiers", "goal_days": GOAL_DAYS,
             "available_days": len(index_days), "days": index_days}
    with open(os.path.join(outdir, "index.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    print(json.dumps(index, ensure_ascii=False, indent=1))

if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "docs/web/web_epg.json",
         sys.argv[2] if len(sys.argv) > 2 else "docs/web/cinema")
