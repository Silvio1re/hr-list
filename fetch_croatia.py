#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Geil.to M3U Generator - Kodi-style headeri, region=AT, lokalni filter
Debug ispis grupa za dijagnostiku.
"""

import requests
import sys
import re
import time
import xml.etree.ElementTree as ET
from difflib import get_close_matches
from urllib.parse import quote

WORKER_BASE = "https://hr-list.hallgrunt.workers.dev"
PROXY_PATH = "/manifest.m3u8"

OUTPUT_FILE = "vavoo_croatia.m3u"
EPG_URL = "https://iptv-epg.org/files/epg-hr.xml"

REGION = "AT"
LANGUAGE = "de"
SORT = "trending"

# Keywords za hrvatsku grupu (HR, EN, DE varijante)
TARGET_GROUP_KEYWORDS = ["croatia", "hrvatska", "kroatien", "croatian", "hrvatsk"]

OUTPUT_GROUP_NAME = "CROATIA"

GEIL_CATALOG_URL = "https://geil.to/live/catalog/live/channels.json"

# === 1:1 HEADERI IZ KODI SKRIPTE ===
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

# -----------------------------------

def is_live(item):
    if item.get("type") in ("iptv", "channel", "live"):
        return True
    url = item.get("url", "") or ""
    return "/live/play/" in url or "/play/" in url

def extract_id(item):
    if "id" in item:
        return str(item["id"])
    if "ids" in item and isinstance(item["ids"], dict) and "id" in item["ids"]:
        return str(item["ids"]["id"])
    url = item.get("url", "")
    if "/play/" in url:
        return url.split("/play/")[-1].split("?")[0].split("/")[0]
    return None

def extract_name(item):
    return item.get("name") or item.get("title") or "Unknown"

def extract_group(item):
    g = item.get("group") or item.get("group_name") or ""
    if not g:
        tags = item.get("tags") or []
        g = tags[0] if tags else ""
    return g

def clean_name(name):
    return re.sub(r"\s*\(\d+\)\s*$", "", name).strip()

def is_croatian(item):
    group = extract_group(item).lower()
    if any(kw in group for kw in TARGET_GROUP_KEYWORDS):
        return True
    tags = item.get("tags") or []
    for tag in tags:
        if isinstance(tag, str) and any(kw in tag.lower() for kw in TARGET_GROUP_KEYWORDS):
            return True
    return False

def fetch_page(cursor=None):
    params = {"region": REGION, "language": LANGUAGE, "sort": SORT}
    if cursor:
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

def fetch_all():
    all_items = []
    cursor = None
    page = 1
    while page <= 100:
        print(f"📡 Stranica {page}...", file=sys.stderr)
        items, next_cursor = fetch_page(cursor)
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

def fetch_epg():
    try:
        print("📅 EPG...", file=sys.stderr)
        r = requests.get(EPG_URL, timeout=15)
        r.raise_for_status()
        root = ET.fromstring(r.content)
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
        print(f"❌ EPG: {e}", file=sys.stderr)
        return {}

def get_epg_id(name, epg):
    if not epg or not name:
        return None
    clean = re.sub(r"\s*\(.*?\)\s*", "", name).strip()
    if clean in epg: return epg[clean]
    if clean.lower() in epg: return epg[clean.lower()]
    if len(clean) >= 3:
        m = get_close_matches(clean.lower(), epg.keys(), n=1, cutoff=0.7)
        if m: return epg[m[0]]
    return None

def build_url(cid):
    return f"{WORKER_BASE}{PROXY_PATH}?url={quote(f'https://geil.to/live/play/{cid}', safe='')}"

def main():
    epg = fetch_epg()
    print(f"📡 Katalog (region={REGION}, language={LANGUAGE})...", file=sys.stderr)
    all_items = fetch_all()

    if not all_items:
        print("❌ Nema itema.", file=sys.stderr)
        sys.exit(1)

    # Debug: koje grupe postoje
    groups_count = {}
    for item in all_items:
        if is_live(item):
            g = extract_group(item) or "NO_GROUP"
            groups_count[g] = groups_count.get(g, 0) + 1

    print(f"\n🔍 Top 15 grupa:", file=sys.stderr)
    for g, c in sorted(groups_count.items(), key=lambda x: -x[1])[:15]:
        print(f"   {g}: {c}", file=sys.stderr)

    # Lokalno filtriraj Croatian
    croatian = []
    for item in all_items:
        if not is_live(item):
            continue
        if not is_croatian(item):
            continue
        cid = extract_id(item)
        if cid:
            croatian.append({"id": cid, "name": clean_name(extract_name(item))})

    # Dedup
    seen = set()
    unique = [c for c in croatian if not (c["id"] in seen or seen.add(c["id"]))]
    unique.sort(key=lambda x: x["name"].lower())

    print(f"\n✅ Croatia kanala: {len(unique)}", file=sys.stderr)

    if not unique:
        print("❌ Nema Croatia kanala — provjeri Top 15 grupa gore.", file=sys.stderr)
        sys.exit(1)

    # M3U
    lines = [f'#EXTM3U url-tvg="{EPG_URL}" x-tvg-url="{EPG_URL}"']
    for ch in unique:
        epg_id = get_epg_id(ch["name"], epg) or ""
        tvg_id = f"{ch['name']}.hr"
        tvg_id_attr = f' tvg-id="{tvg_id or epg_id}"' if (tvg_id or epg_id) else ' tvg-id=""'
        lines.append(f'#EXTINF:-1{tvg_id_attr} tvg-name="{ch["name"]}" group-title="{OUTPUT_GROUP_NAME}",{ch["name"]}')
        lines.append(build_url(ch["id"]))

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"\n🎉 {len(unique)} kanala → {OUTPUT_FILE}", file=sys.stderr)

if __name__ == "__main__":
    main()
