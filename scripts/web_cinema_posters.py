#!/usr/bin/env python3
"""يبني posters.json لصفحة السينما: مطابقة عناوين الدليل مع TMDB.

يعمل في مستودع القنوات بعد توليد ملفات أيام السينما، بمفتاح TMDB_API_KEY
من البيئة فقط (سرّ GitHub)؛ الموقع يقرأ posters.json ولا يرى المفتاح أبداً.
لكل عنوان: ملصق وخلفية، عنوان أصلي، سنة، تقييم، مدة، نوع، قصة (عربية إن
توفرت)، طاقم تمثيل كائنات {id,name,character,profile} حتى 12، مخرج كائن
{id,name,profile} أو {}، وكتّاب/منشئون مختصرون في crew.
يُبقي النتائج السابقة مخزّنة فلا يعيد بحث عنوان معروف؛ والسجلات القديمة
الناقصة (cast أسماء نصية أو بلا backdrop/original_title/crew) تُعاد جلبها
مرة واحدة بمعرفها المخزّن ثم تصبح حديثة فلا تُلمس بعدها.
فشل عنوان واحد لا يكسر التشغيل، و429 يُحترم بتراجع (Retry-After أو أُسّي).
حدّ اختياري لعدد الجلب في التشغيل: TMDB_POSTERS_MAX_FETCH (0 أو غائب = بلا حدّ).
الاستعمال: TMDB_API_KEY=... python3 web_cinema_posters.py [مجلد بيانات السينما]
"""
import concurrent.futures, datetime, difflib, json, os, pathlib, random, re, sys
import time, unicodedata, urllib.error, urllib.parse, urllib.request

GENERIC = {"movie", "film", "series", "programme", "program", "show", "cinema", "the movie"}
IMG = "https://image.tmdb.org/t/p/"
WRITER_JOBS = ("Writer", "Screenplay", "Story", "Creator", "Novel", "Characters")
SOURCE = ("Data from TMDB (The Movie Database, themoviedb.org), matched by title "
          "at build time; API key never shipped. TMDB does not endorse this site.")


def norm_title(t):
    """تطبيع موحّد مع normTitle في cinema/app.js وentity.js حرفياً:
    تشكيل/همزات/تاء مربوطة/ألف مقصورة، وحذف ذيل الموسم/الحلقة كاملاً
    (كان بايثون يحذف الرمز فقط وجافاسكربت تحذف ما بعده فتختلف المفاتيح)."""
    t = unicodedata.normalize("NFKD", str(t or ""))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = re.sub(r"[\u064b-\u0652\u0640]", "", t)
    t = t.translate(str.maketrans("إأآةىؤئ", "اااهيوي"))
    t = re.sub(r"\bS\d{1,2}E\d{1,3}\b.*$", " ", t, flags=re.I)
    t = re.sub(r"\b(season|episode|part)\s*\d+\b.*$", " ", t, flags=re.I)
    t = re.sub(r"(الموسم|الحلقه|الجزء)\s*\d+.*$", " ", t)
    t = re.sub(r"\(\d{4}\)|\[\d{4}\]", " ", t)
    t = re.sub(r"[^a-z0-9\u0600-\u06FF]+", " ", t)
    return " ".join(t.split())


def fold_translit(t):
    """طيّ اختلافات النقل الصوتي العربي: Zilzal=Zelzal، El/Al، ou/u،
    الحروف المشددة، ونهايات ة/ه المنقولة ah/a. للمقارنة فقط لا للعرض."""
    t = norm_title(t)
    t = re.sub(r"\b(el|al|il|ul)\b", "al", t)
    t = t.replace("kh", "x").replace("sh", "c").replace("gh", "g")
    t = t.replace("ou", "u").replace("oo", "u").replace("ee", "i")
    t = re.sub(r"[ei]", "i", t)
    t = re.sub(r"(.)\1+", r"\1", t)
    t = re.sub(r"ah\b", "a", t)
    return t


