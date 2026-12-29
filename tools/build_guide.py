#!/usr/bin/env python3
"""Build guide/guide.json: the next hours of programmes for the app's channels, small enough for the TV.

Run daily by .github/workflows/guide.yml. The TV downloads the result from GitHub; times are UTC epoch seconds,
the app shows them in Philippine time.

Sources (public XMLTV): epgshare01 (all sources), i.mjh.nz Samsung TV Plus and Plex.
Channels are matched by tvg-id or by name, the same way the app merges channels (normKey). One name often has many
listings (countries, providers), so every candidate from every source is scored and the best one is kept: see score().
"""
import gzip, json, os, re, sys, time, urllib.request
from concurrent.futures import ProcessPoolExecutor
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, 'guide', 'guide.json')
SOURCES = [
    'https://i.mjh.nz/SamsungTVPlus/all.xml.gz',
    'https://i.mjh.nz/Plex/all.xml.gz',
    'https://epgshare01.online/epgshare01/epg_ripper_ALL_SOURCES1.xml.gz',
]
CHANNEL_LISTS = [os.path.join(ROOT, 'app', 'com.homebrew.iptv', 'channels.m3u'),
                 'https://iptv-org.github.io/iptv/languages/eng.m3u']   # built-in + what the scan can add
BEFORE, AFTER, PER_CHANNEL = 3600, 20 * 3600, 160   # window decides; the cap only guards against junk
UA = {'User-Agent': 'Mozilla/5.0 (IPTV Player guide builder)'}


def norm_key(n):
    k = re.sub(r'\s*[\(\[][^\)\]]*[\)\]]', ' ', n.lower())
    for _ in range(3):
        k = re.sub(r'\s+(uk|us|usa|au|ca|nz|east|west|world|international|hd|sd|fhd|uhd|tv|channel|network)\s*$', '', k)
    return re.sub(r'[^a-z0-9]+', '', k)


FEEDS = {'us': 'us', 'uk': 'uk', 'au': 'au', 'ca': 'ca', 'nz': 'nz', 'philippines': 'ph'}
PRIO = ['ph', 'us', 'uk', 'sg', 'au', 'ca', 'nz', 'ie', 'my', 'in']   # English listings, preferred first


def country(cid):
    """Country of a listing id: "CNA.ph", "Newsmax.us2", Samsung "GBBA3300059BU", epgshare "plex.tv.X.plex" (US)."""
    if re.match(r'[A-Z]{2}(?=[A-Z0-9]*\d)[A-Z0-9]{6,}$', cid):
        cc = cid[:2].lower()
    else:
        cc = re.sub(r'\d+$', '', cid.rsplit('.', 1)[-1].lower()) if '.' in cid else ''
    return {'gb': 'uk', 'plex': 'us'}.get(cc, cc)


def score(cid, by_id, key, progs, home, now):
    """How well a listing fits the channel: right feed and country, readable titles, real programmes, few gaps."""
    cc, s = country(cid), 0.0
    if by_id:
        s += 60
    if cc and cc == home:
        s += 80                       # same name abroad can be a different channel (Premier Sports PH vs UK)
    s += 20 - PRIO.index(cc) if cc in PRIO else (5 if not cc else 0)
    total = filler = covered = 0
    for a, b, title in progs:
        total += b - a
        covered += max(0, min(b, now + 12 * 3600) - max(a, now))
        if b - a >= 4 * 3600 or norm_key(title) in ('', key) or re.match(r'(to be announced|tba|no (info|data|prog))|not available', title, re.I):
            filler += b - a
    foreign = sum(1 for p in progs if re.search(r'[^\x00-\u024f\u2000-\u22ff]', p[2]))   # Hebrew, Cyrillic, Greek...
    return s - 60 * filler / max(1, total) - 100 * foreign / len(progs) + 30 * min(1, covered / (12 * 3600))


def wanted():
    # The app looks up the guide by norm_key(channel name), so programmes are stored under that app key.
    # But the same name (e.g. "AMC Thrillers") exists on several providers with different schedules, so we
    # also keep each channel's tvg-id (iptv-org id, e.g. AMCThrillers.us) and match the EPG by that exact id
    # first - it points at the feed the stream actually plays - falling back to the name only when no id matches.
    home = {}        # app key -> country of the feed the app plays first ("MovieSphere.us@UK" -> uk)
    id_to_key = {}   # exact XMLTV channel id  -> app key (norm_key of the name)
    keys = set()     # app keys, for the name fallback
    for src in CHANNEL_LISTS:
        try:
            text = open(src, encoding='utf-8').read() if os.path.exists(src) else \
                urllib.request.urlopen(urllib.request.Request(src, headers=UA), timeout=60).read().decode('utf-8', 'replace')
        except Exception as e:
            print('channel list failed:', src, e); continue
        for line in text.splitlines():
            if not line.startswith('#EXTINF'):
                continue
            key = norm_key(line.rsplit(',', 1)[-1].strip())
            if not key:
                continue
            keys.add(key)
            m = re.search(r'tvg-id="([^"]*)"', line)
            tvg = (m.group(1).split('@')[0].strip() if m else '')   # "AMCThrillers.us@SD" -> "AMCThrillers.us"
            if tvg:
                id_to_key.setdefault(tvg, key)
                feed = m.group(1).partition('@')[2].lower()
                home.setdefault(key, FEEDS.get(feed) or country(tvg))
    keys.discard('')
    return id_to_key, keys, home


