#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Geil.to M3U Generator - finalna verzija
region=US, MediaHubMX/2 headeri, filter[group]=Croatia
Output: jedna grupa CROATIA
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

REGION = "US"
LANGUAGE = "en"
SORT = "trending"

TARGET_GROUPS = ["Croatia"]
FALLBACK_GROUPS = ["Balkans"]

OUTPUT_GROUP_NAME = "CROATIA"

GEIL_CATALOG_URL = "https://geil.to/live/catalog/live/channels.json"

HEADERS = {
    "User-Agent": "MediaHubMX/2",
    "Accept": "*/*",
    "Accept-Language": "en",
    "Accept-Encoding": "gzip, deflate",
    "Referer": "https://geil.to/",
    "Origin": "https://geil.to",
}

session = requests.Session()
session.headers.update(HEADERS)

# -----------------------------------

def fetch_channels_for_group(group):
    params = {
        "region": REGION,
        "language": LANGUAGE,
        "sort": SORT,
        "filter[group]": group,
    }
    try:
        r = session.get(GEIL_CATALOG_URL, params=params, timeout=30)
        if r.status_code != 200:
            print(f"   ⚠️ HTTP {r.status_code} za grupu '{group}'", file=sys.stderr)
            return []
        data = r.json()
        if isinstance(data, dict):
            return data.get("items") or data.get("channels") or []
        elif isinstance(data, list):
            return data
        return []
    except Exception as e:
        print(f"   ⚠️ Greška za grupu '{group}': {e}", file=sys.stderr)
        return []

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
    return item.get("name") or item.get("title") or item.get("channel_name") or "Unknown"

def clean_display_name(name):
    return re.sub(r"\s*\(\d+\)\s*$", "", name).strip()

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

    all_channels = []
    used_group = None

    for group in TARGET_GROUPS:
        print(f"📡 Dohvaćam grupu: {group} (region={REGION})...", file=sys.stderr)
        items = fetch_channels_for_group(group)
        if items:
            print(f"   ✅ {len(items)} kanala u grupi '{group}'", file=sys.stderr)
            for item in items:
                cid = extract_channel_id(item)
                if cid:
                    all_channels.append({
                        "id": cid,
                        "name": clean_display_name(extract_channel_name(item)),
                    })
            used_group = group
            break
        else:
            print(f"   ⚠️ Nema kanala za '{group}'", file=sys.stderr)
        time.sleep(0.3)

    if not all_channels:
        for group in FALLBACK_GROUPS:
            print(f"📡 Fallback: {group}...", file=sys.stderr)
            items = fetch_channels_for_group(group)
            if items:
                print(f"   ✅ {len(items)} kanala u grupi '{group}'", file=sys.stderr)
                for item in items:
                    cid = extract_channel_id(item)
                    if cid:
                        all_channels.append({
                            "id": cid,
                            "name": clean_display_name(extract_channel_name(item)),
                        })
                used_group = group
                break
            time.sleep(0.3)

    if not all_channels:
        print("❌ Nema kanala.", file=sys.stderr)
        sys.exit(1)

    seen = set()
    unique = [c for c in all_channels if not (c["id"] in seen or seen.add(c["id"]))]
    unique.sort(key=lambda x: x["name"].lower())

    print(f"\n✅ Ukupno: {len(unique)} kanala (grupa: {used_group})", file=sys.stderr)

    lines = [f'#EXTM3U url-tvg="{EPG_URL}" x-tvg-url="{EPG_URL}"']
    for ch in unique:
        final_url = build_proxy_url(ch["id"])
        epg_id = get_epg_id(ch["name"], epg_data) or ""
        tvg_id = f"{ch['name']}.hr"
        tvg_id_attr = f' tvg-id="{tvg_id or epg_id}"' if (tvg_id or epg_id) else ' tvg-id=""'
        lines.append(f'#EXTINF:-1{tvg_id_attr} tvg-name="{ch["name"]}" group-title="{OUTPUT_GROUP_NAME}",{ch["name"]}')
        lines.append(final_url)

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"\n🎉 Gotovo! {len(unique)} kanala → {OUTPUT_FILE}", file=sys.stderr)

if __name__ == "__main__":
    main()