# أسماء بديلة موثقة: عنوان الدليل المنقول صوتياً -> بحث TMDB بالأصل العربي.
# تُضاف فقط بعد التحقق أن العمل موجود في TMDB بهذا الاسم (لا تخمين).
ALIASES = {
    "zilzal": "زلزال",          # TMDB tv/88929 Zelzal (2019)، الدليل يكتب Zilzal
    "sahar el layali": "سهر الليالي",
    "el le ba": "اللعبة",
}


def clean_query(t):
    t = re.sub(r"\bS\d{1,2}E\d{1,3}\b.*$", "", str(t or ""), flags=re.I)
    t = re.sub(r"\(\d{4}\)|\[.*?\]", "", t)
    return " ".join(t.split()).strip(" -–—:")


def person_obj(p, extra=None):
    obj = {"id": p.get("id"), "name": p.get("name") or "",
           "profile": IMG + "w185" + p["profile_path"] if p.get("profile_path") else ""}
    if extra:
        obj.update(extra)
    return obj


def needs_refresh(rec):
    """سجل قديم ناقص: cast أسماء، أو director نص، أو مفاتيح جديدة غائبة."""
    if not isinstance(rec, dict):
        return True
    if any(k not in rec for k in ("backdrop", "original_title", "crew")):
        return True
    if isinstance(rec.get("director"), str):
        return True
    return any(not isinstance(c, dict) or not c.get("id")
               for c in (rec.get("cast") or []))


