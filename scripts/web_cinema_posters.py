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
    t = re.sub(r"[^\w]+|_", " ", t)  # كل الحروف: السيريلية/اليونانية كانت تُحذف فتتصادم المفاتيح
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


# أسماء بديلة موثقة: عنوان الدليل المنقول صوتياً/المترجم إنجليزياً ->
# بحث TMDB بالأصل العربي. كل مدخل تحققنا 2026-12-16 أن بحث TMDB
# بالعربية يعيد العمل نفسه بملصق (لا تخمين). المفتاح = norm_title.
ALIASES = {
    "zilzal": "زلزال",          # TMDB tv/88929 Zelzal (2019)، الدليل يكتب Zilzal
    "sahar el layali": "سهر الليالي",
    "el le ba": "اللعبة",
    "wanis s diaries": "يوميات ونيس",
    "qat wareed": "قطع وريد",
    "vein tear": "قطع وريد",
    "i m shahira i m the traitor": "أنا شهيرة أنا الخائن",
    "darb al thahab": "درب الذهب",
    "al masyadah": "المصيدة",
    "shabab emra ah": "شباب امرأة",
    "al nos again": "النص التاني",
    "al rifaei s house": "بيت الرفاعي",
    "the distant city": "المدينة البعيدة",
    "children of imbaba": "ولاد إمبابة",
    "halet a shq": "حالة عشق",
    "the children of karim s ladies": "أولاد حريم كريم",
    "zawj taht al talab": "زوج تحت الطلب",
    "al rayyes omar harb": "الريس عمر حرب",
    "al toot wa al naboot": "التوت والنبوت",
    "bergwan alley": "حارة برجوان",
    "ebn alosoul": "ابن الأصول",
    "khafaya alqoloub": "خفايا القلوب",
    "makanak fel qalb hwa alqalb kolo": "مكانك في القلب هو القلب كله",
    "asmaytouha guddan": "أسميتها جودان",
    "qadari bela lawn": "قدري بلا لون",
    "matahah": "متاهة",
    "khotowaat sagheerah": "خطوات صغيرة",
    "o omoor a a eleyyah": "أمور عائلية",
    "qabel wa ba ed": "قبل وبعد",
    "complex 75": "مجمع 75",
    # جولة 2026-12-16 الثانية: أفلام عربية منقولة صوتياً/مترجمة في الدليل
    "anakeed": "عناقيد", "45 youm": "45 يوم",
    "alashan rabbena yehebbak": "علشان ربنا يحبك",
    "ded al hokomah": "ضد الحكومة", "did al hokuma": "ضد الحكومة",
    "rehlat yusuf": "رحلة يوسف", "barra el manhag": "برا المنهج",
    "el ameel sefr": "Agent Zero", "badal faqed": "بدل فاقد",
    "mohema mosh mohema": "مهمة مش مهمة", "shaaban al fares": "شعبان الفارس",
    "bihabk": "بحبك", "maqlab haramiah": "مقلب حرامية",
    "a prank of thieves": "مقلب حرامية", "tabakh el rayes": "طباخ الريس",
    "asef a la al ez aj": "آسف على الإزعاج", "okdet el khawaga": "عقدة الخواجة",
    "mohema fi tal abeb": "مهمة في تل أبيب", "akher el donia": "آخر الدنيا",
    "al ba dh yathhab le al ma thoon marratayn": "البعض يذهب للمأذون مرتين",
    "some go to the marriage registrar twice": "البعض يذهب للمأذون مرتين",
    "a sheq": "عاشق", "el awwelah fi el gharam": "الأولى في الغرام",
    "awlad harim karim": "أولاد حريم كريم", "ahlam omrena": "أحلام عمرنا",
    "dreams of our life": "أحلام عمرنا", "men ghayr wada": "من غير وداع",
    "loqmat al a ysh": "لقمة العيش", "ayza atjawwez": "عايزة أتجوز",
    "batal le al nehayah": "بطل للنهاية", "a hero to the end": "بطل للنهاية",
    "al qalb lah ahkam": "القلب له أحكام",
    "the heart has it s own rules": "القلب له أحكام",
    "al safera aziza": "السفيرة عزيزة", "el limbi 8 giga": "اللمبي 8 جيجا",
    "ellembi 8 gega": "اللمبي 8 جيجا",
    "al aghbeya al thalathah": "الأغبياء الثلاثة", "sa at redha": "ساعة رضا",
    "el beh el bawwab": "البيه البواب", "mr doorman": "البيه البواب",
    "al rajol al akhtar": "الرجل الأخطر", "bi 100 ragel": "ب100 رجل",
    "lil ma arees faqat": "للمعاريس فقط", "bayt al ahlam": "بيت الأحلام",
    "haflet montasaf el layl": "حفلة منتصف الليل",
    "manteqa mahdhoura": "منطقة محظورة", "balad al banat": "بلد البنات",
    "gawaz be qarar gumhuri": "جواز بقرار جمهوري", "qalb ommoh": "قلب أمه",
    "bolteyya": "بلطية العايمة", "balteyyah al a aymah": "بلطية العايمة",
    "aqetleny men fedlek": "اقتلني من فضلك",
    "aa elah moshaghebah jeddan": "عائلة مشاغبة جدا",
    "a very troublesome family": "عائلة مشاغبة جدا",
    "a ala bab el wazeer": "على باب الوزير",
    "esmail yassin fe al ostool": "إسماعيل يس في الأسطول",
    "al wad sayed al shaghal": "الواد سيد الشغال",
    "rajol faqad a qlah": "رجل فقد عقله", "omar we salma 2": "عمر وسلمى 2",
    "short wa fanela wa cap": "شورت وفانلة وكاب",
    "al wesadah al khaleyah": "الوسادة الخالية", "qalb al asad": "قلب الأسد",
    "jari al wohoosh": "جري الوحوش", "tamaseeh al neel": "تماسيح النيل",
    "othkoreeni": "اذكريني", "al layali al dafe ah": "الليالي الدافئة",
    "the boss omar harb": "الريس عمر حرب", "qoloub ananiah": "قلوب أنانية",
}

