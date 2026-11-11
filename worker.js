/**
 * Cloudflare Worker v5.1 - Geil + Vavoo + Oha
 *
 * v5.1 (FIX):
 *  - KRITIČNO: isPlaylist više ne matcha sve /hls/ URL-ove (uzrok 502 na .ts)
 *  - Detekcija playliste: content-type + ekstenzija + prvi bajtovi (#EXTM3U)
 *  - Accept-Encoding: identity za binarne fajlove (nema gzip overhead)
 *  - Bolji error handling (FETCH THREW s tipom/porukom)
 *  - X-Worker-Debug header za dijagnostiku
 *  - Content-Length limit (50MB) za ne-playliste
 *
 * v5.0:
 *  - Geil: proxy umjesto 302 (IP-bound token fix)
 *  - Oha: proxy default, ?mode=redirect s IP spoofingom
 *  - proxyHLS: konfigurabilni referer + src tracking
 *  - Geil: region fallback (AT/de → US/en)
 */

const CORS_HEADERS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET, POST, OPTIONS, HEAD',
  'Access-Control-Allow-Headers': 'Content-Type, Range, User-Agent, Accept, Authorization, X-Requested-With',
  'Access-Control-Max-Age': '86400',
  'Access-Control-Expose-Headers': 'Content-Length, Content-Range, Accept-Ranges, Location, X-Worker-Debug',
};

const SIG_TTL = 300;
const MAX_BINARY_SIZE = 50 * 1024 * 1024; // 50MB safety limit

const GEIL_HEADERS = {
  'User-Agent': 'Mozilla/5.0 (Linux; Android 14; SM-G998B Build/UP1A.231005.007; wv) AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/156.0.8078.47 Mobile Safari/537.36',
  'Accept': 'application/json',
  'Accept-Encoding': 'gzip, deflate',
  'Accept-Language': 'de-AT,de;q=0.9,en-US;q=0.8,en;q=0.7',
  'X-Requested-With': 'net.vypn.app',
  'Connection': 'keep-alive',
};

const GEIL_REGION = 'AT';
const GEIL_LANGUAGE = 'de';
const GEIL_FALLBACK_REGION = 'US';
const GEIL_FALLBACK_LANGUAGE = 'en';

// ---------- UTIL ----------

function jsonResponse(obj, status = 200, extraHeaders = {}) {
  return new Response(JSON.stringify(obj, null, 2), {
    status,
    headers: { ...CORS_HEADERS, 'Content-Type': 'application/json; charset=utf-8', ...extraHeaders },
  });
}

function textResponse(msg, status = 200, extraHeaders = {}) {
  return new Response(msg, {
    status,
    headers: { ...CORS_HEADERS, 'Content-Type': 'text/plain; charset=utf-8', ...extraHeaders },
  });
}

function getClientIP(request) {
  try {
    const v = new URL(request.url).searchParams.get('ip');
    if (v && v.trim()) return v.trim();
  } catch {}
  return request.headers.get('CF-Connecting-IP') || null;
}

class ExtractorError extends Error {
  constructor(m) { super(m); this.name = 'ExtractorError'; }
}

// ---------- VAVOO ----------

const PING_URLS = ["https://www.vavoo.tv/api/app/ping", "https://www.vypn.net/api/app/ping"];
const VAVOO_BASES = ["https://vavoo.to", "https://kool.to"];

