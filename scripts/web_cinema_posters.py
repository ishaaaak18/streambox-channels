#!/usr/bin/env python3
"""يبني posters.json لصفحة السينما: مطابقة عناوين الدليل مع TMDB.

يعمل في مستودع القنوات بعد توليد ملفات أيام السينما، بمفتاح TMDB_API_KEY
من البيئة فقط (سرّ GitHub)؛ الموقع يقرأ posters.json ولا يرى المفتاح أبداً.
لكل عنوان: ملصق، سنة، تقييم، مدة، نوع، قصة (عربية إن توفرت)، طاقم.
يُبقي النتائج السابقة مخزّنة فلا يعيد بحث عنوان معروف.
الاستعمال: TMDB_API_KEY=... python3 web_cinema_posters.py [مجلد cinema]
"""
import concurrent.futures, datetime, json, os, pathlib, re, sys, unicodedata
import urllib.parse, urllib.request

GENERIC = {"movie", "film", "series", "programme", "program", "show", "cinema", "the movie"}


def norm_title(t):
    t = unicodedata.normalize("NFKD", str(t or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = re.sub(r"\bS\d{1,2}E\d{1,3}\b", " ", t, flags=re.I)
    t = re.sub(r"\(\d{4}\)|\[\d{4}\]", " ", t)
    t = re.sub(r"[^a-z0-9\u0600-\u06FF]+", " ", t)
    return " ".join(t.split())


def clean_query(t):
    t = re.sub(r"\bS\d{1,2}E\d{1,3}\b.*$", "", str(t or ""), flags=re.I)
    t = re.sub(r"\(\d{4}\)|\[.*?\]", "", t)
    return " ".join(t.split()).strip(" -–—:")


class TMDB:
    def __init__(self, key):
        self.key = key

    def get(self, path, **params):
        params["api_key"] = self.key
        url = "https://api.themoviedb.org/3/" + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers={"User-Agent": "StreamBoxWeb/1.0"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def search(self, title):
        arabic = bool(re.search(r"[\u0600-\u06FF]", title))
        lang = "ar" if arabic else "en-US"
        best = None
        for kind in ("movie", "tv"):
            try:
                data = self.get(f"search/{kind}", query=title, language=lang,
                                include_adult="false")
            except Exception:
                continue
            for r in data.get("results", [])[:5]:
                if not r.get("poster_path"):
                    continue
                name = r.get("title") or r.get("name") or ""
                exact = norm_title(name) == norm_title(title) or \
                    norm_title(r.get("original_title") or r.get("original_name")) == norm_title(title)
                score = (exact, r.get("popularity") or 0)
                if best is None or score > best[0]:
                    best = (score, kind, r)
            if best and best[0][0]:
                break
        return best

    def detail(self, kind, tmdb_id):
        ar = self.get(f"{kind}/{tmdb_id}", language="ar",
                      append_to_response="credits,videos")
        overview = ar.get("overview") or ""
        if not overview:
            en = self.get(f"{kind}/{tmdb_id}", language="en-US")
            overview = en.get("overview") or ""
            ar.setdefault("genres", en.get("genres"))
        videos = (ar.get("videos") or {}).get("results") or []
        if not videos:
            try:
                en = self.get(f"{kind}/{tmdb_id}", language="en-US",
                              append_to_response="videos")
                videos = (en.get("videos") or {}).get("results") or []
            except Exception:
                videos = []
        trailer = ""
        cands = [v for v in videos if v.get("site") == "YouTube" and v.get("key")
                 and v.get("type") in ("Trailer", "Teaser")]
        cands.sort(key=lambda v: (v.get("type") == "Trailer", bool(v.get("official"))),
                   reverse=True)
        if cands:
            trailer = cands[0]["key"]
        credits = ar.get("credits") or {}
        cast = [c["name"] for c in (credits.get("cast") or [])[:5] if c.get("name")]
        director = next((c["name"] for c in (credits.get("crew") or [])
                         if c.get("job") == "Director"), "")
        date = ar.get("release_date") or ar.get("first_air_date") or ""
        runtime = ar.get("runtime") or ((ar.get("episode_run_time") or [None])[0])
        return {
            "poster": "https://image.tmdb.org/t/p/w500" + ar["poster_path"]
                      if ar.get("poster_path") else "",
            "tmdb_id": tmdb_id, "type": kind,
            "title": ar.get("title") or ar.get("name") or "",
            "year": date[:4], "rating": round(ar.get("vote_average") or 0, 1),
            "runtime": runtime,
            "genres": [g["name"] for g in (ar.get("genres") or [])][:3],
            "overview": overview, "cast": cast, "director": director,
            "trailer": trailer,
        }


def main():
    base = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else \
        pathlib.Path(__file__).resolve().parent.parent / "data"
    out_path = base / "posters.json"
    titles = {}
    for f in sorted(base.glob("cinema-*.json")):
        d = json.loads(f.read_text(encoding="utf-8"))
        for c in d.get("channels", []):
            for p in c.get("programmes", []):
                q = clean_query(p.get("title"))
                if q and q.lower() not in GENERIC and len(q) >= 3:
                    titles.setdefault(norm_title(q), q)
    posters = {}
    if out_path.exists():
        posters = json.loads(out_path.read_text(encoding="utf-8")).get("posters", {})
    key = os.environ.get("TMDB_API_KEY", "").strip()
    todo = {k: v for k, v in titles.items() if k not in posters}
    if not key:
        print(f"TMDB_API_KEY غير مضبوط: {len(todo)} عنواناً بانتظار المطابقة، "
              f"و{len(posters)} مخزّناً. لم يُكتب شيء جديد.")
        return
    tmdb = TMDB(key)

    def work(item):
        k, q = item
        try:
            found = tmdb.search(q)
            if not found:
                return k, None
            _, kind, r = found
            return k, tmdb.detail(kind, r["id"])
        except Exception as e:
            print("fail", q, e)
            return k, None

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        for k, v in ex.map(work, todo.items()):
            if v and v.get("poster"):
                posters[k] = v
    # أبقِ عناوين الأيام الحالية فقط حتى لا يتضخم الملف
    posters = {k: v for k, v in posters.items() if k in titles}
    payload = {"generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
               "source": "TMDB (matched by title at build time; key never shipped)",
               "stats": {"titles": len(titles), "matched": len(posters),
                         "coverage": round(len(posters) / max(1, len(titles)), 3)},
               "posters": posters}
    out_path.write_text(json.dumps(payload, ensure_ascii=False,
                                   separators=(",", ":")), encoding="utf-8")
    print(payload["stats"], "->", out_path)


if __name__ == "__main__":
    main()
