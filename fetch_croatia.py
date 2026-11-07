#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Geil.to M3U Generator - v3.1
Usklađeno s Kodi skriptom: region=AT, language=de, mobilni UA, X-Requested-With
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

TARGET_GROUPS = ["Croatia", "Hrvatska", "HR", "CRO", "Croatian"]
FALLBACK_GROUPS = ["Balkans"]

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

# -----------------------------------

def fetch_catalog_page(cursor=None):
    params = {
        "region": REGION,
        "language": LANGUAGE,
        "sort": SORT,
    }
    if cursor is not None:
        params["cursor"] = cursor
    try:
        r = session.get(GEIL_CATALOG_URL, params=params, timeout=30)
        if r.status_code != 200:
            print(f"   ⚠️ HTTP {r.status_code} (cursor={cursor})", file=sys.stderr)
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
            print(f"   → Prazna stranica, gotovo.", file=sys.stderr)
            break

        for item in items:
            if 'group' not in item or not item.get('group'):
                tags = item.get('tags') or []
                item['group'] = tags[0] if tags else ''

        all_items.extend(items)
        print(f"   → {len(items)} kanala (ukupno {len(all_items)})", file=sys.stderr)

        if not next_cursor:
            break
        cursor = next_cursor
        page += 1
        time.sleep(0.3)

    return all_items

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

def extract_channel_group(item):
    return item.get("group") or item.get("group_name") or ""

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

    print(f"📡 Dohvaćam SVE kanale (region={REGION}, language={LANGUAGE})...", file=sys.stderr)
    all_items = fetch_all_channels()

    if not all_items:
        print("❌ Nema kanala.", file=sys.stderr)
        sys.exit(1)

    print(f"\n✅ Ukupno dohvaćeno: {len(all_items)} kanala", file=sys.stderr)

    wanted_groups = set(TARGET_GROUPS + FALLBACK_GROUPS)
    filtered = []
    found_groups = set()

    for item in all_items:
        if item.get("type") != "iptv":
            continue
        group = extract_channel_group(item)
        base_group = group
        for sep in ["➾", "⟾", "->", "→", "»", "›"]:
            if sep in base_group:
                base_group = base_group.split(sep)[0].strip()
                break

        if base_group in wanted_groups or any(t in group for t in TARGET_GROUPS):
            cid = extract_channel_id(item)
            if cid:
                filtered.append({
                    "id": cid,
                    "name": extract_channel_name(item),
                    "group": base_group or group,
                })
                found_groups.add(base_group or group)

    if not filtered:
        print("⚠️ Nema Croatia grupe, uzimam SVE kanale iz kataloga.", file=sys.stderr)
        for item in all_items:
            if item.get("type") == "iptv":
                cid = extract_channel_id(item)
                if cid:
                    filtered.append({
                        "id": cid,
                        "name": extract_channel_name(item),
                        "group": extract_channel_group(item) or "Other",
                    })

    seen = set()
    unique = [c for c in filtered if not (c["id"] in seen or seen.add(c["id"]))]

    print(f"✅ Nakon filtriranja: {len(unique)} kanala", file=sys.stderr)
    print(f"   Grupe: {', '.join(sorted(found_groups))}", file=sys.stderr)

    lines = ["#EXTM3U"]
    for ch in unique:
        final_url = build_proxy_url(ch["id"])
        epg_id = get_epg_id(ch["name"], epg_data) or ""
        tvg_id = f"{ch['name']}.hr"
        tvg_id_attr = f' tvg-id="{tvg_id or epg_id}"' if (tvg_id or epg_id) else ' tvg-id=""'
        lines.append(f'#EXTINF:-1{tvg_id_attr} tvg-name="{ch["name"]}" group-title="{ch["group"]}",{ch["name"]}')
        lines.append(final_url)

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"\n🎉 Gotovo! {len(unique)} kanala → {OUTPUT_FILE}", file=sys.stderr)

if __name__ == "__main__":
    main()
