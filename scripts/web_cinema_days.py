#!/usr/bin/env python3
"""Split web_epg.json cinema/drama/anime/kids channels into one small file per day.

إصلاح 2026-12-22: فئتا أنمي وأطفال دخلتا البيانات (كانتا مستبعدتين رغم
وجود مصادرهما: Spacetoon/MBC 3/Majid/AMC Anime/Cartoon Network...) مع
حقل category لكل قناة، وحشو البرامج (Movie/Teleshopping/Televenta/
أخبار/عروض موسيقية) والأحداث القصيرة جداً/الطويلة جداً تُسقط، والقنوات
المكررة بجدول مطابق تُدمج في واحدة.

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
 "mbc 2","mbc 4","mbc drama","mbc bollywood","mbc action","mbc 3","on drama","cbc drama",
 "dmc drama","bein movies","osn","aflam","spacetoon","space toon","majid","rotana kids",
 "shasha","beirut","nile drama","sada el balad","kanal d","al nahar",
 "mbc masr","rotana","osn","bein movies","سينما","أفلام","افلام","مسلسل","دراما"]
ANIME = ["anime","animax","crunchyroll","spacetoon","space toon"]
KIDS = ["kids","cartoon","boomerang","nickelodeon","nick jr","nicktoons","disney",
 "junior","majid","mbc 3","rotana kids","baby tv","babyfirst","toon","cartoonito",
 "baraem","jeem","sat-7 kids","ejunior"]
SERIES = ["drama","series","alwan","mbc 4","mbc drama","on drama","cbc drama",
 "dmc drama","rotana drama","rotana khal","zee alwan","atreseries","u and drama",
 "sky drama","hbo drama","téléfilms","telefilms","مسلسل","دراما"]
MOVIE = ["movie","movies","cinema","cinéma","film","aflam","hbo","cinemax","starz",
 "showtime","paramount+","sky cinema","filmbox","movieplex","screenpix","epix",
 "mgm","tcm","turner classic","sony movie","fx movie","سينما","أفلام","افلام"]
EXCLUDE = ["hustler","playboy","xxx","erotic","brazzers","adult",
 "clip","starzplay","golf","tarab","radio","fm ","news","sport","quran","relig",
 "shopping","weather","music"]

FILLER_TITLE = re.compile(
    r"^(movie|film|series|programme|program|show|cinema|the movie|unknown( show)?|"
    r"teleshopping.*|televenta.*|tv ?shop.*|shopping.*|"
    r".*\b(news|noticias|nachrichten)\b.*|"
    r"(ctv|breaking|top|hit|best) music.*|music (show|hits|videos).*|"
    r".*\bpreview\b.*|salat al.*)$", re.I)

def clean(name):
    return re.sub(r"\s+", " ", re.sub(
        r"^(en|ar|fr|de|it|es|pt|tr|nl|pl|ro|bg|hr|sr|mk|al|gr|uk|ru)\s*:\s*",
        "", name or "", flags=re.I)).strip()

def classify(name):
    """يعيد (arabic, category) أو None. الأنمي/الأطفال قبل الاستبعاد
    حتى لا يحذف 'music' قناة أطفال، لكن Nick Music تبقى خارجاً."""
    n = clean(name).lower()
    if "music" in n or "news" in n or "jazeera" in n or "tehzeeb" in n:
        return None
    # نسخ مكررة الجدول: إزاحة ساعة/منطقة زمنية/بث بديل لا تضيف إلا تكراراً
    if re.search(r"\+1\b|\(pacific\)|west stream|\(hd feed\)", n):
        return None
    arabic = any(x in n for x in ARABIC_BRANDS)
    if any(x in n for x in ANIME):
        return arabic, "anime"
    if any(x in n for x in KIDS):
        # أطفال: العربية والكبرى العالمية فقط، لا كل نسخة دولة مكررة
        major = any(x in n for x in ("cartoon network","boomerang","nickelodeon",
                    "nick jr","nicktoons","disney channel","disney junior",
                    "disney xd","cartoonito","baby tv","spacetoon","space toon"))
        if arabic or major:
            return arabic, "kids"
        return None
    if any(x in n for x in EXCLUDE):
        return None
    series = any(x in n for x in SERIES)
    movie = any(x in n for x in MOVIE)
    if not (arabic or series or movie):
        return None
    return arabic, ("series" if series and not movie else "movie")

def programme_ok(p):
    title = (p.get("title") or "").strip()
    if not title or FILLER_TITLE.match(title):
        return False
    try:
        start = datetime.fromisoformat(p["start"])
        stop = datetime.fromisoformat(p["stop"])
    except Exception:
        return False
    dur = (stop - start).total_seconds()
    return 600 <= dur <= 8 * 3600  # لا حشو دقائق ولا ماراثونات

def main(src, outdir):
    d = json.load(open(src, encoding="utf-8"))
    os.makedirs(outdir, exist_ok=True)
    days = {}  # date -> {sbx_id: channel dict}
    for ch in d.get("channels", []):
        cls = classify(ch.get("name"))
        if cls is None:
            continue
        arabic, category = cls
        for p in ch.get("programmes", []):
            if not programme_ok(p):
                continue
            start = datetime.fromisoformat(p["start"])
            day = start.astimezone(ALG).date()
            bucket = days.setdefault(day.isoformat(), {})
            entry = bucket.setdefault(ch.get("sbx_id") or clean(ch["name"]), {
                "sbx_id": ch.get("sbx_id", ""), "name": clean(ch["name"]),
                "arabic": arabic, "category": category, "programmes": []})
            if p not in entry["programmes"]:
                entry["programmes"].append(p)
    index_days = []
    for date in sorted(days):
        # قنوات مكررة الاسم بجدول مطابق تماماً: واحدة تكفي
        seen_sig = {}
        chans = []
        for c in sorted(days[date].values(), key=lambda c: c["name"].lower()):
            c["programmes"].sort(key=lambda p: p["start"])
            # جدول مطابق تماماً ولو اختلف الاسم = دليل نائب مكرر (Al Shasha ×6)
            sig = tuple((p["start"], p["stop"], p["title"]) for p in c["programmes"])
            if len(sig) < 5:
                sig = (c["name"].lower(), sig)
            if sig in seen_sig:
                continue
            seen_sig[sig] = c
            chans.append(c)
        fname = f"cinema-{date}.json"
        payload = {"date": date, "timezone": "Africa/Algiers",
                   "source_generated_at": d.get("generated_at"),
                   "channels": chans}
        with open(os.path.join(outdir, fname), "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        allp = [p for c in chans for p in c["programmes"]]
        cats = {}
        for c in chans:
            cats[c["category"]] = cats.get(c["category"], 0) + 1
        index_days.append({
            "date": date, "file": fname, "channels": len(chans),
            "first_start": min(p["start"] for p in allp),
            "last_stop": max(p["stop"] for p in allp),
            "arabic_channels": sum(1 for c in chans if c["arabic"]),
            "categories": cats,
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