# قاموس موسّع خارجي (2026-12-22): مفاتيح norm_title -> بحث موثّق،
# يُولّد بفحص TMDB فعلي لكل مدخل قبل إدخاله، فيتسع بلا تضخيم الكود.
try:
    _extra = json.loads((pathlib.Path(__file__).resolve().parent
                         / "title_aliases.json").read_text(encoding="utf-8"))
    if isinstance(_extra, dict):
        ALIASES.update({norm_title(k): v for k, v in _extra.items() if v})
except Exception:
    pass

# حشو دليل لا عمل له: يُستبعد من العناوين أصلاً (لا بوستر له بطبيعته)
FILLER = re.compile(
    r"^(unknown( show)?|tv guide is not available|channel no longer available|"
    r"teleshopping.*|.*\bpreview\b.*|.*\bhighlights?\b.*|salat al.*|"
    r"haflat (rotana|umm kulthum)|recital.*|islamic library|"
    r"in the (host of god|light of holy quran)|arabic movie|"
    r"la (chaîne|deuxième chaîne).*|le (plus grand|meilleur du).*|"
    r"les chaînes rotana|dmc drama|aaryaa cinema|film1 pakket|"
    r"magenta cinema christmas|good news on great.*|"
    r"todavía es un misterio|director.s premiere|arabwood|"
    r"rotana sport.*|films and stars|royal documentaries|"
    r"world of freesports|the outdoor sports show|gearing up|"
    r"motorshow.*|wdsc highlights.*|televenta.*|tv ?shop.*|shopping.*|"
    r"(ctv|breaking|top|hit|best) music.*|music (show|hits|videos).*|"
    r".*\b(news|noticias|nachrichten)\b.*|news(hour|room|desk|line).*|tnt buzz|"
    r"hollywood one on one.*|cinema news.*|hollywood on set.*|"
    r"hbo movies|film aksion|závěr vysílání|courts métrages|"
    r"filmové minuty|24h/24.*|vivez le meilleur.*|मूवी|"
    r"imam .* reading|.*\b(quran|fiqh)\b.*|sabah.*|"
    r"dreamy nights|art, activity.*|magical first discoveries|"
    r"imagination playground|good-morning stretch|family fun time.*|"
    r"relax and unwind|topics of interest.*|ask (zad|with).*)$", re.I)