def xmltv_time(s):
    # 20261121143000 +0800
    m = re.match(r'(\d{14})\s*([+-]\d{2}:?\d{2})?', s or '')
    if not m:
        return None
    d = m.group(1)
    try:
        secs = _timegm((int(d[0:4]), int(d[4:6]), int(d[6:8]), int(d[8:10]), int(d[10:12]), int(d[12:14]), 0, 0, 0))
    except Exception:
        return None                                   # malformed time: skip that programme
    off = (m.group(2) or '+0000').replace(':', '')
    sign = 1 if off[0] == '+' else -1
    return secs - sign * (int(off[1:3]) * 3600 + int(off[3:5]) * 60)


def _timegm(t):
    import calendar
    return calendar.timegm(t)


def read_source(url, id_to_key, keys, now):
    """All candidate listings in one XMLTV file: [(app key, channel id, matched by id, programmes)]."""
    raw = open(url, 'rb') if os.path.exists(url) else \
        urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=600)
    stream = gzip.GzipFile(fileobj=raw) if url.endswith('.gz') else raw
    match, progs, root, note = {}, {}, None, ''
    try:
        for ev, el in ET.iterparse(stream, events=('start', 'end')):
            if ev == 'start':
                if root is None: root = el
                continue
            if el.tag == 'channel':
                cid = el.get('id')
                if cid in id_to_key:                              # exact tvg-id match: the right feed
                    match[cid] = (id_to_key[cid], True)
                else:
                    for dn in el.findall('display-name'):         # fall back to matching the name
                        k = norm_key(dn.text or '')
                        if k in keys: match[cid] = (k, False); break
                el.clear()
            elif el.tag == 'programme':
                cid = el.get('channel')
                if cid in match:
                    start, stop = xmltv_time(el.get('start')), xmltv_time(el.get('stop'))
                    if start and stop and stop > max(start, now - BEFORE) and start < now + AFTER:
                        title = ' '.join((el.findtext('title') or '').split())
                        if title:
                            progs.setdefault(cid, []).append([start, stop, title[:80]])
                el.clear()
                root.clear()                                      # keep memory flat on a 1.9 GB stream
    except (ET.ParseError, EOFError, OSError) as e:               # cut-off or broken file: keep what was read
        note = ' | stopped early (%s), kept what was read' % e
    out = []
    for cid, lst in progs.items():
        clean, last = [], 0
        for p in sorted(lst):                                     # drop overlapping/duplicate entries
            if p[0] >= last - 60:
                clean.append(p); last = p[1]
        if len(clean) >= 2:
            out.append((match[cid][0], cid, match[cid][1], clean[:PER_CHANNEL]))
    return out, '%d candidate listings%s' % (len(out), note)


def main():
    now = int(time.time())
    id_to_key, keys, home = wanted()
    print('channel names to match:', len(keys), '| tvg-ids:', len(id_to_key))
    best = {}   # app key -> (score, channel id, programmes)
    with ProcessPoolExecutor(len(SOURCES)) as pool:
        jobs = [(url, pool.submit(read_source, url, id_to_key, keys, now)) for url in SOURCES]
        for url, job in jobs:                                     # in SOURCES order: an earlier source wins a tie
            try:
                found, note = job.result()
            except Exception as e:
                print('source failed:', url, e); continue
            print('%s: %s' % (url, note))
            for key, cid, by_id, progs in found:
                sc = score(cid, by_id, key, progs, home.get(key, ''), now)
                if key not in best or sc > best[key][0]:
                    best[key] = (sc, cid, progs)
    guide = {k: v[2] for k, v in best.items()}
    if '--why' in sys.argv:
        for k in sorted(best):
            print('  %-28s %6.1f  %s' % (k, best[k][0], best[k][1]))
    fresh = len(guide)
    if not fresh:
        sys.exit('no listings from any source; keeping the previous guide')
    # channels this run couldn't refresh keep their still-valid listings from the previous guide
    try:
        old = json.load(open(OUT)).get('channels', {})
        kept = 0
        for k, progs in old.items():
            if k not in guide:
                left = [p for p in progs if p[1] > now]
                if left: guide[k] = left; kept += 1
        print('carried over from the previous guide: %d channels' % kept)
    except Exception:
        pass
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, 'w') as f:
        json.dump({'generated': now, 'channels': guide}, f, separators=(',', ':'), ensure_ascii=False)
    print('wrote %s: %d channels, %.1f KB' % (OUT, len(guide), os.path.getsize(OUT) / 1024))


if __name__ == '__main__':
    files = [a for a in sys.argv[1:] if a != '--why']   # local test: downloaded files instead of URLs; --why lists the picks
    if files:
        SOURCES = files
    main()
