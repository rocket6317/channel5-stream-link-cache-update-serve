"""Observe public playback configuration in a separate browser, then resolve DAI.

No CDM, licence bodies, decryption keys, or extension decryption code are used.
"""
import fcntl
import json
import os
import selectors
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import websocket
from channel5 import (ENTRY_URL, EVENT, STATE, load_state, save_state,
                      validate_license, validate_manifest)

HOOK = r'''(() => {
  const parse = JSON.parse;
  const emitted = new Set();
  JSON.parse = function(...args) {
    const value = parse.apply(this, args);
    try {
      const seen = new WeakSet();
      const walk = (x, depth) => {
        if (depth > 30) return;
        if (typeof x === 'string' && x.startsWith('https://') &&
            (x.includes('cassie.channel5.com/api/v2/licences/widevine/582/C5') ||
             x.includes('dai.google.com/linear/dash/')) && !emitted.has(x)) {
          emitted.add(x);
          window.channel5Metadata(x);
        } else if (x && typeof x === 'object' && !seen.has(x)) {
          seen.add(x);
          Object.values(x).forEach(v => walk(v, depth + 1));
        }
      };
      walk(value, 0);
    } catch (_) {}
    return value;
  };
})();'''


def devtools_endpoint(process, deadline):
    """Wait for Chromium's launch notification on stderr without polling."""
    with selectors.DefaultSelector() as selector:
        selector.register(process.stderr, selectors.EVENT_READ)
        pending = b''
        while selector.select(max(0, deadline - time.monotonic())):
            chunk = os.read(process.stderr.fileno(), 4096)
            if not chunk:
                break
            lines = (pending + chunk).split(b'\n')
            pending = lines.pop()
            for line in lines:
                if line.startswith(b'DevTools listening on ws://127.0.0.1:'):
                    return line.split(b' ')[-1].decode('ascii')
    raise TimeoutError('Chromium did not announce DevTools')


def capture(timeout=34):
    chrome = os.environ.get('CHANNEL5_CHROME', '/usr/bin/chromium')
    with tempfile.TemporaryDirectory(prefix='channel5-browser-') as profile:
        process = subprocess.Popen([
            chrome, '--headless=new', '--no-sandbox', '--disable-dev-shm-usage',
            '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
            '--disable-background-networking', '--autoplay-policy=user-gesture-required',
            '--disable-blink-features=EncryptedMedia',
            '--remote-allow-origins=http://localhost', '--user-data-dir=' + profile,
            'about:blank'], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        ws = None
        try:
            deadline = time.monotonic() + timeout
            endpoint = urlsplit(devtools_endpoint(process, deadline))
            with urllib.request.urlopen(f'http://127.0.0.1:{endpoint.port}/json', timeout=5) as r:
                tabs = json.load(r)
            ws = websocket.create_connection(tabs[0]['webSocketDebuggerUrl'],
                                             origin='http://localhost', timeout=5)
            commands = [
                ('Runtime.enable', {}), ('Page.enable', {}), ('Network.enable', {}),
                ('Network.setBlockedURLs', {'urls': [
                    '*://dai.google.com/linear/*', '*.mpd*', '*.m3u8*', '*.mp4*',
                    '*.m4s*', '*.dash*', '*.ts?*', '*.ts', '*.m4a*', '*.aac*',
                ]}),
                ('Fetch.enable', {'patterns': [{'resourceType': 'Media'}]}),
                ('Runtime.addBinding', {'name': 'channel5Metadata'}),
                ('Page.addScriptToEvaluateOnNewDocument', {'source': HOOK}),
                ('Page.navigate', {'url': 'https://www.channel5.com/channels/5'}),
            ]
            for i, (method, params) in enumerate(commands, 1):
                ws.send(json.dumps({'id': i, 'method': method, 'params': params}))
            license_url, manifest_entry = None, None
            license_seen_at = None
            while time.monotonic() < deadline:
                receive_until = min(deadline, license_seen_at + 3) if license_seen_at else deadline
                remaining = receive_until - time.monotonic()
                if remaining <= 0:
                    break
                ws.settimeout(remaining)
                try:
                    event = json.loads(ws.recv())
                except websocket.WebSocketTimeoutException:
                    break
                if event.get('id') in range(1, len(commands) + 1) and event.get('error'):
                    raise RuntimeError('Browser capture initialization failed')
                method = event.get('method')
                if method == 'Fetch.requestPaused':
                    ws.send(json.dumps({
                        'id': 100,
                        'method': 'Fetch.failRequest',
                        'params': {'requestId': event['params']['requestId'],
                                   'errorReason': 'BlockedByClient'},
                    }))
                if method != 'Runtime.bindingCalled':
                    continue
                params = event['params']
                if params.get('name') != 'channel5Metadata':
                    continue
                url = params.get('payload', '')
                u = urlsplit(url)
                if u.netloc == 'cassie.channel5.com':
                    validate_license(url)
                    license_url = url
                    license_seen_at = time.monotonic()
                elif u.netloc == 'dai.google.com' and (not EVENT or EVENT in u.path):
                    manifest_entry = url
                if license_url and manifest_entry:
                    break
            if not license_url:
                raise RuntimeError('No fresh Channel 5 licence URL observed within capture timeout')
            entry = manifest_entry or ENTRY_URL
            if not entry:
                raise RuntimeError('No manifest entry observed; configure CHANNEL5_DAI_EVENT for fallback')
            return license_url, entry
        finally:
            if ws:
                try:
                    ws.send(json.dumps({'id': 999, 'method': 'Browser.close'}))
                except (OSError, websocket.WebSocketException):
                    pass
                ws.close()
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
            process.stderr.close()


def validate_dai_entry(entry):
    url = urlsplit(entry)
    if (url.scheme != 'https' or url.netloc != 'dai.google.com'
            or not url.path.startswith('/linear/dash/')
            or (EVENT and EVENT not in url.path)):
        raise ValueError('Unexpected manifest entry URL')


class DAIRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_dai_entry(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


DAI = urllib.request.build_opener(urllib.request.ProxyHandler({}), DAIRedirect())


def resolve_manifest(entry):
    # Follow Channel 5's Google DAI redirect to a newly allocated stream session.
    validate_dai_entry(entry)
    req = urllib.request.Request(entry, headers={'User-Agent': 'Mozilla/5.0',
                                                 'Referer': 'https://www.channel5.com/'})
    with DAI.open(req, timeout=8) as response:
        validate_manifest(response.url)
        if response.headers.get_content_type() not in ('application/dash+xml', 'application/xml', 'text/xml'):
            raise ValueError('Unexpected manifest content type')
        root = ET.fromstring(response.read(2_000_000))
        if root.tag != '{urn:mpeg:dash:schema:mpd:2011}MPD':
            raise ValueError('Upstream did not return a DASH manifest')
        return response.url


def renewal_needed(state):
    if (state['expires_at'] - time.time() <= 3600
            or time.time() - state['captured_at'] >= 21600):
        return True
    # DAI sessions can disappear before their independent licence expires.
    try:
        resolve_manifest(state['manifest_url'])
    except urllib.error.HTTPError as exc:
        if exc.code in (404, 410):
            return True
        raise
    return False


def current_playback(force=False):
    """Read or renew Channel 5 playback when a player asks for it."""
    # The legacy service uses this same lock and updates playback.json atomically.
    with (STATE.parent / '.renew.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return load_state()
        try:
            old = load_state()
        except (OSError, ValueError, KeyError):
            old = None
        if old is not None and not force and not renewal_needed(old):
            return old
        license_url, entry = capture()
        return save_state(license_url, resolve_manifest(entry))
