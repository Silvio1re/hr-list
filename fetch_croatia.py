#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Geil.to M3U Generator v4.0 - m3u_plus format, grupirano po zemljama
- Detekcija zemlje po: badge (HR/SRB/BIH), suffix (6)/(7), ključne riječi
- group-title: HRVATSKA, SRBIJA, BOSNA, CRNA GORA, SLOVENIJA, OSTALO
"""

import requests
import sys
import re
import time
import xml.etree.ElementTree as ET
from difflib import get_close_matches
from urllib.parse import quote

# ---------- KONFIGURACIJA ----------
WORKER_BASE = "https://hr-list.hallgrunt.workers.dev"
PROXY_PATH = "/manifest.m3u8"

OUTPUT_FILE = "vavoo_croatia.m3u"
EPG_URL = "https://iptv-epg.org/files/epg-hr.xml"

REGION = "AT"
LANGUAGE = "de"
SORT = "trending"

GEIL_CATALOG_URL = "https://geil.to/live/catalog/live/channels.json"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Linux; Android 14; SM-G998B Build/UP1A.231005.007; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/156.0.8078.47 Mobile Safari/537.36",
    "Accept": "application/json",
    "Accept-Encoding": "gzip, deflate",
    "Accept-Language": "de-AT,de;q=0.9,en-US;q=0.8,en;q=0.7",
    "X-Requested-With": "net.vypn.app",
    "Connection": "keep-alive",
}

session = requests.Session()
session.headers.update(HEADERS)

# ---------- MAPIRANJE ZEMALJA ----------

# Suffix (N) iz imena kanala → zemlja
SUFFIX_COUNTRY = {
    "6": "HRVATSKA",
    "7": "SRBIJA",
    # (1) izgleda kao "premium/HD" grupa — tretiramo kao OSTALO, otkrit ćemo dalje
}

# Badge u imenu (npr. "ARENA SPORT 1 HR", "RTS 1 SRB")
BADGE_PATTERNS = [
    (r"\b(HR|CRO|CROATIA)\b", "HRVATSKA"),
    (r"\b(SRB|SRBIJA|SERBIA)\b", "SRBIJA"),
    (r"\b(BIH|BOSNA|BOSNIA)\b", "BOSNA"),
    (r"\b(MNE|MONTENEGRO|CRNA GORA|CG)\b", "CRNA GORA"),
    (r"\b(SLO|SLOVENIJA|SLOVENIA)\b", "SLOVENIJA"),
]

# Ključne riječi u imenu kanala → zemlja (fallback)
KEYWORD_HINTS = {
    "HRVATSKA": [
        "hrt", "nova tv", "nova family", "nova cinema", "nova world",
        "rtl", "rtl2", "rtl kockica", "rtl crime", "rtl passion",
        "rtl adria", "rtl croatia", "doma", "cmc", "laudato",
        "jadran", "otv", "sb tv", "klasik", "mreza zagreb",
        "plava vinkovacka", "slavonska", "osjecka", "libertas",
        "kreator", "klape", "jugoton", "hajduk", "sport klub",
        "max sport", "aurora", "posavina",
    ],
    "SRBIJA": [
        "rts", "pink", "grand", "happy", "prva", "b92", "studio b",
        "kopernikus", "kurir", "nova s", "arena sport srb",
    ],
    "BOSNA": [
        "bhrt", "ftv", "hayat", "hayatovci", "face", "nova bh",
        "tv1", "atv", "bn tv", "oslobodenje", "dani",
    ],
    "CRNA GORA": [
        "rtcg", "vijesti", "prva cg",
    ],
}

# Grupa (puni string, npr. "Balkans ➾ Croatia ➾ HD") → zemlja
GROUP_HINTS = {
    "HRVATSKA": ["croat", "hrvat", "hrvatska"],
    "SRBIJA": ["serb", "srbij", "srbija"],
    "BOSNA": ["bosn", "bosna", "bih"],
    "CRNA GORA": ["monteneg", "crna gora", "crna_gora"],
}

# Redoslijed grupa u outputu
GROUP_ORDER = ["HRVATSKA", "SRBIJA", "BOSNA", "CRNA GORA", "SLOVENIJA", "OSTALO"]

# -----------------------------------

def extract_channel_id(item):
    if "id" in item:
        return str(item["id"])
    if "ids" in item and isinstance(item["ids"], dict) and "id" in item["ids"]:
        return str(item["ids"]["id"])
    url = item.get("url", "")
    if "/play/" in url:
        return url.split("/play/")[-1].split("?")[0].split("/")[0]
    return None

def extract_channel_name(item):
    return item.get("name") or item.get("title") or "Unknown"

def extract_full_group(item):
    g = item.get("group") or item.get("group_name") or ""
    if not g:
        tags = item.get("tags") or []
        g = tags[0] if tags else ""
    return g

def is_live_channel(item):
    if item.get("type") in ("iptv", "channel", "live"):
        return True
    url = item.get("url", "") or ""
    return "/live/play/" in url or "/play/" in url

def clean_display_name(name):
    """Ukloni (6), (7), (1) suffix iz prikaznog imena."""
    return re.sub(r"\s*\(\d+\)\s*$", "", name).strip()

def detect_country(name, full_group):
    """Vrati HRVATSKA / SRBIJA / BOSNA / CRNA GORA / SLOVENIJA / OSTALO."""
    name_upper = name.upper()

    # 1. Badge u imenu (najspecifičniji signal)
    for pattern, country in BADGE_PATTERNS:
        if re.search(pattern, name_upper):
            return country

    # 2. Suffix (N) u imenu
    m = re.search(r"\((\d+)\)\s*$", name)
    if m and m.group(1) in SUFFIX_COUNTRY:
        return SUFFIX_COUNTRY[m.group(1)]

    # 3. Puni group string (može biti "Balkans ➾ Croatia ➾ HD")
    group_lower = full_group.lower()
    for country, hints in GROUP_HINTS.items():
        if any(h in group_lower for h in hints):
            return country

    # 4. Ključne riječi u imenu
    name_lower = name.lower()
    for country, keywords in KEYWORD_HINTS.items():
        if any(kw in name_lower for kw in keywords):
            return country

    return "OSTALO"

def fetch_catalog_page(cursor=None):
    params = {"region": REGION, "language": LANGUAGE, "sort": SORT}
    if cursor is not None:
        params["cursor"] = cursor
    try:
        r = session.get(GEIL_CATALOG_URL, params=params, timeout=30)
        if r.status_code != 200:
            print(f"   ⚠️ HTTP {r.status_code}", file=sys.stderr)
            return [], None
        data = r.json()
        return data.get("items") or [], data.get("nextCursor")
    except Exception as e:
        print(f"   ⚠️ Greška: {e}", file=sys.stderr)
        return [], None

def fetch_all_channels():
    all_items = []
    cursor = None
    page = 1
    while page <= 100:
        print(f"📡 Stranica {page}...", file=sys.stderr)
        items, next_cursor = fetch_catalog_page(cursor)
        if not items:
            break
        all_items.extend(items)
        print(f"   → {len(items)} (ukupno {len(all_items)})", file=sys.stderr)
        if not next_cursor:
            break
        cursor = next_cursor
        page += 1
        time.sleep(0.3)
    return all_items

def fetch_epg_data():
    try:
        print("📅 Dohvaćam EPG...", file=sys.stderr)
        resp = requests.get(EPG_URL, timeout=15)
        resp.raise_for_status()
        root = ET.fromstring(resp.content)
        epg = {}
        for ch in root.findall("channel"):
            cid = ch.get("id")
            dn = ch.find("display-name")
            if cid and dn is not None and dn.text:
                name = dn.text.strip()
                epg[name] = cid
                epg[name.lower()] = cid
        print(f"✅ {len(epg)} EPG mapiranja.", file=sys.stderr)
        return epg
    except Exception as e:
        print(f"❌ EPG greška: {e}", file=sys.stderr)
        return {}

def get_epg_id(channel_name, epg_data):
    if not epg_data or not channel_name:
        return None
    clean = re.sub(r"\s*\(.*?\)\s*", "", channel_name).strip()
    if clean in epg_data: return epg_data[clean]
    if clean.lower() in epg_data: return epg_data[clean.lower()]
    if len(clean) >= 3:
        matches = get_close_matches(clean.lower(), epg_data.keys(), n=1, cutoff=0.7)
        if matches: return epg_data[matches[0]]
    return None

def build_proxy_url(channel_id):
    play_url = f"https://geil.to/live/play/{channel_id}"
    return f"{WORKER_BASE}{PROXY_PATH}?url={quote(play_url, safe='')}"

def main():
    epg_data = fetch_epg_data()

    print(f"📡 Dohvaćam katalog (region={REGION}, language={LANGUAGE})...", file=sys.stderr)
    all_items = fetch_all_channels()

    if not all_items:
        print("❌ Nema itema.", file=sys.stderr)
        sys.exit(1)

    print(f"\n✅ Ukupno: {len(all_items)} itema", file=sys.stderr)

    # Obradi svaki kanal, detektiraj zemlju
    channels_by_country = {c: [] for c in GROUP_ORDER}
    stats = {}

    for item in all_items:
        if not is_live_channel(item):
            continue
        cid = extract_channel_id(item)
        if not cid:
            continue

        name = extract_channel_name(item)
        full_group = extract_full_group(item)
        country = detect_country(name, full_group)

        clean_name = clean_display_name(name)
        channels_by_country[country].append({
            "id": cid,
            "name": clean_name,
            "full_name": name,
            "country": country,
            "group": full_group,
        })
        stats[country] = stats.get(country, 0) + 1

    # Deduplikacija po ID-u unutar svake zemlje
    for country in channels_by_country:
        seen = set()
        unique = []
        for ch in channels_by_country[country]:
            if ch["id"] not in seen:
                seen.add(ch["id"])
                unique.append(ch)
        channels_by_country[country] = unique

    # Debug ispis
    print(f"\n🔍 Detektirano po zemljama:", file=sys.stderr)
    total = 0
    for country in GROUP_ORDER:
        count = len(channels_by_country[country])
        total += count
        if count > 0:
            print(f"   {country}: {count}", file=sys.stderr)

    if total == 0:
        print("❌ Nema kanala.", file=sys.stderr)
        sys.exit(1)

    # === M3U_PLUS GENERIRANJE ===
    lines = [f'#EXTM3U url-tvg="{EPG_URL}" x-tvg-url="{EPG_URL}"']

    for country in GROUP_ORDER:
        chans = channels_by_country[country]
        if not chans:
            continue
        # Sortiraj po imenu unutar zemlje
        chans.sort(key=lambda x: x["name"].lower())

        for ch in chans:
            final_url = build_proxy_url(ch["id"])
            epg_id = get_epg_id(ch["name"], epg_data) or ""
            tvg_id = f"{ch['name']}.hr"

            tvg_id_attr = f' tvg-id="{tvg_id or epg_id}"' if (tvg_id or epg_id) else ' tvg-id=""'
            lines.append(
                f'#EXTINF:-1{tvg_id_attr} tvg-name="{ch["name"]}" group-title="{country}",{ch["name"]}'
            )
            lines.append(final_url)

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"\n🎉 Gotovo! {total} kanala → {OUTPUT_FILE}", file=sys.stderr)
    print(f"   Grupe: {', '.join(c for c in GROUP_ORDER if channels_by_country[c])}", file=sys.stderr)

if __name__ == "__main__":
    main()