function base64UrlDecode(s) {
  const p = s.length % 4;
  const t = s + (p ? '='.repeat(4 - p) : '');
  const b = atob(t);
  return decodeURIComponent([...b].map(c => '%' + c.charCodeAt(0).toString(16).padStart(2, '0')).join(''));
}
function base64UrlEncode(s) {
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function rewriteAddonSigIp(sig, ip) {
  try {
    const o = JSON.parse(base64UrlDecode(sig));
    if (!o?.data) return sig;
    const d = JSON.parse(o.data);
    const c = Array.isArray(d.ips) ? d.ips : [];
    d.ips = [ip, ...c.filter(x => x && x !== ip)];
    if (typeof d.ip === 'string') d.ip = ip;
    o.data = JSON.stringify(d);
    return base64UrlEncode(JSON.stringify(o));
  } catch { return sig; }
}

function buildPingPayload() {
  const ts = Date.now();
  return JSON.stringify({
    token: "", reason: "app-focus", locale: "de", theme: "dark",
    metadata: {
      device: { type: "phone", uniqueId: crypto.randomUUID() },
      os: { name: "android", version: "14", abis: ["arm64-v8a"], host: "android" },
      app: { platform: "android" },
      version: { package: "net.vypn.app", binary: "1.4.1", js: "1.4.1" },
    },
    appFocusTime: 0, playerActive: false, playDuration: 0, devMode: false,
    hasAddon: true, castConnected: false, package: "net.vypn.app", version: "1.4.1",
    process: "app", firstAppStart: ts - 86400000, lastAppStart: ts, ipLocation: null,
    adblockEnabled: true, migrationApplied: false, migrationTargetInstalled: false,
    proxy: { supported: ["ss"], engine: "Mu", ssVersion: "2022", enabled: false, autoServer: true, id: "" },
    iap: { supported: false, error: "" },
  });
}

async function fetchAddonSig(ip) {
  const h = { "user-agent": "okhttp/4.11.0", "accept": "application/json", "content-type": "application/json; charset=utf-8" };
  for (const u of PING_URLS) {
    try {
      const r = await fetch(u, { method: "POST", headers: h, body: buildPingPayload() });
      if (!r.ok) continue;
      const d = await r.json();
      const sig = d?.addonSig || d?.mhub;
      if (sig) return ip ? rewriteAddonSigIp(sig, ip) : sig;
    } catch {}
  }
  return null;
}

async function fetchAddonSigWithCache(ip) {
  const cacheKey = `https://cache.internal/addonSig_${ip || 'global'}`;
  const cache = caches.default;
  try { const c = await cache.match(cacheKey); if (c) return await c.text(); } catch {}
  const sig = await fetchAddonSig(ip);
  if (sig) {
    try { await cache.put(cacheKey, new Response(sig, { headers: { 'Cache-Control': `s-maxage=${SIG_TTL}` } })); } catch {}
  }
  return sig;
}

class VavooExtractor {
  async resolve(vUrl, ip) {
    const m = vUrl.match(/\/play\/([^/?#]+)/);
    const n = m ? `https://vavoo.to/vavoo-iptv/play/${m[1]}` : vUrl;
    let sig = await fetchAddonSigWithCache(ip);
    const body = JSON.stringify({ language: "de", region: "DE", url: n, clientVersion: "3.0.2" });
    for (let i = 0; i < 2; i++) {
      const h = { "Origin": "https://vavoo.to", "Referer": "https://vavoo.to/", "User-Agent": "MediaHubMX/2", "Accept": "*/*", "Content-Type": "application/json; charset=utf-8" };
      if (sig) h["mediahubmx-signature"] = sig;
      const r = await fetch(`${VAVOO_BASES[i]}/mediahubmx-resolve.json`, { method: "POST", headers: h, body });
      if ((r.status === 451 || r.status === 502) && i === 0) {
        sig = (await fetchAddonSigWithCache(ip)) || sig;
        continue;
      }
      if (!r.ok) throw new ExtractorError(`Vavoo resolve ${r.status}`);
      const d = await r.json();
      const url = Array.isArray(d) ? (d.find(x => x.url?.startsWith('https://'))?.url || d[0]?.url) : d?.url;
      if (!url) throw new ExtractorError('No stream URL');
      return url;
    }
    throw new ExtractorError('Vavoo resolve failed');
  }

  async handle(vUrl, request, workerOrigin) {
    const ip = getClientIP(request);
    const streamUrl = await this.resolve(vUrl, ip);
    return await proxyHLS(streamUrl, request, workerOrigin, {
      referer: 'https://vavoo.to/',
      debug: 'vavoo',
    });
  }
}

// ---------- GEIL RESOLVER ----------

async function resolveGeilPlayUrl(playUrl) {
  const tryResolve = async (region, language) => {
    const resolveUrl = `https://geil.to/live/resolve?region=${region}&language=${language}&url=${encodeURIComponent(playUrl)}`;
    try {
      const resp = await fetch(resolveUrl, { headers: GEIL_HEADERS });
      if (resp.ok) {
        const data = await resp.json();
        return data.url || (Array.isArray(data) ? data[0]?.url : null);
      }
      const fallbackHeaders = { ...GEIL_HEADERS };
      delete fallbackHeaders['X-Requested-With'];
      const resp2 = await fetch(resolveUrl, { headers: fallbackHeaders });
      if (resp2.ok) {
        const data2 = await resp2.json();
        return data2.url || (Array.isArray(data2) ? data2[0]?.url : null);
      }
      console.warn(`[Geil] resolve ${region}/${language} → ${resp.status}/${resp2.status}`);
      return null;
    } catch (e) {
      console.warn(`[Geil] exception ${region}/${language}: ${e.message}`);
      return null;
    }
  };

  let url = await tryResolve(GEIL_REGION, GEIL_LANGUAGE);
  if (!url) url = await tryResolve(GEIL_FALLBACK_REGION, GEIL_FALLBACK_LANGUAGE);
  if (url) console.log(`[Geil] Resolved: ${url.substring(0, 100)}`);
  return url;
}

// ---------- OHA RESOLVER ----------

async function resolveOhaPlayUrl(playUrl, clientIp) {
  const resolveUrl = `https://oha.to/live/resolve?region=US&language=en&url=${encodeURIComponent(playUrl)}`;
  const headers = {
    'User-Agent': 'MediaHubMX/2',
    'Accept': '*/*',
    'Referer': 'https://oha.to/',
    'Origin': 'https://oha.to',
  };
  if (clientIp) {
    headers['X-Forwarded-For'] = clientIp;
    headers['CF-Connecting-IP'] = clientIp;
    headers['True-Client-IP'] = clientIp;
  }
  try {
    const resp = await fetch(resolveUrl, { headers });
    if (!resp.ok) {
      console.warn(`[Oha] Resolve HTTP ${resp.status}`);
      return null;
    }
    const data = await resp.json();
    if (data.url) console.log(`[Oha] Resolved (ip=${clientIp || 'worker'}): ${data.url.substring(0, 80)}`);
    return data.url || null;
  } catch (e) {
    console.warn(`[Oha] Exception: ${e.message}`);
    return null;
  }
}

// ---------- HLS PROXY ----------

/**
 * Detekcija je li odgovor playlist ILI binarni segment.
 * KRITIČNO: /hls/ u URL-u NIJE dovoljan — mnogi .ts segmenti imaju /hls/ u putanji.
 * Gledamo: Content-Type, ekstenziju, i (opcionalno) prve bajtove.
 */
function isPlaylistResponse(streamUrl, contentType) {
  const ct = (contentType || '').toLowerCase();
  const cleanUrl = streamUrl.split('?')[0].split('#')[0].toLowerCase();

  // 1. Content-Type jasno kaže playlist
  if (ct.includes('mpegurl') || ct.includes('application/x-mpegurl') ||
      ct.includes('application/vnd.apple.mpegurl') || ct.includes('audio/mpegurl')) {
    return true;
  }

  // 2. Ekstenzija .m3u8 ili .m3u
  if (cleanUrl.endsWith('.m3u8') || cleanUrl.endsWith('.m3u')) {
    return true;
  }

  // 3. Eksplicitno /hls/index.m3u8, /hls/master.m3u8, /playlist.m3u8 — sigurni slučajevi
  if (cleanUrl.match(/\/(index|master|playlist|chunklist|media)\.m3u8?$/)) {
    return true;
  }

  // 4. Content-Type jasno kaže binarni (video/audio/octet-stream)
  if (ct.startsWith('video/') || ct.startsWith('audio/') ||
      ct.includes('octet-stream') || ct.includes('mp2t')) {
    return false;
  }

  // 5. Nepoznato — pretpostavi binarno (bolje ne dekodirati 2MB teksta nego poslati 2KB streama kao binary)
  // Ali ako URL sadrži /hls/ i .m3u8 nismo uhvatili — vjerojatno je ipak playlist
  // Fallback: gledamo ekstenziju
  if (cleanUrl.match(/\.(ts|aac|key|mp4|m4s|m4a|vtt|webvtt|jpg|png|gif)(\?|$)/)) {
    return false;
  }

  // Default: ako nije očito binarno, probaj kao playlist (sigurnije za master playliste bez ekstenzije)
  return true;
}

async function proxyHLS(streamUrl, request, workerOrigin, options = {}) {
  const {
    referer = 'https://vavoo.to/',
    extraHeaders = {},
    srcUrl = null,
    debug = 'generic',
  } = options;

  const fetchHeaders = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Accept': '*/*',
    'Referer': referer,
    ...extraHeaders,
  };
  const range = request.headers.get('Range');
  if (range) fetchHeaders['Range'] = range;

  // Zahtijevaj identity encoding — sprječava gzip decompression memory overhead na segmentima
  // (playliste su obično već plain text, pa nema razlike)
  fetchHeaders['Accept-Encoding'] = 'identity';

  let response;
  try {
    response = await fetch(streamUrl, { headers: fetchHeaders });
  } catch (e) {
    return textResponse(
      `FETCH THREW [${debug}]\nError: ${e.name}: ${e.message}\nURL: ${streamUrl.substring(0, 300)}`,
      502,
      { 'X-Worker-Debug': 'fetch-threw' }
    );
  }

  if (!response.ok) {
    const errText = await response.text().catch(() => '');
    return textResponse(
      `UPSTREAM ${response.status} [${debug}]\nURL: ${streamUrl.substring(0, 300)}\nBody: ${errText.substring(0, 500)}`,
      response.status,
      { 'X-Worker-Debug': `upstream-${response.status}` }
    );
  }

  const contentType = (response.headers.get('Content-Type') || '').toLowerCase();
  const isPlaylist = isPlaylistResponse(streamUrl, contentType);

  // ===== BINARY PASSTHROUGH =====
  if (!isPlaylist) {
    const contentLength = parseInt(response.headers.get('Content-Length') || '0', 10);
    if (contentLength > MAX_BINARY_SIZE) {
      return textResponse(
        `BINARY TOO LARGE [${debug}]: ${contentLength} bytes (limit ${MAX_BINARY_SIZE})`,
        413,
        { 'X-Worker-Debug': 'binary-too-large' }
      );
    }

    const headers = { ...CORS_HEADERS, 'X-Worker-Debug': `binary-${contentType.split(';')[0] || 'unknown'}` };
    for (const k of ['Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges', 'Last-Modified', 'ETag']) {
      const v = response.headers.get(k);
      if (v) headers[k] = v;
    }
    return new Response(response.body, { status: response.status, headers });
  }

  // ===== PLAYLIST REWRITE =====
  const text = await response.text();

  // Ako Content-Type nije bio jasan, provjeri prve bajtove
  if (!text.includes('#EXTM3U')) {
    // Nije playlist unatoč detekciji — vrati kako je (može biti greška ili plain text)
    return new Response(text, {
      status: 200,
      headers: {
        ...CORS_HEADERS,
        'Content-Type': contentType || 'text/plain',
        'X-Worker-Debug': 'not-m3u8-content',
      },
    });
  }

  let baseUrl;
  try { baseUrl = new URL(streamUrl); } catch {
    return new Response(text, {
      status: 200,
      headers: {
        ...CORS_HEADERS,
        'Content-Type': 'application/vnd.apple.mpegurl; charset=utf-8',
        'X-Worker-Debug': 'bad-base-url',
      },
    });
  }

  const srcParam = srcUrl ? `&src=${encodeURIComponent(srcUrl)}` : '';

  const rewritten = text.split('\n').map(line => {
    const trimmed = line.trim();
    if (!trimmed) return line;

    // URI="..." u tagovima (EXT-X-KEY, EXT-X-MAP, EXT-X-MEDIA, EXT-X-I-FRAME-STREAM-INF...)
    if (trimmed.includes('URI="')) {
      return trimmed.replace(/URI="([^"]*)"/g, (m, uri) => {
        if (!uri) return m;
        let abs;
        try { abs = new URL(uri, baseUrl).href; } catch { return m; }
        return `URI="${workerOrigin}/manifest.m3u8?url=${encodeURIComponent(abs)}${srcParam}"`;
      });
    }

    // Komentari i tagovi ostaju
    if (trimmed.startsWith('#')) return line;

    // URL do pod-playliste / segmenta
    let abs;
    try { abs = new URL(trimmed, baseUrl).href; } catch { return line; }
    return `${workerOrigin}/manifest.m3u8?url=${encodeURIComponent(abs)}${srcParam}`;
  });

  return new Response(rewritten.join('\n'), {
    headers: {
      ...CORS_HEADERS,
      'Content-Type': 'application/vnd.apple.mpegurl; charset=utf-8',
      'X-Worker-Debug': `playlist-${rewritten.length}-lines`,
    },
  });
}

// ---------- MAIN WORKER ----------

export default {
  async fetch(request) {
    if (request.method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }

    const url = new URL(request.url);
    const workerOrigin = url.origin;

    try {
      // Health check
      if (url.pathname === '/' || url.pathname === '') {
        return jsonResponse({
          name: 'Cloudflare Worker v5.1',
          status: 'ok',
          providers: ['geil', 'vavoo', 'oha'],
          fixes: [
            'v5.1: isPlaylist ne matcha vise /hls/ u .ts segmentima',
            'v5.1: Accept-Encoding identity za binarne fajlove',
            'v5.1: X-Worker-Debug header za dijagnostiku',
          ],
          endpoints: {
            playlist: '/manifest.m3u8?url=<provider-play-url>[&mode=proxy|redirect]',
            health: '/health',
          },
        });
      }

      if (url.pathname === '/health') {
        return jsonResponse({ status: 'ok', version: '5.1', ts: new Date().toISOString() });
      }

      if (url.pathname === '/manifest.m3u8') {
        const targetUrl = url.searchParams.get('url');
        const srcUrl = url.searchParams.get('src');
        const mode = url.searchParams.get('mode') || 'proxy';

        if (!targetUrl) return jsonResponse({ error: 'Missing url parameter' }, 400);

        try { new URL(targetUrl); } catch { return jsonResponse({ error: 'Invalid url parameter' }, 400); }

        // ===== OHA =====
        if (targetUrl.includes('oha.to/live/play/')) {
          const clientIp = getClientIP(request);
          if (mode === 'redirect') {
            const streamUrl = await resolveOhaPlayUrl(targetUrl, clientIp);
            if (!streamUrl) return textResponse(`Oha resolve failed for: ${targetUrl}`, 502);
            return new Response(null, { status: 302, headers: { ...CORS_HEADERS, 'Location': streamUrl } });
          }
          const streamUrl = await resolveOhaPlayUrl(targetUrl, null);
          if (!streamUrl) return textResponse(`Oha resolve failed for: ${targetUrl}`, 502);
          return await proxyHLS(streamUrl, request, workerOrigin, {
            referer: 'https://oha.to/',
            srcUrl: targetUrl,
            debug: 'oha',
          });
        }

        // Oha child (CDN URL s prenesenim src)
        if (srcUrl && srcUrl.includes('oha.to/live/play/')) {
          return await proxyHLS(targetUrl, request, workerOrigin, {
            referer: 'https://oha.to/',
            srcUrl: srcUrl,
            debug: 'oha-child',
          });
        }

        // ===== GEIL =====
        if (targetUrl.includes('geil.to/live/play/')) {
          const streamUrl = await resolveGeilPlayUrl(targetUrl);
          if (!streamUrl) return textResponse(`Geil resolve failed for: ${targetUrl}`, 502);

          if (mode === 'redirect') {
            return new Response(null, { status: 302, headers: { ...CORS_HEADERS, 'Location': streamUrl } });
          }

          return await proxyHLS(streamUrl, request, workerOrigin, {
            referer: 'https://geil.to/',
            srcUrl: targetUrl,
            debug: 'geil',
          });
        }

        // Geil child (CDN URL s prenesenim src)
        if (srcUrl && srcUrl.includes('geil.to/live/play/')) {
          return await proxyHLS(targetUrl, request, workerOrigin, {
            referer: 'https://geil.to/',
            srcUrl: srcUrl,
            debug: 'geil-child',
          });
        }

        // ===== VAVOO =====
        if ((targetUrl.includes('vavoo.to') || targetUrl.includes('kool.to'))
            && !targetUrl.split('?')[0].endsWith('.m3u8')) {
          const ex = new VavooExtractor();
          return await ex.handle(targetUrl, request, workerOrigin);
        }

        // ===== FALLBACK =====
        return await proxyHLS(targetUrl, request, workerOrigin, {
          debug: 'fallback',
        });
      }

      return jsonResponse({ error: 'Not found', path: url.pathname }, 404);
    } catch (e) {
      console.error(e.stack || e.message);
      return jsonResponse({ error: e.message, type: e.name || 'Error' }, 500);
    }
  },
};
