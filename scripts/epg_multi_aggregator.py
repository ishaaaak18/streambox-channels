#!/usr/bin/env python3
"""
StreamBox Multi-Source EPG Aggregator v2
=========================================
Aggregates, merges, deduplicates, prunes and compresses electronic program
guides (XMLTV) from multiple public epgshare01 feeds into ONE combined file
that the StreamBox app reads as its first global EPG source:

    docs/epg/streambox-epg.xml.gz
    docs/epg/streambox-epg-index.json

Design rules (v2):
- Streaming everywhere: each feed is downloaded to a temp file and parsed
  with ElementTree.iterparse + element clearing. No full DOM of any feed is
  ever held in memory, and programmes are spooled to a temp file on disk
  before final assembly.
- Failures are isolated per source (3 attempts, backoff), but the run FAILS
  LOUD (exit non-zero, previous output files untouched) when:
    * total programmes < 50,000, or
    * total channels   <    500, or
    * more than half of the sources failed.
- Output is written to temp files in the target directory and atomically
  renamed, so a failed or interrupted run never leaves a broken file.
- Programmes are pruned to [yesterday 00:00 UTC, +4 days from today 00:00 UTC]
  and descriptions longer than 500 chars are truncated, to keep the file
  small enough for phones to download and parse.

Sources: the 7 feeds verified working in v1, plus the two Arab-region feeds
verified on 2026-12-07 as replacements for the dead SA1 (HTTP 404):
    AE1 - Arab / MBC / OSN / Rotana / Abu Dhabi & Dubai Sports
    SA2 - Saudi / Asharq / MBC Masr / MBC Action
(EG1, AE2 and all other region codes tested the same day returned 404.)

Movie-channel expansion verified 2026-12-10: 27 additional country feeds
(ES, PT, NL, GR, HR, BG, HU, SE, DK, SK, RO, AL, BA, MX, BR, AR, AU, NZ,
IN, ZA, IL, MY, SG, TH, PH, KR, HK), each checked live as valid gz XMLTV
with named movie channels (e.g. Sky Cinema, HBO/Cinemax, FilmBox, AMC,
Foxtel Movies, Telecine, Zee Cinema). Oversized or heavily duplicative
feeds (BE2, PL1, CH1, CZ1, RS1, CA2, UA1) were deliberately left out of
the combined file; the app can still use some of them as direct fallbacks.
No working EG/MA/DZ/TN/LB/JO/IQ/KW/QA/OM/BH/PK ripper feed was found.
"""

import gzip
import json
import os
import re
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

