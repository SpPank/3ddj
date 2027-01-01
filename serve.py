# Serves the DJ page on http://localhost:8004, as the plain file server did, plus one live address:
#   /sets.json  the studio sets of The Lot Radio, HÖR and Ice House Radio from the last two years,
#               newest first, read from the channels' YouTube pages.
#   /video?url= a video link (YouTube or any site yt-dlp knows, or a plain video file), played
#               through here for the LED wall behind the DJ: picture only, no sound.
# Nothing is kept on disk: the sets are read from YouTube when the server starts and again every
# hour, so new uploads show up on their own. Run:  python serve.py
import datetime, http.server, json, os, re, sys, threading, time, urllib.error, urllib.parse, urllib.request
import yt_dlp

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(next((a for a in sys.argv[1:] if a.isdigit()), 8004))
YEARS_BACK = 2
REFRESH = 3600   # seconds between reads of the channels
# Each channel (its sets are on both its Videos and its Live tabs: HÖR streams most of its sets live), and how to tell a set filmed in its own studio from its title (events filmed
# elsewhere are posted to the same channels).
CHANNELS = {
    # "@TheLotRadio", with no other "@ place" before it ("X @ Love International @TheLotRadio" was filmed there)
    # ...and none after it either ("@TheLotRadio at @Solstice Festival")
    'The Lot Radio': ('@TheLotRadio', re.compile(r'^[^@]*@\s*The\s*Lot\s*Radio[^@]*$', re.I)),
    # "Name | HÖR - December 14 / 2026" ("HÖR ON TOUR", "HÖR | OFFSTREAM" and "@ festival" are elsewhere)
    'HÖR': ('@hoer.berlin', re.compile(r'^[^@]*\|\s*HÖR\s*-\s', re.I)),
    'Ice House Radio': ('@IceHouseRadio', re.compile(r'\|\s*Ice House Radio\s*\|', re.I)),
}
MONTHS = {m: i + 1 for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'])}

def date_in(title):
    """The date in a set's title: 12-11-2026 (The Lot Radio), December 14 / 2026 (HÖR), December 15, 2026 (Ice House)."""
    soon = datetime.date.today() + datetime.timedelta(days=30)   # a typed-wrong year (2925) is no date at all
    for m in re.finditer(r'\b(\d{1,2})[-./](\d{1,2})[-./](\d{4})\b', title):
        try:
            when = datetime.date(int(m[3]), int(m[1]), int(m[2]))
            if when < soon: return when
        except ValueError: pass
    for m in re.finditer(r'\b([A-Za-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?\s*[,/]?\s*(\d{4})\b', title):
        if m[1][:3].lower() not in MONTHS: continue
        try:
            when = datetime.date(int(m[3]), MONTHS[m[1][:3].lower()], int(m[2]))
            if when < soon: return when
        except ValueError: pass
    return None

sets, updated, reading, complete = [], 0, False, False   # complete: the whole two years has been read

def read_channels(most=4000):
    global sets, updated, reading, complete
    reading = True
    found, oldest = [], datetime.date.today() - datetime.timedelta(days=365 * YEARS_BACK)
    seen = set()
    for name, (handle, studio) in CHANNELS.items():
        entries = []
        for tab in ('videos', 'streams'):
            try:
                with yt_dlp.YoutubeDL({'extract_flat': True, 'quiet': True, 'no_warnings': True, 'playlistend': most}) as ydl:
                    entries += ydl.extract_info(f'https://www.youtube.com/{handle}/{tab}', download=False).get('entries') or []
            except Exception as error:
                print('could not read', name, tab, error)
        for entry in entries:
            if entry.get('id') in seen: continue
            seen.add(entry.get('id'))
            title, when = entry.get('title') or '', date_in(entry.get('title') or '')
            if not entry.get('id') or not studio.search(title) or not when or when < oldest:
                continue
            found.append({'id': entry['id'], 'title': title, 'channel': name, 'date': when.isoformat() if when else None})
    if found and (most >= 4000 or not sets):   # a quick first read never replaces a full one
        found.sort(key=lambda one: one['date'] or '', reverse=True)
        sets, updated = found, time.time()
        complete = complete or most >= 4000
    reading = False
    print(f'{len(found)} sets read from YouTube')

def keep_reading():
    while True:
        if not sets: read_channels(60)   # the newest sets first, in seconds, so the list isn't empty while the rest is read
        read_channels()
        time.sleep(REFRESH)

# Where a link's video really is (a link to the file itself, and the headers it wants), found with
# yt-dlp. YouTube's addresses last a few hours, so each is kept for 50 minutes.
VIDEO_ONLY = 'bv*[height<=1080][vcodec^=avc1][ext=mp4]/bv*[height<=1080][ext=mp4]/b[height<=1080][ext=mp4]/bv*[ext=mp4]/b[ext=mp4]/bv*/b'
found_videos = {}

def video_at(link, again=False):
    kept = found_videos.get(link)
    if kept and not again and time.time() - kept[2] < 3000: return kept
    with yt_dlp.YoutubeDL({'quiet': True, 'no_warnings': True, 'noplaylist': True, 'format': VIDEO_ONLY}) as ydl:
        info = ydl.extract_info(link, download=False)
    if info.get('entries'): info = info['entries'][0]
    chosen = (info.get('requested_formats') or [info])[0]
    kept = found_videos[link] = (chosen['url'], chosen.get('http_headers') or info.get('http_headers') or {}, time.time())
    return kept

class Page(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=HERE, **kwargs)
    def do_GET(self):
        if self.path.split('?')[0] == '/sets.json':
            body = json.dumps({'sets': sets, 'updated': updated, 'reading': reading, 'complete': complete}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path.split('?')[0] == '/video':
            self.send_video()
        else:
            super().do_GET()
    def send_video(self):
        link = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get('url', [''])[0]
        if not link.startswith(('http://', 'https://')):
            return self.send_error(400, 'not a link')
        answer = None
        for again in (False, True):   # an address that has run out is looked up afresh, once
            try:
                where, headers, _ = video_at(link, again)
                asking = dict(headers)
                if self.headers.get('Range'): asking['Range'] = self.headers['Range']
                answer = urllib.request.urlopen(urllib.request.Request(where, headers=asking), timeout=20)
                break
            except urllib.error.HTTPError as error:
                if error.code == 416: answer = error; break
            except Exception as error:
                print('could not play', link, error)
        if answer is None:
            return self.send_error(502, 'that link would not play')
        try:
            self.send_response(answer.status)
            for name in ('Content-Type', 'Content-Length', 'Content-Range', 'Accept-Ranges'):
                if answer.headers.get(name): self.send_header(name, answer.headers[name])
            self.end_headers()
            while chunk := answer.read(1 << 16):
                self.wfile.write(chunk)
        except (ConnectionError, OSError):
            pass   # the page stopped reading: it seeks by asking for another stretch
        finally:
            answer.close()
    def log_message(self, *args): pass

# python serve.py --write-sets: read the channels once, save the list as sets.json beside the page and stop.
# The hosted copy of the page (GitHub Pages) has no server, so it reads that file instead; GitHub
# runs this every day (.github/workflows/sets.yml) so new uploads still show up.
if '--write-sets' in sys.argv:
    read_channels()
    if not sets: sys.exit('no sets read: sets.json left as it was')
    with open(os.path.join(HERE, 'sets.json'), 'w', encoding='utf-8') as out:
        json.dump({'sets': sets, 'updated': updated, 'reading': False, 'complete': True}, out, ensure_ascii=False, separators=(',', ':'))
    sys.exit(0)
threading.Thread(target=keep_reading, daemon=True).start()
http.server.ThreadingHTTPServer(('127.0.0.1', PORT), Page).serve_forever()
