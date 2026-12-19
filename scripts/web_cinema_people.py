#!/usr/bin/env python3
"""يبني people-index.json + أجزاء people-NN.json (~4MB) بجانب posters.json.

يقرأ posters.json (بعد web_cinema_posters.py)، يجمع معرفات الأشخاص من
cast/director/crew، ويجلب لكل شخص: الاسم والصورة والقسم وتاريخي الولادة
والوفاة ومكان الولادة والسيرة (عربية إن توفرت وإلا إنجليزية موسومة في
biography_lang) وأعمالاً مختصرة credits مرتبة بالأشهر (حتى 20).
الأولوية لمن يظهر في أعمال الدليل أكثر، وحدّ الجلب في التشغيل الواحد عبر
TMDB_PEOPLE_MAX_FETCH (الافتراضي 1500، و0 = بلا حدّ) حتى لا يطول أول
تشغيل بلا نهاية؛ الباقي يُستكمل في التشغيلات التالية بالأولوية نفسها.
التخزين المؤقت: لا يُعاد جلب شخص معروف إلا إن نقص أو مضى على جلبه أكثر
من 180 يوماً، وعند فشل الجلب يبقى السجل السابق كما هو. فشل شخص واحد لا
يكسر التشغيل، و429 يُحترم بتراجع (Retry-After أو أُسّي).
المفتاح من البيئة TMDB_API_KEY فقط (سرّ GitHub) ولا يصل إلى الموقع.
الاستعمال: TMDB_API_KEY=... python3 web_cinema_people.py [مجلد بيانات السينما]
"""
import collections, concurrent.futures, datetime, json, os, pathlib, random
import sys, time, urllib.error, urllib.parse, urllib.request

IMG = "https://image.tmdb.org/t/p/"
MAX_CREDITS = 20
STALE_DAYS = 180
DEFAULT_CAP = 1500
SOURCE = ("Data from TMDB (The Movie Database, themoviedb.org), fetched at build "
          "time; API key never shipped. TMDB does not endorse this site.")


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

    def person(self, pid, appearances):
        ar = self.get(f"person/{pid}", language="ar",
                      append_to_response="combined_credits")
        biography = (ar.get("biography") or "").strip()
        bio_lang = "ar" if biography else ""
        if not biography:
            try:
                en = self.get(f"person/{pid}", language="en-US")
                biography = (en.get("biography") or "").strip()
                bio_lang = "en" if biography else ""
            except Exception:
                biography, bio_lang = "", ""
        combined = ar.get("combined_credits") or {}
        credits = {}
        for role in ("cast", "crew"):
            for c in combined.get(role) or []:
                if not c.get("id") or c.get("adult"):
                    continue
                kind = c.get("media_type")
                if kind not in ("movie", "tv"):
                    continue
                title = c.get("title") or c.get("name") or ""
                if not title:
                    continue
                date = c.get("release_date") or c.get("first_air_date") or ""
                entry = credits.setdefault((kind, c["id"]), {
                    "id": c["id"], "type": kind, "title": title,
                    "year": date[:4],
                    "poster": IMG + "w185" + c["poster_path"]
                              if c.get("poster_path") else "",
                    "popularity": round(c.get("popularity") or 0, 1)})
                if role == "cast" and c.get("character"):
                    entry["character"] = c["character"]
                if role == "crew" and c.get("job"):
                    entry["job"] = c["job"]
        ranked = sorted(credits.values(),
                        key=lambda e: (e["popularity"], e["year"]), reverse=True)
        return {
            "id": pid,
            "name": ar.get("name") or "",
            "profile": IMG + "w185" + ar["profile_path"]
                       if ar.get("profile_path") else "",
            "known_for_department": ar.get("known_for_department") or "",
            "birthday": ar.get("birthday") or "",
            "deathday": ar.get("deathday") or "",
            "place_of_birth": ar.get("place_of_birth") or "",
            "biography": biography, "biography_lang": bio_lang,
            "credits": ranked[:MAX_CREDITS],
            "guide_appearances": appearances,
            "fetched_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }


def is_fresh(rec, now):
    """معروف ومكتمل ولم يمضِ على جلبه أكثر من STALE_DAYS."""
    if not isinstance(rec, dict) or not rec.get("name") or "credits" not in rec:
        return False
    try:
        fetched = datetime.datetime.fromisoformat(rec.get("fetched_at") or "")
    except ValueError:
        return False
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=datetime.timezone.utc)
    return (now - fetched).days < STALE_DAYS


def collect_people(posters):
    """معرف -> عدد أعمال الدليل التي يظهر فيها (عمل واحد يُحسب مرة)."""
    counts = collections.Counter()
    for rec in posters.values():
        if not isinstance(rec, dict):
            continue
        ids = set()
        for c in rec.get("cast") or []:
            if isinstance(c, dict) and c.get("id"):
                ids.add(c["id"])
        for field in ("director",):
            d = rec.get(field)
            if isinstance(d, dict) and d.get("id"):
                ids.add(d["id"])
        for c in rec.get("crew") or []:
            if isinstance(c, dict) and c.get("id"):
                ids.add(c["id"])
        counts.update(ids)
    return counts


PART_TARGET_BYTES = 4_000_000