def title_variants(t):
    """متغيرات بحث من عنوان الدليل: الدليل يكتب عناوين محلية مترجمة
    مع ذيول (نوع/بلد/سنة، - thriller، موسم، عنوان حلقة بعد :) وبحث
    TMDB يفشل مع الذيل وينجح بدونه (تحقق 2026-12-16 على عينة 100)."""
    vs = []

    def add(x):
        x = " ".join(str(x or "").split()).strip(" -–—:„“”\"'")
        if len(x) >= 3 and x.lower() not in [v.lower() for v in vs]:
            vs.append(x)

    add(t)
    m = re.search(r"[„\"«]([^„\"»]{3,})[\"»]", t)
    if m:
        add(m.group(1))
    x = re.sub(r"\bS\d{1,2}(E\d{1,3})?\b.*$", "", t, flags=re.I)
    x = re.sub(r"\b(Stag\.?|Season|Episode|Part)\s*\d+\b.*$", "", x, flags=re.I)
    x = re.sub(r",\s*[^,]*,\s*[^,]*,\s*\d{4}\s*$", "", x)  # نوع، بلد، سنة
    x = re.sub(r"\s*[-–—]\s*(thriller|drama|comedy|horror|action|romance|"
               r"romantikus film|film|movie|extended.*|director.*)$", "",
               x, flags=re.I)
    x = re.sub(r"\s*\(\d{4}\)\s*$", "", x)
    add(x)
    if ":" in x:
        add(x.rsplit(":", 1)[0])       # حذف عنوان الحلقة الأخير
        add(x.split(":")[0])
    if " / " in x:
        for part in x.split(" / "):
            add(part)
    if " - " in x:
        add(x.split(" - ")[0])
        add(x.rsplit(" - ", 1)[0])
    add(x.replace("'", ""))
    add(re.sub(r"^(the|a|an|el|al)\s+", "", x, flags=re.I))
    # ذيول موسم/حلقة/سنة بأشكال الدليل المختلفة
    y = re.sub(r"\s+(S\d{1,2}|Season \d+|Ep\.?\s*\d+|E\d{1,3}|#\d+|"
               r"الموسم\s*\d+.*|الحلقة\s*\d+.*|Episode\s*\d+.*)$", "", x, flags=re.I)
    y = re.sub(r"\s+(19|20)\d{2}$", "", y)
    y = re.sub(r"\s+(II|III|IV|V|VI|VII|VIII|IX|X)\.?$", "", y)
    add(y)
    if " | " in x:
        for part in x.split(" | "):
            add(part)
    m2 = re.search(r"\(([^()]{3,})\)", x)  # العنوان الأصلي بين قوسين
    if m2:
        add(m2.group(1))
        add(re.sub(r"\s*\([^()]*\)", "", x))
    # طيّ نقل صوتي كاستعلام بحث: el/al، ou/u، ee/i، مضاعفات، ah/a
    f = re.sub(r"\b(el|il|ul)\b", "al", y, flags=re.I)
    f = f.replace("ou", "u").replace("oo", "u").replace("ee", "i")
    f = re.sub(r"(.)\1+", r"\1", f)
    f = re.sub(r"ah\b", "a", f, flags=re.I)
    if f.lower() != y.lower():
        add(f)
    for cand in [t, x] + vs:
        alias = ALIASES.get(norm_title(cand))
        if alias:
            add(alias)
            break
    return vs[:9]