class TMDB:
    def __init__(self, key):
        self.key = key

    def get(self, path, **params):
        params["api_key"] = self.key
        url = "https://api.themoviedb.org/3/" + path + "?" + urllib.parse.urlencode(params)
        delay = 2.0
        for attempt in range(6):
            req = urllib.request.Request(url, headers={"User-Agent": "StreamBoxWeb/1.0"})
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 5:
                    wait = e.headers.get("Retry-After") if e.headers else None
                    try:
                        wait = float(wait)
                    except (TypeError, ValueError):
                        wait = delay
                    time.sleep(min(max(wait, 1.0), 60.0) + random.uniform(0, 1))
                    delay = min(delay * 2, 32.0)
                    continue
                if e.code >= 500 and attempt < 2:
                    time.sleep(delay + random.uniform(0, 1))
                    delay = min(delay * 2, 32.0)
                    continue
                raise
            except (urllib.error.URLError, TimeoutError):
                if attempt < 2:
                    time.sleep(delay + random.uniform(0, 1))
                    delay = min(delay * 2, 32.0)
                    continue
                raise

    def search(self, title, year=""):
        """بحث بلغتين ونوعين، تسجيل غامض مع طيّ النقل الصوتي وعتبة قبول.
        قبل r20: لغة واحدة وأول 5 وقبول أي نتيجة بملصق مهما بَعُدت،
        فتضيع الأعمال العربية المنقولة صوتياً (Zilzal مقابل Zelzal)
        وقد يُقبل ملصق عمل آخر شعبي. يعيد (score,kind,result,reason)."""
        queries = [title]
        alias = ALIASES.get(norm_title(title))
        if alias and alias not in queries:
            queries.append(alias)
        stripped = re.sub(r"^(the|a|an)\s+", "", title, flags=re.I)
        if stripped != title:
            queries.append(stripped)
        best = None
        saw_results = saw_poster = False
        for q in queries:
            langs = ("ar", "en-US") if re.search(r"[\u0600-\u06FF]", q) else ("en-US", "ar")
            for kind in ("tv", "movie"):
                for lang in langs:
                    params = dict(query=q, language=lang, include_adult="false")
                    if year:
                        params["first_air_date_year" if kind == "tv"
                               else "primary_release_year"] = year
                    try:
                        data = self.get(f"search/{kind}", **params)
                    except Exception:
                        continue
                    for r in data.get("results", [])[:10]:
                        saw_results = True
                        if not r.get("poster_path"):
                            continue
                        saw_poster = True
                        names = [r.get("title") or r.get("name") or "",
                                 r.get("original_title") or r.get("original_name") or ""]
                        sim = 0.0
                        for n in names:
                            if not n:
                                continue
                            sim = max(sim,
                                difflib.SequenceMatcher(None, norm_title(q), norm_title(n)).ratio(),
                                difflib.SequenceMatcher(None, fold_translit(q), fold_translit(n)).ratio(),
                                difflib.SequenceMatcher(None, fold_translit(title), fold_translit(n)).ratio())
                        date = r.get("release_date") or r.get("first_air_date") or ""
                        score = sim + (0.05 if year and date[:4] == year else 0) \
                            + (0.03 if r.get("original_language") == "ar"
                               and fold_translit(title) != norm_title(title) else 0) \
                            + min(r.get("popularity") or 0, 50) / 5000
                        if best is None or score > best[0]:
                            best = (score, kind, r, sim)
                    if best and best[3] >= 0.98:
                        return best + ("exact",)
            if best and best[3] >= 0.9:
                break
        if best and best[3] >= 0.82:
            return best + ("fuzzy",)
        reason = ("below_threshold" if saw_poster else
                  "no_poster_in_results" if saw_results else "no_results")
        return (best + (reason,)) if best else (0, None, None, 0, reason)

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
        cast_raw = sorted((c for c in (credits.get("cast") or []) if c.get("id")),
                          key=lambda c: c.get("order", 999))
        cast = [person_obj(c, {"character": c.get("character") or ""})
                for c in cast_raw[:12]]
        crew_raw = credits.get("crew") or []
        creators = ar.get("created_by") or []
        if kind == "tv" and creators:
            director = person_obj(creators[0])
        else:
            d = next((c for c in crew_raw if c.get("job") == "Director" and c.get("id")), None)
            if d is None and creators:
                d = creators[0]
            director = person_obj(d) if d else {}
        crew, seen = [], set()
        if director.get("id"):
            seen.add(director["id"])
        for job in WRITER_JOBS:
            for c in crew_raw:
                if c.get("job") == job and c.get("id") and c["id"] not in seen:
                    seen.add(c["id"])
                    crew.append(person_obj(c, {"job": job}))
        for c in creators:  # منشئو المسلسلات لا يظهرون دائماً في crew
            if c.get("id") and c["id"] not in seen:
                seen.add(c["id"])
                crew.append(person_obj(c, {"job": "Creator"}))
        date = ar.get("release_date") or ar.get("first_air_date") or ""
        runtime = ar.get("runtime") or ((ar.get("episode_run_time") or [None])[0])
        return {
            "poster": IMG + "w500" + ar["poster_path"] if ar.get("poster_path") else "",
            "backdrop": IMG + "w780" + ar["backdrop_path"] if ar.get("backdrop_path") else "",
            "tmdb_id": tmdb_id, "type": kind,
            "title": ar.get("title") or ar.get("name") or "",
            "original_title": ar.get("original_title") or ar.get("original_name") or "",
            "year": date[:4], "rating": round(ar.get("vote_average") or 0, 1),
            "runtime": runtime,
            "genres": [g["name"] for g in (ar.get("genres") or [])][:3],
            "overview": overview, "cast": cast, "director": director,
            "crew": crew[:6],
            "trailer": trailer,
        }