SOURCES = [
    {"name": "HBO & Cinemax Network (epgshare01)", "code": "US2",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_US2.xml.gz", "category": "hbo_cinema"},
    {"name": "Sky Italia Complete (epgshare01)", "code": "IT1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_IT1.xml.gz", "category": "sky_italia"},
    {"name": "Sky Deutschland Complete (epgshare01)", "code": "DE1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_DE1.xml.gz", "category": "sky_deutschland"},
    {"name": "Sky UK & Sports (epgshare01)", "code": "UK1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_UK1.xml.gz", "category": "sky_uk"},
    {"name": "beIN Sports & Entertainment (epgshare01)", "code": "BEIN1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_BEIN1.xml.gz", "category": "sports"},
    {"name": "French & Canal+ (epgshare01)", "code": "FR1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_FR1.xml.gz", "category": "french"},
    {"name": "Turkish Channels (epgshare01)", "code": "TR1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_TR1.xml.gz", "category": "turkish"},
    # Arab-region replacements for the dead SA1 feed (verified 2026-12-07).
    {"name": "Arab, MBC, OSN, Rotana, Abu Dhabi & Dubai Sports (epgshare01)", "code": "AE1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_AE1.xml.gz", "category": "arab_ae"},
    {"name": "Saudi, Asharq, MBC Masr & Action (epgshare01)", "code": "SA2",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_SA2.xml.gz", "category": "arab_sa"},
    # Global movie-channel expansion (verified live 2026-12-10).
    {"name": "Spain Movies & General (epgshare01)", "code": "ES1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_ES1.xml.gz", "movie_only": True, "category": "movies_es1"},
    {"name": "Portugal Movies & General (epgshare01)", "code": "PT1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_PT1.xml.gz", "movie_only": True, "category": "movies_pt1"},
    {"name": "Netherlands Movies & General (epgshare01)", "code": "NL1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_NL1.xml.gz", "movie_only": True, "category": "movies_nl1"},
    {"name": "Greece Movies & General (epgshare01)", "code": "GR1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_GR1.xml.gz", "movie_only": True, "category": "movies_gr1"},
    {"name": "Croatia Movies & General (epgshare01)", "code": "HR1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_HR1.xml.gz", "movie_only": True, "category": "movies_hr1"},
    {"name": "Bulgaria Movies & General (epgshare01)", "code": "BG1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_BG1.xml.gz", "movie_only": True, "category": "movies_bg1"},
    {"name": "Hungary Movies & General (epgshare01)", "code": "HU1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_HU1.xml.gz", "movie_only": True, "category": "movies_hu1"},
    {"name": "Sweden Movies & General (epgshare01)", "code": "SE1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_SE1.xml.gz", "movie_only": True, "category": "movies_se1"},
    {"name": "Denmark Movies & General (epgshare01)", "code": "DK1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_DK1.xml.gz", "movie_only": True, "category": "movies_dk1"},
    {"name": "Slovakia Movies & General (epgshare01)", "code": "SK1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_SK1.xml.gz", "movie_only": True, "category": "movies_sk1"},
    {"name": "Romania Movies & General (epgshare01)", "code": "RO1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_RO1.xml.gz", "movie_only": True, "category": "movies_ro1"},
    {"name": "Albania Movies & General (epgshare01)", "code": "AL1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_AL1.xml.gz", "movie_only": True, "category": "movies_al1"},
    {"name": "Bosnia Movies & General (epgshare01)", "code": "BA1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_BA1.xml.gz", "movie_only": True, "category": "movies_ba1"},
    {"name": "Mexico Movies & General (epgshare01)", "code": "MX1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_MX1.xml.gz", "movie_only": True, "category": "movies_mx1"},
    {"name": "Brazil Movies & General (epgshare01)", "code": "BR2",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_BR2.xml.gz", "movie_only": True, "category": "movies_br2"},
    {"name": "Argentina Movies & General (epgshare01)", "code": "AR1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_AR1.xml.gz", "movie_only": True, "category": "movies_ar1"},
    {"name": "Australia Movies & General (epgshare01)", "code": "AU1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_AU1.xml.gz", "movie_only": True, "category": "movies_au1"},
    {"name": "New Zealand Movies & General (epgshare01)", "code": "NZ1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_NZ1.xml.gz", "movie_only": True, "category": "movies_nz1"},
    {"name": "India Movies & General (epgshare01)", "code": "IN1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_IN1.xml.gz", "movie_only": True, "category": "movies_in1"},
    {"name": "South Africa Movies & General (epgshare01)", "code": "ZA1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_ZA1.xml.gz", "movie_only": True, "category": "movies_za1"},
    {"name": "Israel Movies & General (epgshare01)", "code": "IL1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_IL1.xml.gz", "movie_only": True, "category": "movies_il1"},
    {"name": "Malaysia Movies & General (epgshare01)", "code": "MY1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_MY1.xml.gz", "movie_only": True, "category": "movies_my1"},
    {"name": "Singapore Movies & General (epgshare01)", "code": "SG1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_SG1.xml.gz", "movie_only": True, "category": "movies_sg1"},
    {"name": "Thailand Movies & General (epgshare01)", "code": "TH1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_TH1.xml.gz", "movie_only": True, "category": "movies_th1"},
    {"name": "Philippines Movies & General (epgshare01)", "code": "PH2",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_PH2.xml.gz", "movie_only": True, "category": "movies_ph2"},
    {"name": "South Korea Movies & General (epgshare01)", "code": "KR1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_KR1.xml.gz", "movie_only": True, "category": "movies_kr1"},
    {"name": "Hong Kong Movies & General (epgshare01)", "code": "HK1",
     "url": "https://epgshare01.online/epgshare01/epg_ripper_HK1.xml.gz", "movie_only": True, "category": "movies_hk1"},
]

ARAB_CATEGORIES = {"arab_ae", "arab_sa", "sports"}  # sports = beIN (Arabic-language sports network)

# Expansion sources are country-wide feeds; only their movie channels are
# merged, otherwise the combined file balloons past what phones should
# download/parse (measured 50 MB gz unfiltered vs ~1.4 MB for the old file).
MOVIE_CHANNEL_RE = re.compile(
    r"movie|cinema|cinemax|film|hbo|canal\+|ciné|cine|amc|tcm|paramount|"
    r"warner|universal|sony|zee|b4u|telecine|filmbox|star movies|fox movies|"
    r"anime|animax|crunchyroll|cartoon|boomerang|disney|nickelodeon|spacetoon|kids",
    re.IGNORECASE,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUTPUT_DIR = os.path.join(REPO_ROOT, "docs", "epg")
GZ_NAME = "streambox-epg.xml.gz"
INDEX_NAME = "streambox-epg-index.json"

MIN_PROGRAMMES = 50_000
MIN_CHANNELS = 500
MAX_DESC_CHARS = 500
DOWNLOAD_TIMEOUT = 60          # seconds per attempt
RETRY_BACKOFFS = (2, 5, 10)    # seconds between attempts (3 attempts total)

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) StreamBox/2.4 Aggregator"


def log(msg):
    print(f"[Aggregator] {msg}", flush=True)


def parse_xmltv_time(value):
    """'20261207120000 +0000' -> aware datetime (UTC assumed when tz missing)."""
    if not value:
        return None
    value = value.strip()
    try:
        wall = datetime.strptime(value[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None
    tz = value[15:].strip() if len(value) > 15 else ""
    if len(tz) == 5 and tz[0] in "+-":
        try:
            sign = 1 if tz[0] == "+" else -1
            offset = sign * timedelta(hours=int(tz[1:3]), minutes=int(tz[3:5]))
            return wall.replace(tzinfo=timezone(offset)).astimezone(timezone.utc)
        except ValueError:
            pass
    return wall.replace(tzinfo=timezone.utc)


def download_feed(url, dest_path):
    """Download (and gunzip) one feed to dest_path. 3 attempts with backoff."""
    last_err = None
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp, \
                    open(dest_path, "wb") as out:
                magic = resp.read(2)
                if magic == b"\x1f\x8b":
                    import io
                    gz = gzip.GzipFile(fileobj=io.BytesIO(magic + resp.read()))
                    while True:
                        chunk = gz.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                else:
                    out.write(magic)
                    while True:
                        chunk = resp.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
            return True
        except Exception as e:  # isolated per source by design
            last_err = e
            log(f"download attempt {attempt}/3 failed for {url}: {e}")
            if attempt < 3:
                time.sleep(RETRY_BACKOFFS[attempt - 1])
    log(f"giving up on {url}: {last_err}")
    return False


def main():
    now = datetime.now(timezone.utc)
    today0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    window_start = today0 - timedelta(days=1)
    window_end = today0 + timedelta(days=4)
    log(f"programme window: {window_start.isoformat()} .. {window_end.isoformat()}")

    channels = {}          # id -> (serialized_xml_bytes, name, category, has_arabic_name)
    seen_programmes = set()
    total_programmes = 0
    arab_programmes = 0
    failed_sources = []

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    workdir = tempfile.mkdtemp(prefix="epg_agg_")
    spool_path = os.path.join(workdir, "programmes.xmlpart")
    spool = open(spool_path, "wb")

    try:
        for src in SOURCES:
            feed_path = os.path.join(workdir, f"feed_{src['code']}.xml")
            if not download_feed(src["url"], feed_path):
                failed_sources.append(src["code"])
                continue

            src_channels = 0
            src_programmes = 0
            movie_only = src.get("movie_only", False)
            allowed_ids = set()
            id_map = {}  # معرف المصدر الأصلي -> المعرف النهائي الفريد
            def final_id(ch_id):
                # نفس المعرف من مصدر آخر = جدول دولة أخرى: لا دمج بالاسم/المعرف،
                # بل معرف مستقل بلاحقة المصدر حتى لا تتداخل الأحداث الجارية كذباً.
                if ch_id not in id_map:
                    if ch_id in channels:
                        cand = f"{ch_id}@{src['code']}"
                        n = 2
                        while cand in channels:
                            cand = f"{ch_id}@{src['code']}{n}"; n += 1
                        id_map[ch_id] = cand
                    else:
                        id_map[ch_id] = ch_id
                return id_map[ch_id]
            try:
                # Pass 1: channels
                for _event, elem in ET.iterparse(feed_path, events=("end",)):
                    if elem.tag == "channel":
                        ch_id = elem.get("id")
                        if ch_id:
                            name_el = elem.find("display-name")
                            name = (name_el.text or ch_id) if name_el is not None else ch_id
                            if movie_only and not MOVIE_CHANNEL_RE.search(name):
                                elem.clear()
                                continue
                            allowed_ids.add(ch_id)
                        if ch_id:
                            fid = final_id(ch_id)
                            if fid not in channels:
                                has_ar = any("\u0600" <= c <= "\u06ff" for c in name)
                                elem.set("id", fid)
                                channels[fid] = (ET.tostring(elem, encoding="utf-8"),
                                                   name, src["category"], has_ar)
                                src_channels += 1
                        elem.clear()
                    elif elem.tag == "programme":
                        elem.clear()
                # Pass 2: programmes (pruned, deduped, desc truncated), spooled to disk
                for _event, elem in ET.iterparse(feed_path, events=("end",)):
                    if elem.tag == "channel":
                        elem.clear()
                        continue
                    if elem.tag != "programme":
                        continue
                    if movie_only and elem.get("channel") not in allowed_ids:
                        elem.clear()
                        continue
                    start = parse_xmltv_time(elem.get("start"))
                    stop = parse_xmltv_time(elem.get("stop"))
                    if start is None or stop is None or stop <= start or stop <= window_start or start >= window_end:
                        elem.clear()
                        continue
                    elem.set("channel", final_id(elem.get("channel")))
                    title_el = elem.find("title")
                    title = (title_el.text or "") if title_el is not None else ""
                    key = (elem.get("channel"), elem.get("start"), elem.get("stop"), title)
                    if key in seen_programmes:
                        elem.clear()
                        continue
                    seen_programmes.add(key)
                    desc_el = elem.find("desc")
                    if desc_el is not None and desc_el.text and len(desc_el.text) > MAX_DESC_CHARS:
                        desc_el.text = desc_el.text[:MAX_DESC_CHARS].rstrip() + "…"
                    spool.write(ET.tostring(elem, encoding="utf-8"))
                    src_programmes += 1
                    if channels.get(elem.get("channel"), (None, None, src["category"], False))[2] in ARAB_CATEGORIES:
                        arab_programmes += 1
                    elem.clear()
            except ET.ParseError as e:
                log(f"source {src['code']} parse error: {e}")
                failed_sources.append(src["code"])
                continue
            finally:
                try:
                    os.remove(feed_path)
                except OSError:
                    pass
            total_programmes += src_programmes
            log(f"source {src['code']}: +{src_channels} channels, +{src_programmes} programmes "
                f"(running totals: {len(channels)} ch, {total_programmes} pr)")
    finally:
        spool.close()

    log(f"failed sources: {failed_sources or 'none'}")
    log(f"totals: {len(channels)} channels, {total_programmes} programmes, "
        f"{arab_programmes} programmes on Arab-region feeds")

    # ---- Fail loud: never overwrite a good file with a bad run ----
    problems = []
    if total_programmes < MIN_PROGRAMMES:
        problems.append(f"programmes {total_programmes} < {MIN_PROGRAMMES}")
    if len(channels) < MIN_CHANNELS:
        problems.append(f"channels {len(channels)} < {MIN_CHANNELS}")
    if len(failed_sources) * 2 > len(SOURCES):
        problems.append(f"{len(failed_sources)}/{len(SOURCES)} sources failed (>half)")
    if problems:
        log("ABORTING, previous output kept untouched: " + "; ".join(problems))
        return 1

    arab_channels = sum(1 for v in channels.values() if v[3])
    arab_by_region = sum(1 for v in channels.values() if v[2] in ARAB_CATEGORIES)

    # ---- Assemble final XMLTV: header + channels + spooled programmes ----
    tmp_gz = os.path.join(OUTPUT_DIR, GZ_NAME + ".tmp")
    with gzip.open(tmp_gz, "wb", compresslevel=6) as gz:
        gz.write(b'<?xml version="1.0" encoding="UTF-8"?>\n')
        gz.write(b'<tv generator-info-name="StreamBox Multi-Source Aggregator v2" '
                 b'source-info-url="https://github.com/ishaaaak18/streambox-channels">\n')
        for xml_bytes, _name, _cat, _ar in channels.values():
            gz.write(xml_bytes + b"\n")
        with open(spool_path, "rb") as spool_in:
            while True:
                chunk = spool_in.read(1 << 20)
                if not chunk:
                    break
                gz.write(chunk)
        gz.write(b"\n</tv>\n")
    os.replace(tmp_gz, os.path.join(OUTPUT_DIR, GZ_NAME))

    index = {
        "generated_at": now.isoformat(),
        "total_channels": len(channels),
        "total_programmes": total_programmes,
        "channels": {
            ch_id: {"name": name, "category": cat,
                    "source": ch_id.rsplit("@", 1)[1] if "@" in ch_id else ""}
            for ch_id, (_xml, name, cat, _ar) in channels.items()
        },
        "_v2_stats": {
            "sources_ok": len(SOURCES) - len(failed_sources),
            "sources_failed": failed_sources,
            "arab_region_channels": arab_by_region,
            "arabic_named_channels": arab_channels,
            "arab_region_programmes": arab_programmes,
        },
    }
    tmp_index = os.path.join(OUTPUT_DIR, INDEX_NAME + ".tmp")
    with open(tmp_index, "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    os.replace(tmp_index, os.path.join(OUTPUT_DIR, INDEX_NAME))

    gz_size = os.path.getsize(os.path.join(OUTPUT_DIR, GZ_NAME))
    log(f"DONE: {len(channels)} channels, {total_programmes} programmes, "
        f"gz={gz_size/1024:.0f} KB, arab-region channels={arab_by_region}, "
        f"arabic-named channels={arab_channels}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