def clean_query(t):
    t = re.sub(r"\bS\d{1,2}E\d{1,3}\b.*$", "", str(t or ""), flags=re.I)
    t = re.sub(r"\s+(الموسم|الحلقة)\s*\d+.*$", "", t)
    t = re.sub(r"\s+Episode\s*\d+.*$", "", t, flags=re.I)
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

    def _sim(self, a, b):
        na, nb = norm_title(a), norm_title(b)
        ta, tb = set(na.split()), set(nb.split())
        token = 1.0 if ta and ta == tb else (
            len(ta & tb) / max(1, len(ta | tb)) if ta and tb else 0)
        return max(
            difflib.SequenceMatcher(None, na, nb).ratio(),
            difflib.SequenceMatcher(None, fold_translit(a), fold_translit(b)).ratio(),
            token if token >= 0.8 else 0)

    def _alt_names(self, kind, tmdb_id):
        """أسماء العمل البديلة والمترجمة: بحث TMDB يطابق العنوان المحلي
        (Боен клуб -> Fight Club) لكن نتيجة البحث لا تحمل إلا الاسم
        الإنجليزي/الأصلي، فالتسجيل ضدهما يرفض الصحيح. التحقق هنا."""
        names = []
        for ep in ("alternative_titles", "translations"):
            try:
                d = self.get(f"{kind}/{tmdb_id}/{ep}")
            except Exception:
                continue
            for it in d.get("results", d.get("titles", d.get("translations", []))):
                n = it.get("title") or (it.get("data") or {}).get("title") \
                    or (it.get("data") or {}).get("name") or ""
                if n:
                    names.append(n)
        return names

    def search(self, title, year="", hint=""):
        """بحث بمتغيرات منظفة + تحقق بالأسماء البديلة/المترجمة.
        hint: تلميح قناة ('tv'/'movie'/'ar') لترجيح النوع/اللغة فقط.
        يعيد (score,kind,result,sim,reason)."""
        if not year:
            m = re.search(r",\s*[^,]*,\s*[^,]*,\s*(\d{4})\s*$", title)
            year = m.group(1) if m else ""
        cands = {}   # (kind,id) -> [sim, kind, result, query]
        saw_results = saw_poster = False
        for q in title_variants(title):
            arabic_hint = hint.startswith("ar")
            script_lang = next((code for pat, code in (
                (r"[\uAC00-\uD7A3]", "ko"), (r"[\u0370-\u03FF]", "el"),
                (r"[\u0590-\u05FF]", "he"), (r"[\u0900-\u097F]", "hi"),
                (r"[\u0E00-\u0E7F]", "th"), (r"[\u0400-\u04FF]", "ru"),
                (r"[\u4E00-\u9FFF]", "zh")) if re.search(pat, q)), None)
            langs = ("ar", "en-US") if (arabic_hint or
                     re.search(r"[\u0600-\u06FF]", q)) else \
                    ((script_lang, "en-US") if script_lang else ("en-US",))
            kinds = ("tv", "movie") if hint.endswith("tv") else ("movie", "tv")
            for kind in kinds:
                for lang in langs:
                    try:
                        data = self.get(f"search/{kind}", query=q, language=lang,
                                        include_adult="false")
                    except Exception:
                        continue
                    for r in data.get("results", [])[:20]:
                        saw_results = True
                        if not r.get("poster_path"):
                            continue
                        saw_poster = True
                        names = [r.get("title") or r.get("name") or "",
                                 r.get("original_title") or r.get("original_name") or ""]
                        sim = max([self._sim(q, n) for n in names if n] +
                                  [self._sim(title, n) for n in names if n] + [0])
                        key = (kind, r["id"])
                        if key not in cands or sim > cands[key][0]:
                            cands[key] = [sim, kind, r, q]
            if cands and max(c[0] for c in cands.values()) >= 0.98:
                break
        if not cands:
            return (0, None, None, 0,
                    "no_poster_in_results" if saw_results else "no_results")

        def rank(c):
            sim, kind, r, q = c
            date = r.get("release_date") or r.get("first_air_date") or ""
            return sim + (0.1 if year and date[:4] == year else
                          -0.25 if year and date[:4] else 0) \
                + (0.03 if hint.startswith("ar") and r.get("original_language") == "ar" else 0) \
                + (0.05 if hint.endswith(kind) else 0) \
                + min(r.get("popularity") or 0, 50) / 5000

        ordered = sorted(cands.values(), key=rank, reverse=True)
        best = ordered[0]
        bdate = best[2].get("release_date") or best[2].get("first_air_date") or ""
        if best[0] >= 0.82 and (not year or not bdate[:4] or bdate[:4] == year):
            return (rank(best), best[1], best[2], best[0], "fuzzy")
        # تحقق بالأسماء البديلة/المترجمة لأفضل المرشحين: قبول صارم،
        # ونختار الأفضل ترتيباً بين الموثّقين لا أولهم (Behálózva:
        # Dragnet فيلم بترجمة مجرية دقيقة مقابل مسلسل باسم بديل دقيق)
        verified = []
        for c in ordered[:12]:
            for n in self._alt_names(c[1], c[2]["id"]):
                s = max(self._sim(title, n), self._sim(c[3], n))
                if s > c[0]:
                    c[0] = s
            if c[0] >= 0.80:
                verified.append(c)
        if verified:
            c = max(verified, key=rank)
            date = c[2].get("release_date") or c[2].get("first_air_date") or ""
            if not year or not date[:4] or date[:4] == year:
                return (rank(c), c[1], c[2], c[0], "alt_title")
        reason = "below_threshold" if saw_poster else "no_results"
        return (rank(best), best[1], best[2], best[0], reason)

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
    hints = {}
    excluded_filler = set()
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
                    if FILLER.match(q):
                        excluded_filler.add(norm_title(q))
                        continue
                    k = norm_title(q)
                    titles.setdefault(k, q)
                    name = (c.get("name") or "").lower()
                    cat = c.get("category") or ""
                    kind_hint = ("tv" if cat in ("series", "anime", "kids")
                                 or "drama" in name else
                                 "movie" if cat == "movie" or any(
                                     w in name for w in
                                     ("cinema", "aflam", "movies", "film")) else "")
                    hint = ("ar-" + kind_hint) if c.get("arabic") else kind_hint
                    if hint and k not in hints:
                        hints[k] = hint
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
            found = tmdb.search(q, year_m.group(1) if year_m else "", hints.get(k, ""))
            if not found or not found[2] or found[4] not in ("exact", "fuzzy", "alt_title"):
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
                         "unmatched_reasons": unmatched_reasons,
                         "excluded_filler": len(excluded_filler)},
               "posters": posters}
    tmp = out_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False,
                              separators=(",", ":")), encoding="utf-8")
    tmp.replace(out_path)
    print(payload["stats"], "->", out_path)
    # نسخة مخففة للهاتف: بلا طاقم/مقاطع/خلفيات، وصف قصير فقط
    slim = {}
    for k, v in posters.items():
        slim[k] = {f: v.get(f) for f in
                   ("poster", "title", "original_title", "year", "rating",
                    "runtime", "genres", "type", "tmdb_id")}
        ov = (v.get("overview") or "").strip()
        slim[k]["overview"] = ov[:140]
    slim_payload = {"generated_at": payload["generated_at"], "source": SOURCE,
                    "stats": payload["stats"], "posters": slim}
    slim_path = base / "posters-slim.json"
    tmp2 = slim_path.with_suffix(".json.tmp")
    tmp2.write_text(json.dumps(slim_payload, ensure_ascii=False,
                               separators=(",", ":")), encoding="utf-8")
    tmp2.replace(slim_path)
    print("slim ->", slim_path, slim_path.stat().st_size)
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
