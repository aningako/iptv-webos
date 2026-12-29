#!/usr/bin/env python3
"""Headless Chromium test of the guide features with a made-up guide: movies on now, reminders, last channel, no-schedule rows.
   python3 tools/guide_test.py [--shots DIR]"""
import base64, functools, http.server, json, os, subprocess, sys, tempfile, threading, time, urllib.request
import websocket
APP = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app', 'com.homebrew.iptv')
SHOTS = sys.argv[sys.argv.index('--shots') + 1] if '--shots' in sys.argv else None
class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), functools.partial(Quiet, directory=APP))
threading.Thread(target=srv.serve_forever, daemon=True).start()
tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
chrome = subprocess.Popen(['chromium', '--headless=new', '--remote-debugging-port=9336', '--user-data-dir=' + tmp.name, '--window-size=1920,1080', 'about:blank'],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
# no network: channels never load, the guide is this one (minutes from now)
FAKE = '''(function(){var n=Math.floor(Date.now()/1000),m=function(a,b,t){return [n+a*60,n+b*60,t]};
window.__guide={gravitasmovies:[m(-60,40,"Old Film"),m(40,130,"Next Film"),m(130,220,"Later Film"),m(220,300,"Last Film")],
 amcthrillers:[m(-5,100,"Fresh Film"),m(100,200,"Second Film")],moviespheregold:[m(-10,50,"Paid Programme"),m(50,150,"Film")],
 cna:[m(-10,90,"Long News"),m(90,120,"News")]};
window.fetch=function(u){return String(u).indexOf("guide.json")>0?Promise.resolve(new Response(JSON.stringify({channels:window.__guide}))):new Promise(function(){})};
HTMLMediaElement.prototype.play=function(){return Promise.resolve()};})()'''
fails = 0
def check(name, ok, got=''):
    global fails; fails += not ok; print(('ok    ' if ok else 'FAIL  ') + name + ('' if ok else '  got: %r' % (got,)))
try:
    for _ in range(80):
        try: pages = json.load(urllib.request.urlopen('http://127.0.0.1:9336/json', timeout=2)); break
        except Exception: time.sleep(0.25)
    ws = websocket.create_connection([p for p in pages if p['type'] == 'page'][0]['webSocketDebuggerUrl'], timeout=30, suppress_origin=True)
    n = [0]; exc = []
    def call(m, **p):
        n[0] += 1; ws.send(json.dumps({'id': n[0], 'method': m, 'params': p}))
        while True:
            r = json.loads(ws.recv())
            if r.get('method') == 'Runtime.exceptionThrown': exc.append(r['params']['exceptionDetails'].get('exception', {}).get('description', '')[:200])
            if r.get('id') == n[0]: return r.get('result', {})
    def js(e): return call('Runtime.evaluate', expression=e, returnByValue=True)['result'].get('value')
    def key(*ks):
        for k in ks:
            for t in ('rawKeyDown', 'keyUp'): call('Input.dispatchKeyEvent', type=t, windowsVirtualKeyCode=k)
        time.sleep(0.15)
    def shot(name):
        if SHOTS: os.makedirs(SHOTS, exist_ok=True); open(os.path.join(SHOTS, name + '.png'), 'wb').write(base64.b64decode(call('Page.captureScreenshot', format='png')['data']))
    text = lambda i: js('document.getElementById("%s").innerText' % i)
    hidden = lambda i: js('document.getElementById("%s").classList.contains("hidden")' % i)
    names = lambda: js('[].map.call(document.querySelectorAll("#g-items .nm"),function(e){return e.textContent})')
    curname = lambda: js('__iptv.channels[__iptv.cur].name')
    def go(name): js('window.__n=__iptv.channels.filter(function(c){return c.name===%s})[0].num' % json.dumps(name)); key(*[ord(d) for d in str(js('__n'))]); time.sleep(1.6)
    call('Runtime.enable'); call('Page.enable'); call('Emulation.setDeviceMetricsOverride', width=1920, height=1080, deviceScaleFactor=1, mobile=False)
    call('Page.addScriptToEvaluateOnNewDocument', source=FAKE)
    url = 'http://127.0.0.1:%d/index.html' % srv.server_address[1]
    call('Page.navigate', url=url); time.sleep(1)

    first = curname()
    key(404); check('Green with no history stays', curname() == first and 'No previous' in text('toast'), text('toast'))
    key(403); t = text('g-items'); check('channel without schedule says Live now', 'Live now' in t and 'No schedule from this channel' in t, t); shot('1-no-schedule')
    key(39); check('Movies on now is next to All channels', text('g-group').startswith('Movies on now'), text('g-group'))
    check('only films, just started first', names() == ['AMC Thrillers', 'Gravitas Movies'], names())
    check('minutes left shown', 'min left' in text('g-items'), text('g-items')); 
    key(40, 405); check('Yellow opens the picker with coming shows', not hidden('picker') and 'Next Film' in text('p-items') and 'Old Film' not in text('p-items'), text('p-items'))
    key(13); check('OK turns the reminder on', 'REMINDER ON' in text('p-items') and len(js('JSON.parse(localStorage.reminders)')) == 1); shot('2-picker')
    key(13); check('OK again turns it off', js('JSON.parse(localStorage.reminders)') == []); key(13)
    key(461); check('Back closes only the picker', hidden('picker') and not hidden('guide')); check('guide row is tagged', 'REMINDER ON' in text('g-items')); shot('3-movies')
    key(461)

    # last channel: watched channels count, zapped ones don't
    watched = '__iptv.attempt.playedAt=Date.now()-60000'
    go('CNA'); js(watched); go('AMC Thrillers'); js('__iptv.attempt.playedAt=Date.now()-2000'); go('Gravitas Movies')
    key(404); check('Green returns to the watched channel, not the zapped one', curname() == 'CNA', curname())
    key(404); check('Green again returns', curname() == 'Gravitas Movies', curname())
    go('CNA')

    # reminder due: move it to 5 s ago and reload (also proves it survives a restart)
    js('(function(){var r=JSON.parse(localStorage.reminders);r[0].t=Math.floor(Date.now()/1000)-5;localStorage.reminders=JSON.stringify(r)})()')
    call('Page.navigate', url=url)
    for _ in range(26):
        time.sleep(0.5)
        if hidden('remind') is False: break
    check('reminder pops up', not hidden('remind') and 'Next Film' in text('r-title'), text('r-title'))
    before = curname(); key(13); check('an OK in the first second is ignored', curname() == before and not hidden('remind'))
    shot('4-popup'); time.sleep(1.1); key(13)
    check('OK switches to the channel', curname() == 'Gravitas Movies' and hidden('remind'), curname())
    check('reminder used up', js('JSON.parse(localStorage.reminders)') == [])
    # an old one is dropped silently
    js('localStorage.reminders=JSON.stringify([{ch:"CNA",t:Date.now()/1000-7200,end:Date.now()/1000+60,title:"x"}])'); call('Page.navigate', url=url); time.sleep(11.5)
    check('missed reminder is dropped without a popup', hidden('remind') and js('JSON.parse(localStorage.reminders)') == [])
    check('no JS exceptions', not exc, exc)
finally:
    chrome.kill(); chrome.wait(); srv.shutdown(); tmp.cleanup()
sys.exit(1 if fails else 0)
