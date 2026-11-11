#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Multi-Provider M3U Generator (Geil.to + Oha.to)
Generiše odvojene M3U liste za svakog provajdera.

v2.0 popravke:
  - tvg-id iz ids.tvg (API) umjesto sintetiziranog "{name}.hr"
  - tvg-logo iz images.logo (apsolutni URL)
  - EPG XML lookup ostaje kao fallback
  - Sintetizirani "{name}.hr" je tek zadnji fallback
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

EPG_URL = "https://iptv-epg.org/files/epg-hr.xml"
REGION = "US"
LANGUAGE = "en"
SORT = "trending"
TARGET_GROUPS = ["Croatia"]
FALLBACK_GROUPS = ["Balkans"]
OUTPUT_GROUP_NAME = "CROATIA"

PROVIDERS = {
    "geil": {
        "catalog": "https://geil.to/live/catalog/live/channels.json",
        "play": "https://geil.to/live/play/",
        "referer": "https://geil.to/",
        "base": "https://geil.to",
        "output": "geil_croatia.m3u",
    },
    "oha": {
        "catalog": "https://oha.to/live/catalog/live/channels.json",
        "play": "https://oha.to/live/play/",
        "referer": "https://oha.to/",
        "base": "https://oha.to",
        "output": "oha_croatia.m3u",
    }
}

# -----------------------------------


def fetch_channels_for_group(provider, group):
    headers = {
        "User-Agent": "MediaHubMX/2",
        "Accept": "*/*",
        "Accept-Language": "en",
        "Accept-Encoding": "gzip, deflate",
        "Referer": provider["referer"],
        "Origin": provider["referer"].rstrip("/"),
    }
    params = {
        "region": REGION,
        "language": LANGUAGE,
        "sort": SORT,
        "filter[group]": group,
    }
    try:
        r = requests.get(provider["catalog"], headers=headers, params=params, timeout=30)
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


def extract_tvg_id(item):
    """API daje savršen EPG ID u ids.tvg — prioritet nad svime."""
    ids = item.get("ids")
    if isinstance(ids, dict):
        tvg = ids.get("tvg")
        if tvg and isinstance(tvg, str):
            return tvg.strip()
    return None


def extract_logo(item, base_url):
    """Pretvori relativni /live2/logo/... u apsolutni https://geil.to/live2/logo/..."""
    images = item.get("images")
    if not isinstance(images, dict):
        return ""
    logo = images.get("logo") or images.get("poster") or ""
    if not logo:
        return ""
    if logo.startswith("http://") or logo.startswith("https://"):
        return logo
    if logo.startswith("/"):
        return base_url.rstrip("/") + logo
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
    """Fallback: pokušaj naći EPG ID u XML-u po imenu kanala."""
    if not epg_data or not channel_name:
        return None
    clean = re.sub(r"\s*\(.*?\)\s*", "", channel_name).strip()
    if clean in epg_data:
        return epg_data[clean]
    if clean.lower() in epg_data:
        return epg_data[clean.lower()]
    if len(clean) >= 3:
        matches = get_close_matches(clean.lower(), epg_data.keys(), n=1, cutoff=0.7)
        if matches:
            return epg_data[matches[0]]
    return None


def build_proxy_url(provider, channel_id):
    play_url = f"{provider['play']}{channel_id}"
    return f"{WORKER_BASE}{PROXY_PATH}?url={quote(play_url, safe='')}"


def resolve_tvg_id(item, channel_name, epg_data):
    """
    Prioritet:
      1. ids.tvg iz API-ja (najprecizniji — Geil ga sam daje)
      2. EPG XML lookup po imenu (fallback)
      3. Sintetizirano "{name}.hr" (zadnji izbor)
    """
    tvg = extract_tvg_id(item)
    if tvg:
        return tvg
    epg = get_epg_id(channel_name, epg_data)
    if epg:
        return epg
    # Sintetiziraj — skini razmake i specijalne znakove
    synth = re.sub(r"[^A-Za-z0-9]", "", channel_name)
    return f"{synth}.hr" if synth else ""


def process_provider(provider_name, provider, epg_data):
    print(f"\n📡 Obrađujem provajdera: {provider_name.upper()}", file=sys.stderr)
    all_channels = []
    used_group = None

    for group in TARGET_GROUPS:
        print(f"   Dohvaćam grupu: {group}...", file=sys.stderr)
        items = fetch_channels_for_group(provider, group)
        if items:
            print(f"   ✅ {len(items)} kanala u grupi '{group}'", file=sys.stderr)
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
        else:
            print(f"   ⚠️ Nema kanala za '{group}'", file=sys.stderr)
        time.sleep(0.3)

    if not all_channels:
        for group in FALLBACK_GROUPS:
            print(f"   Fallback: {group}...", file=sys.stderr)
            items = fetch_channels_for_group(provider, group)
            if items:
                print(f"   ✅ {len(items)} kanala u grupi '{group}'", file=sys.stderr)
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
        return

    seen = set()
    unique = [c for c in all_channels if not (c["id"] in seen or seen.add(c["id"]))]
    unique.sort(key=lambda x: x["name"].lower())

    print(f"   ✅ Ukupno: {len(unique)} kanala (grupa: {used_group})", file=sys.stderr)

    lines = [f'#EXTM3U url-tvg="{EPG_URL}" x-tvg-url="{EPG_URL}"']
    for ch in unique:
        final_url = build_proxy_url(provider, ch["id"])
        tvg_id = resolve_tvg_id_by_name(ch["name"], ch["tvg"], epg_data)
        logo_attr = f' tvg-logo="{ch["logo"]}"' if ch["logo"] else ""
        group_title = f"{OUTPUT_GROUP_NAME} ({provider_name.upper()})"

        lines.append(
            f'#EXTINF:-1 tvg-id="{tvg_id}" tvg-name="{ch["name"]}"'
            f'{logo_attr} group-title="{group_title}",{ch["name"]}'
        )
        lines.append(final_url)

    with open(provider["output"], "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(f"   🎉 Gotovo! {len(unique)} kanala → {provider['output']}", file=sys.stderr)


def resolve_tvg_id_by_name(channel_name, api_tvg, epg_data):
    """Wrapper za resolve_tvg_id koji prima već izvučene vrijednosti."""
    if api_tvg:
        return api_tvg
    epg = get_epg_id(channel_name, epg_data)
    if epg:
        return epg
    synth = re.sub(r"[^A-Za-z0-9]", "", channel_name)
    return f"{synth}.hr" if synth else ""


def main():
    epg_data = fetch_epg_data()
    for provider_name, provider in PROVIDERS.items():
        process_provider(provider_name, provider, epg_data)


if __name__ == "__main__":
    main()