def main():
    base = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else \
        pathlib.Path(__file__).resolve().parent.parent / "data"
    out_path = base / "posters.json"
    titles = {}
    for f in sorted(base.glob("cinema-*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception as e:
            print("skip unreadable day file", f.name, e)
            continue
        for c in d.get("channels", []):
            for p in c.get("programmes", []):
                q = clean_query(p.get("title"))
                if q and q.lower() not in GENERIC and len(q) >= 3:
                    titles.setdefault(norm_title(q), q)
    posters = {}
    if out_path.exists():
        try:
            posters = json.loads(out_path.read_text(encoding="utf-8")).get("posters", {})
        except Exception as e:
            print("posters.json unreadable, starting empty:", e)
    new_todo = {k: v for k, v in titles.items() if k not in posters}
    stale = {k: titles[k] for k in titles
             if k in posters and needs_refresh(posters[k])}
    key = os.environ.get("TMDB_API_KEY", "").strip()
    if not key:
        print(f"TMDB_API_KEY غير مضبوط: {len(new_todo)} عنواناً جديداً بانتظار المطابقة، "
              f"و{len(stale)} سجلاً قديماً بانتظار التحديث، و{len(posters)} مخزّناً. "
              f"لم يُكتب شيء جديد.")
        return
    try:
        cap = int(os.environ.get("TMDB_POSTERS_MAX_FETCH", "0") or 0)
    except ValueError:
        cap = 0
    # الجديد أولاً (بلا ملصق أصلاً) ثم تحديث القديم؛ الحدّ إن ضُبط يشمل الكل
    queue = [("new", k, q) for k, q in new_todo.items()] + \
            [("refresh", k, q) for k, q in stale.items()]
    deferred = 0
    if cap > 0 and len(queue) > cap:
        deferred = len(queue) - cap
        queue = queue[:cap]
    tmdb = TMDB(key)
    fetched = refreshed = failed = 0
    unmatched_reasons = {}

    def work(item):
        mode, k, q = item
        try:
            if mode == "refresh":
                old = posters.get(k) or {}
                if old.get("tmdb_id") and old.get("type") in ("movie", "tv"):
                    return mode, k, tmdb.detail(old["type"], old["tmdb_id"])
            year_m = re.search(r"\((\d{4})\)", q)
            found = tmdb.search(q, year_m.group(1) if year_m else "")
            if not found or not found[2] or found[4] not in ("exact", "fuzzy"):
                return mode, k, ("unmatched", found[4] if found else "no_results")
            _, kind, r = found[0], found[1], found[2]
            return mode, k, tmdb.detail(kind, r["id"])
        except Exception as e:
            print("fail", q, e)
            return mode, k, None

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        for mode, k, v in ex.map(work, queue):
            if isinstance(v, tuple) and v and v[0] == "unmatched":
                unmatched_reasons[v[1]] = unmatched_reasons.get(v[1], 0) + 1
                failed += 1
            elif v and v.get("poster"):
                posters[k] = v
                if mode == "refresh":
                    refreshed += 1
                else:
                    fetched += 1
            else:
                failed += 1  # القديم يبقى كما هو عند فشل تحديثه
    # أبقِ عناوين الأيام الحالية فقط حتى لا يتضخم الملف
    posters = {k: v for k, v in posters.items() if k in titles}
    payload = {"generated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
               "source": SOURCE,
               "stats": {"titles": len(titles), "matched": len(posters),
                         "coverage": round(len(posters) / max(1, len(titles)), 3),
                         "fetched_new": fetched, "refreshed": refreshed,
                         "failed_or_unmatched": failed, "deferred_by_cap": deferred,
                         "unmatched_reasons": unmatched_reasons},
               "posters": posters}
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False,
                              separators=(",", ":")), encoding="utf-8")
    tmp.replace(out_path)
    print(payload["stats"], "->", out_path)
    # الأشخاص بعده مباشرة: سير العمل اليومي يستدعي هذا الملف وحده،
    # فربط people هنا يغني عن تعديل ملف سير العمل. فشله لا يكسر الملصقات.
    try:
        import subprocess
        people = pathlib.Path(__file__).resolve().parent / "web_cinema_people.py"
        if people.exists():
            subprocess.run([sys.executable, str(people), str(base)],
                           check=False, timeout=3600)
    except Exception as e:
        print("people step failed, keeping previous people.json:", e)


if __name__ == "__main__":
    main()