def load_existing(base):
    """يقرأ الأجزاء إن وجد الفهرس، وإلا people.json القديم (ترحيل)."""
    index_path = base / "people-index.json"
    if index_path.exists():
        try:
            idx = json.loads(index_path.read_text(encoding="utf-8"))
            people = {}
            for part in idx.get("parts", []):
                d = json.loads((base / part["file"]).read_text(encoding="utf-8"))
                people.update(d.get("people", {}))
            if people:
                return people
        except Exception as e:
            print("people-index/parts غير قابلة للقراءة، نجرب people.json:", e)
    legacy = base / "people.json"
    if legacy.exists():
        try:
            return json.loads(legacy.read_text(encoding="utf-8")).get("people", {})
        except Exception as e:
            print("people.json غير قابل للقراءة، نبدأ من الصفر:", e)
    return {}

def write_parts(base, people, payload_meta):
    """يكتب أجزاء ~4MB مرتبة بالمعرف + فهرس بأسماء، ويبقي people.json
    محلياً فقط (مستثنى من git) لقراء الموقع القدامى عبر Oracle."""
    ordered = sorted(people.items(), key=lambda kv: int(kv[0]))
    parts, cur, cur_bytes = [], {}, 64
    for pid, rec in ordered:
        size = len(json.dumps({pid: rec}, ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8"))
        if cur and cur_bytes + size > PART_TARGET_BYTES:
            parts.append(cur); cur, cur_bytes = {}, 64
        cur[pid] = rec; cur_bytes += size
    if cur or not parts:
        parts.append(cur)
    meta = []
    for i, part in enumerate(parts):
        name = f"people-{i:02d}.json"
        text = json.dumps({"people": part}, ensure_ascii=False,
                          separators=(",", ":"))
        tmp = base / (name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(base / name)
        ids = [int(k) for k in part]
        meta.append({"file": name, "min": min(ids) if ids else 0,
                     "max": max(ids) if ids else 0, "count": len(part),
                     "bytes": len(text.encode("utf-8"))})
    # حذف أجزاء قديمة زائدة عن العدد الحالي
    for old in base.glob("people-*.json"):
        if old.name not in {m["file"] for m in meta} and old.name != "people-index.json":
            old.unlink()
    index = dict(payload_meta)
    index["parts"] = meta
    index["names"] = {pid: rec.get("name", "") for pid, rec in ordered}
    tmp = base / "people-index.json.tmp"
    tmp.write_text(json.dumps(index, ensure_ascii=False,
                              separators=(",", ":")), encoding="utf-8")
    tmp.replace(base / "people-index.json")
    # نسخة محلية كاملة لقراء قدامى (Oracle فقط، لا تُرفع إلى git)
    legacy = dict(payload_meta); legacy["people"] = people
    tmp = base / "people.json.tmp"
    tmp.write_text(json.dumps(legacy, ensure_ascii=False,
                              separators=(",", ":")), encoding="utf-8")
    tmp.replace(base / "people.json")
    return meta


def main():
    base = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else \
        pathlib.Path(__file__).resolve().parent.parent / "data"
    posters_path = base / "posters.json"
    out_path = base / "people.json"
    if not posters_path.exists():
        print(f"لا يوجد {posters_path}: شغّل web_cinema_posters.py أولاً. لم يُكتب شيء.")
        return
    try:
        posters = json.loads(posters_path.read_text(encoding="utf-8")).get("posters", {})
    except Exception as e:
        print("posters.json غير قابل للقراءة:", e, "— لم يُكتب شيء.")
        return
    counts = collect_people(posters)
    people = load_existing(base)
    now = datetime.datetime.now(datetime.timezone.utc)
    # الأولوية: الأكثر ظهوراً في الدليل أولاً
    ordered = sorted(counts, key=lambda pid: (-counts[pid], pid))
    todo = [pid for pid in ordered if not is_fresh(people.get(str(pid)), now)]
    fresh = len(ordered) - len(todo)
    key = os.environ.get("TMDB_API_KEY", "").strip()
    if not key:
        print(f"TMDB_API_KEY غير مضبوط: {len(counts)} شخصاً في الدليل، "
              f"{fresh} مخزّناً حديثاً، و{len(todo)} بانتظار الجلب. لم يُكتب شيء جديد.")
        return
    try:
        cap = int(os.environ.get("TMDB_PEOPLE_MAX_FETCH", "") or DEFAULT_CAP)
    except ValueError:
        cap = DEFAULT_CAP
    queue = todo if cap <= 0 else todo[:cap]
    deferred = len(todo) - len(queue)
    tmdb = TMDB(key)
    fetched = failed = 0

    def work(pid):
        try:
            return pid, tmdb.person(pid, counts[pid])
        except Exception as e:
            print("fail person", pid, e)
            return pid, None

    with concurrent.futures.ThreadPoolExecutor(8) as ex:
        for pid, rec in ex.map(work, queue):
            if rec and rec.get("name"):
                people[str(pid)] = rec
                fetched += 1
            else:
                failed += 1  # السجل السابق (إن وجد) يبقى كما هو
    # أبقِ أشخاص الدليل الحالي فقط حتى لا يتضخم الملف، وحدّث عدّاد الظهور
    people = {str(pid): people[str(pid)] for pid in counts if str(pid) in people}
    for pid, rec in people.items():
        rec["guide_appearances"] = counts[int(pid)]
    payload = {"generated_at": now.isoformat(), "source": SOURCE,
               "stats": {"people_in_guide": len(counts), "stored": len(people),
                         "coverage": round(len(people) / max(1, len(counts)), 3),
                         "fetched_this_run": fetched, "fresh_cached": fresh,
                         "failed": failed, "deferred_by_cap": deferred,
                         "max_fetch_per_run": cap if cap > 0 else None},
               }
    meta = write_parts(base, people, payload)
    print(payload["stats"], "->", len(meta), "parts, max",
          max(m["bytes"] for m in meta), "bytes")


if __name__ == "__main__":
    main()
