#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Balkan M3U Generator (Geil + Oha + Vavoo kroz Cloudflare Worker)
Generiše jednu balkan.m3u listu.
"""
import os
import sys
import re
import time
import xml.etree.ElementTree as ET
from difflib import get_close_matches
from pathlib import Path
from urllib.parse import quote
import requests

try:
    from dotenv import load_dotenv
    _env_file = Path(__file__).parent / '.env'
    if _env_file.exists():
        load_dotenv(_env_file)
        print(f"✅ Učitan .env iz {_env_file}", file=sys.stderr)
    else:
        print(f"⚠️ .env nije pronađen. Kreiraj ga s WORKER_BASE=...", file=sys.stderr)
except ImportError:
    print("⚠️ python-dotenv nije instaliran (pip install python-dotenv)", file=sys.stderr)

WORKER_BASE = os.environ.get('WORKER_BASE', '').strip().rstrip('/')
SECRET_KEY = os.environ.get('SECRET_KEY', '').strip()
PROXY_PATH = os.environ.get('PROXY_PATH', '/manifest.m3u8').strip() or '/manifest.m3u8'
EPG_URL = "https://iptv-epg.org/files/epg-hr.xml"
REGION = "US"
LANGUAGE = "en"
SORT = "trending"
OUTPUT_FILE = Path(__file__).parent / "balkan.m3u"

if not WORKER_BASE:
    print("❌ WORKER_BASE nije postavljen u .env!", file=sys.stderr)
    sys.exit(1)

PROVIDERS = {
    "geil": {
        "catalog": "https://geil.to/live/catalog/live/channels.json",
        "play": "https://geil.to/live/play/",
        "referer": "https://geil.to/",
        "base": "https://geil.to",
        "groups": ["Croatia"],
        "fallback_groups": ["Balkans"],
    },
    "oha": {
        "catalog": "https://oha.to/live/catalog/live/channels.json",
        "play": "https://oha.to/live/play/",
        "referer": "https://oha.to/",
        "base": "https://oha.to",
        "groups": ["Croatia"],
        "fallback_groups": ["Balkans"],
    },
}

def fetch_channels_for_group(provider, group):
    headers = {
        "User-Agent": "MediaHubMX/2",
        "Accept": "*/*",
        "Accept-Language": "en",
        "Referer": provider["referer"],
        "Origin": provider["referer"].rstrip("/"),
    }
    params = {"region": REGION, "language": LANGUAGE, "sort": SORT, "filter[group]": group}
    try:
        r = requests.get(provider["catalog"], headers=headers, params=params, timeout=30)
        if r.status_code != 200:
            print(f"   ⚠️ HTTP {r.status_code} za '{group}'", file=sys.stderr)
            return []
        data = r.json()
        if isinstance(data, dict):
            return data.get("items") or data.get("channels") or []
        if isinstance(data, list):
            return data
        return []
    except Exception as e:
        print(f"   ⚠️ Greška za '{group}': {e}", file=sys.stderr)
        return []

def extract_channel_id(item):
    if "id" in item: return str(item["id"])
    if "ids" in item and isinstance(item["ids"], dict) and "id" in item["ids"]:
        return str(item["ids"]["id"])
    url = item.get("url", "")
    if "/play/" in url:
        return url.split("/play/")[-1].split("?")[0].split("/")[0]
    return None

def extract_channel_name(item):
    return item.get("name") or item.get("title") or item.get("channel_name") or "Unknown"

def extract_tvg_id(item):
    ids = item.get("ids")
    if isinstance(ids, dict):
        tvg = ids.get("tvg")
        if tvg and isinstance(tvg, str): return tvg.strip()
    return None

def extract_logo(item, base_url):
    images = item.get("images")
    if not isinstance(images, dict): return ""
    logo = images.get("logo") or images.get("poster") or ""
    if not logo: return ""
    if logo.startswith("http://") or logo.startswith("https://"): return logo
    if logo.startswith("/"): return base_url.rstrip("/") + logo
    return base_url.rstrip("/") + "/" + logo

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
    if not epg_data or not channel_name: return None
    clean = re.sub(r"\s*\(.*?\)\s*", "", channel_name).strip()
    if clean in epg_data: return epg_data[clean]
    if clean.lower() in epg_data: return epg_data[clean.lower()]
    if len(clean) >= 3:
        matches = get_close_matches(clean.lower(), epg_data.keys(), n=1, cutoff=0.7)
        if matches: return epg_data[matches[0]]
    return None

def resolve_tvg_id(channel_name, api_tvg, epg_data):
    if api_tvg: return api_tvg
    epg = get_epg_id(channel_name, epg_data)
    if epg: return epg
    synth = re.sub(r"[^A-Za-z0-9]", "", channel_name)
    return f"{synth}.hr" if synth else ""

def build_proxy_url(provider, channel_id):
    play_url = f"{provider['play']}{channel_id}"
    base = f"{WORKER_BASE}{PROXY_PATH}?url={quote(play_url, safe='')}"
    if SECRET_KEY:
        base += f"&key={quote(SECRET_KEY, safe='')}"
    return base

def process_provider(provider_name, provider, epg_data):
    target_groups = provider.get("groups", ["Croatia"])
    fallback_groups = provider.get("fallback_groups", ["Balkans"])
    print(f"\n📡 Obrađujem: {provider_name.upper()}", file=sys.stderr)
    all_channels = []
    used_group = None
    for group in target_groups:
        print(f"   Grupa: {group}...", file=sys.stderr)
        items = fetch_channels_for_group(provider, group)
        if items:
            print(f"   ✅ {len(items)} kanala", file=sys.stderr)
            for item in items:
                cid = extract_channel_id(item)
                if cid:
                    all_channels.append({
                        "id": cid,
                        "name": clean_display_name(extract_channel_name(item)),
                        "tvg": extract_tvg_id(item),
                        "logo": extract_logo(item, provider["base"]),
                    })
            used_group = group
            break
        time.sleep(0.3)
    if not all_channels and fallback_groups:
        for group in fallback_groups:
            print(f"   Fallback: {group}...", file=sys.stderr)
            items = fetch_channels_for_group(provider, group)
            if items:
                print(f"   ✅ {len(items)} kanala u fallbacku", file=sys.stderr)
                for item in items:
                    cid = extract_channel_id(item)
                    if cid:
                        all_channels.append({
                            "id": cid,
                            "name": clean_display_name(extract_channel_name(item)),
                            "tvg": extract_tvg_id(item),
                            "logo": extract_logo(item, provider["base"]),
                        })
                used_group = group
                break
            time.sleep(0.3)
    if not all_channels:
        print(f"   ❌ Nema kanala za {provider_name}.", file=sys.stderr)
        return []
    seen = set()
    unique = [c for c in all_channels if not (c["id"] in seen or seen.add(c["id"]))]
    unique.sort(key=lambda x: x["name"].lower())
    print(f"   ✅ Ukupno únicos: {len(unique)}", file=sys.stderr)
    result = []
    group_title = f"BALKAN ({provider_name.upper()})"
    for ch in unique:
        final_url = build_proxy_url(provider, ch["id"])
        tvg_id = resolve_tvg_id(ch["name"], ch["tvg"], epg_data)
        logo_attr = f' tvg-logo="{ch["logo"]}"' if ch["logo"] else ""
        result.append(
            f'#EXTINF:-1 tvg-id="{tvg_id}" tvg-name="{ch["name"]}"'
            f'{logo_attr} group-title="{group_title}",{ch["name"]}'
        )
        result.append(final_url)
    return result

def main():
    print("=" * 50, file=sys.stderr)
    print(f"🔧 Worker: {WORKER_BASE}", file=sys.stderr)
    print("=" * 50, file=sys.stderr)
    epg_data = fetch_epg_data()
    all_lines = ['#EXTM3U url-tvg="{}" x-tvg-url="{}"'.format(EPG_URL, EPG_URL)]
    for pname, pdata in PROVIDERS.items():
        lines = process_provider(pname, pdata, epg_data)
        all_lines.extend(lines)
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(all_lines) + "\n")
    print(f"\n🎉 Gotovo! {OUTPUT_FILE}", file=sys.stderr)

if __name__ == "__main__":
    main()
