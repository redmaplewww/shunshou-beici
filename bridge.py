"""Word Break. One local process for monitoring, the Windows popover and the study page."""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import sqlite3
import sys
import threading
import time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
from urllib.request import build_opener, ProxyHandler
from urllib.error import URLError

from watchers import LABELS, Antigravity, ZCode, Gate, read_source
from study import Study, preview
from playlist import MAX_REQUEST
from voice import StableVoice

ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("LOCALAPPDATA", ROOT)) / "WordPause"
STATES = dict(working='执行中', idle='等待任务', offline='未打开', unavailable='状态不可用')
MUTEX_NAME = 'Local\\WordPause.PopupOwner'
ERROR_ALREADY_EXISTS = 183


def acquire_popup_mutex(name=MUTEX_NAME):
    """Ensure only one process per Windows session can show Agent popup cards."""
    if sys.platform != 'win32':
        return None, True
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None, True
    already_exists = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
    if already_exists:
        kernel32.CloseHandle(handle)
        return None, False
    return handle, True


def release_popup_mutex(handle):
    if sys.platform == 'win32' and handle:
        ctypes.WinDLL('kernel32').CloseHandle(handle)


def health_ok(url, timeout=1.0):
    try:
        with build_opener(ProxyHandler({})).open(url + "/health", timeout=timeout) as r:
            return json.loads(r.read(512)).get('service') == "word-pause"
    except (URLError, OSError, ValueError, AttributeError):
        return False


def wait_for_health(url, seconds=3.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if health_ok(url, timeout=0.6):
            return True
        time.sleep(0.2)
    return False


def notify_user(message, title='顺手背词'):
    if getattr(sys, 'frozen', False) and sys.platform == 'win32':
        ctypes.windll.user32.MessageBoxW(0, message, title, 48)
    else:
        print(f'{title}: {message}', file=sys.stderr)


class Bridge:
    def __init__(self, store, url, voice=None, popup_owner=True):
        self.study = store
        self.voice = voice
        self.url = url
        self.port = urlsplit(url).port or 80
        self.popup_owner = popup_owner
        self.cond = threading.Condition()
        self.changed = 0
        self.closed = threading.Event()
        self.windows = {}
        self.turns = {s:set() for s in LABELS}
        self.sources = {s:dict(state="offline", count=0, kind="检测中") for s in LABELS}
        self.events = deque(maxlen=8)
        self.popup = None
        self.request = None
        self.request_until = 0
        self.foreground = None
        self.offer = None
        self.started = time.time()

    def notify(self):
        with self.cond:
            self.changed += 1
            self.cond.notify_all()

    def log(self, source, text):
        with self.cond:
            self.events.appendleft(dict(source=source, text=text, at=datetime.now().strftime('%H:%M:%S')))
            self.notify()

    def monitor(self):
        from desktop import host_windows, gui
        gates = {s:Gate(self.started) for s in LABELS}
        hosts = {}
        scan = 0
        watchers = dict(agy=Antigravity(), zcode=ZCode())
        last_minute = -1
        while not self.closed.is_set():
            try:
                if time.monotonic() >= scan:
                    hosts = host_windows()
                    scan = time.monotonic() + 0.85
            except OSError:
                hosts = {}
            fg = gui.GetForegroundWindow()
            for key, watcher in watchers.items():
                windows = {h:t for h,(s,t) in hosts.items() if s == key}
                turns, kind, state = read_source(watcher, bool(windows), min(windows.values(), default=0))
                with self.cond:
                    settings = self.study.settings
                    submitted = gates[key].take(watcher.inputs, turns, fg in windows,
                                                settings['auto'] and settings[key], time.time())
                    if submitted and gui.GetForegroundWindow() == fg:
                        self.offer = (fg, submitted)
                        self.log(key, '当前窗口收到新一轮提交')
                    old = self.sources[key]
                    info = dict(state=state, kind=kind, count=len(turns))
                    if old != info or turns != self.turns[key]:
                        self.turns[key] = turns
                        self.sources[key] = info
                        self.log(key, STATES[state] + (f' · {len(turns)} 个任务' if turns else ''))
            with self.cond:
                self.windows = {h:s for h,(s,t) in hosts.items()}
                if self.request and time.monotonic() >= self.request_until:
                    self.request = None
                    self.notify()
                minute = int(time.time() // 60)
                if minute != last_minute:
                    last_minute = minute
                    self.notify()
            self.closed.wait(0.19 if fg in hosts else 0.65)

    def status(self, review=0, mistake=0):
        with self.cond:
            return dict(bridge=dict(online=True, service='word-pause', mode='on-submit', popup=self.popup,
                        foreground=self.foreground, request=self.request,
                        pid=os.getpid(), port=self.port, popupOwner=self.popup_owner),
                        sources=self.sources.copy(), events=list(self.events), study=self.study.snapshot(review=review, mistake=mistake))

    def apply(self, action, data):
        if not isinstance(data, dict):
            raise ValueError('数据格式不正确')
        if action == '/preview':
            result = preview(data.get('book'), data.get('start'), data.get('end'),
                           data.get('query',''), data.get('offset',0))
            for item in result.get('items', []):
                starred, tags = self.study._meta(item['id'])
                item.update(starred=starred, user_tags=tags)
            return result
        if action == '/master':
            result = self.study.master(data.get('word', data.get('id')), data.get('version'))
            self.notify()
            return result
        if action == '/unmaster':
            result = self.study.unmaster(data.get('word', data.get('id')))
            self.notify()
            return result
        if action == '/star':
            result = self.study.set_starred(data.get('word', data.get('id')), data.get('starred'))
            self.notify()
            return result
        if action == '/word-tags':
            result = self.study.set_user_tags(data.get('word', data.get('id')), data.get('tags'))
            self.notify()
            return result
        if action == '/extract-text':
            name = data.get('name', '')
            language = data.get('language', 'both')
            text = data.get('text')
            if (not isinstance(name, str) or len(name) > 80
                    or language not in ('both', 'ja', 'en')
                    or not isinstance(text, str) or not text.strip()
                    or len(text.encode('utf-8')) > 1024 * 1024):
                raise ValueError('请检查词书名称、语言和文本内容（文本上限 1 MB）')
            result = self.study.import_playlist(dict(
                name=name.strip() or '文本词书', language=language,
                files=[dict(name='extracted.txt', text=text)]))
            self.notify()
            return result
        if action == '/plan':
            self.study.choose(data.get('book'), data.get('start'), data.get('end'), data.get('shuffle'))
            self.notify()
            return dict(ok=True)
        if action == '/rate':
            seconds = self.study.rate(data.get('id', data.get('word')), data.get('version'), data.get('grade'))
            self.notify()
            return dict(seconds=seconds)
        if action == '/netease':
            result = self.study.import_netease(data)
            self.notify()
            return result
        if action == '/playlist':
            result = self.study.import_playlist(data)
            self.notify()
            return result
        if action == '/playlist-detail':
            return self.study.playlist_detail(data.get('book'))
        if action == '/playlist-delete':
            name = self.study.delete_playlist(data.get('book'))
            self.notify()
            return dict(ok=True, name=name)
        if action == '/priority':
            self.study.set_priority(data.get('book'))
            self.notify()
        elif action == '/priority-filter':
            self.study.set_playlist_filter(
                hide_low=data.get('hide_low'),
                ja=data.get('ja'),
                en=data.get('en'),
            )
            self.notify()
        elif action == '/settings':
            self.study.configure(data)
            self.notify()
        elif action == '/offer':
            key = data.get('source')
            with self.cond:
                if key is not None and (key not in LABELS or self.sources[key]['state'] == 'offline'):
                    raise ValueError('请先打开对应的 Agent')
                if key and not self.study.snapshot()['next']:
                    raise ValueError('暂无新词或到期词')
                self.request = key
                self.request_until = time.monotonic()+120
                self.notify()
        else:
            raise ValueError('未知操作')
        return dict(ok=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    @property
    def app(self):
        return self.server.app

    def local(self, write=False):
        # The server is same-origin only. Do not accept a foreign Host or a simple cross-site POST.
        origin = self.headers.get('Origin')
        return ('http://' + self.headers.get('Host','') == self.app.url
                and origin in (None, self.app.url)
                and (not write or (self.headers.get('X-Word-Pause') == '1'
                     and self.headers.get_content_type() == 'application/json')))

    def headers_for(self, mime, size=None, status=200, extra=None):
        self.send_response(status)
        self.send_header('Content-Type',mime if mime.startswith('audio/') else mime+'; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; media-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'")
        self.send_header('Cross-Origin-Resource-Policy','same-origin')
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        if size is not None:
            self.send_header('Content-Length',str(size))
        self.end_headers()

    def reply(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.headers_for('application/json',len(body),status)
        self.wfile.write(body)

    def do_GET(self):
        if not self.local():
            return self.reply({},403)
        path = urlsplit(self.path).path
        if path == '/health':
            return self.reply(dict(service="word-pause",ok=True,mode="on-submit",pid=os.getpid()))
        if path == '/status':
            try:
                query = parse_qs(urlsplit(self.path).query)
                return self.reply(self.app.status(int(query.get('review',[0])[0]),int(query.get('mistake',[0])[0])))
            except ValueError:
                return self.reply({},400)
        if path == '/events':
            return self.events()
        if path == '/mastered':
            try:
                query = parse_qs(urlsplit(self.path).query)
                page = int(query.get('page', ['0'])[0])
                return self.reply(self.app.study.mastered_page(page))
            except (ValueError, TypeError):
                return self.reply(dict(error='无效页码'), 400)
        if path == '/export':
            query = parse_qs(urlsplit(self.path).query)
            scope = (query.get('scope') or [''])[0]
            fmt = (query.get('format') or [''])[0]
            try:
                body = self.app.study.export(scope, fmt)
            except ValueError as exc:
                return self.reply(dict(error=str(exc)), 400)
            mime = {'csv': 'text/csv', 'anki': 'text/tab-separated-values', 'md': 'text/markdown'}[fmt]
            ext = {'csv': 'csv', 'anki': 'txt', 'md': 'md'}[fmt]
            safe_scope = re.sub(r'[^A-Za-z0-9_-]+', '-', scope).strip('-') or 'export'
            filename = f'wordpause-{safe_scope}-{datetime.now().strftime("%Y-%m-%d")}.{ext}'
            self.headers_for(mime, len(body), extra={
                'Content-Disposition': f'attachment; filename="{filename}"'})
            self.wfile.write(body)
            return
        if path == '/':
            path = '/index.html'
        files = {'/index.html':'text/html','/app.js':'text/javascript','/style.css':'text/css','/mark.svg':'image/svg+xml','/sources.txt':'text/plain'}
        if path not in files:
            return self.reply({},404)
        body = (ROOT / path[1:]).read_bytes()
        self.headers_for(files[path], len(body))
        self.wfile.write(body)

    def events(self):
        self.headers_for("text/event-stream")
        current = -1
        try:
            while not self.app.closed.is_set():
                with self.app.cond:
                    self.app.cond.wait_for(lambda: self.app.changed != current, timeout=10)
                    version = self.app.changed
                if version != current:
                    self.wfile.write(f'data: {version}\n\n'.encode())
                    current = version
                else:
                    self.wfile.write(b': alive\n\n')
                self.wfile.flush()
        except OSError:
            return

    def do_POST(self):
        if not self.local(write=True):
            return self.reply({},403)
        try:
            length = int(self.headers.get('Content-Length', '0'))
            limit = MAX_REQUEST if self.path in ('/playlist', '/netease', '/extract-text') else 1024
            if not 0 < length <= limit:
                raise ValueError('请求大小不正确')
            data = json.loads(self.rfile.read(length))
            if self.path == '/pronounce':
                if not isinstance(data, dict):
                    raise ValueError('数据格式不正确')
                text, lang = self.app.study.pronunciation(
                    data.get('id'), data.get('mode', 'word'), data.get('exampleIndex', 0))
                try:
                    if not self.app.voice:
                        raise RuntimeError('发音服务暂时不可用')
                    mp3 = self.app.voice.mp3(text, lang)
                except (RuntimeError, OSError) as exc:
                    return self.reply(dict(error=str(exc) if isinstance(exc, RuntimeError)
                                           else '发音服务暂时不可用'), 503)
                self.headers_for('audio/mpeg', len(mp3))
                self.wfile.write(mp3)
                return
            result = self.app.apply(self.path, data)
        except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
            return self.reply(dict(error=str(exc)),400)
        except sqlite3.Error:
            return self.reply(dict(error="进度写入失败，请检查磁盘空间"),503)
        self.reply(result)


class LocalServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        if not self.app.closed.is_set():
            self.app.log(None, '本地连接中断')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=4173)
    parser.add_argument('--data-dir',type=Path, default=DATA_DIR)
    parser.add_argument('--open',action='store_true')
    parser.add_argument('--background',action='store_true')
    parser.add_argument('--no-popup',action='store_true',
                        help='Run only the local web study server without Agent popup monitoring.')
    parser.add_argument('--allow-multi',action='store_true',
                        help='Allow multiple popup monitors (not recommended).')
    args = parser.parse_args()
    url = f'http://127.0.0.1:{args.port}'
    open_page = not args.background and (args.open or getattr(sys, 'frozen', False))
    if not args.no_popup and health_ok(url):
        if open_page:
            import webbrowser
            webbrowser.open(url)
        return
    mutex = None
    popup_owner = False
    if not args.no_popup:
        if args.allow_multi:
            popup_owner = True
        else:
            mutex, popup_owner = acquire_popup_mutex()
            if not popup_owner:
                # A previous instance may still be binding the port during startup.
                if wait_for_health(url, seconds=3.0):
                    if open_page:
                        import webbrowser
                        webbrowser.open(url)
                    return
                if not args.background:
                    notify_user(
                        '检测到本机已有另一个「顺手背词」进程在运行，已阻止重复启动桌面弹词窗口，避免中英文双弹窗。\n'
                        '请在任务栏右下角托盘退出旧进程，或在任务管理器结束多余的「顺手背词.exe」。'
                    )
                else:
                    print('WordPause: another popup owner is already running; skipping duplicate monitor.',
                          file=sys.stderr)
                return
    try:
        args.data_dir.mkdir(exist_ok=True,parents=True)
        voice = StableVoice(args.data_dir)
        with LocalServer(('127.0.0.1',args.port), Handler) as server:
            app = Bridge(Study(args.data_dir/'study.sqlite'), url, voice, popup_owner=popup_owner)
            server.app = app
            threading.Thread(target=server.serve_forever, daemon=True).start()
            if popup_owner:
                threading.Thread(target=app.monitor, daemon=True).start()
            try:
                if args.no_popup:
                    if open_page:
                        import webbrowser
                        webbrowser.open(url)
                    print(f'WordPause web server running at {url} (no popup monitor)', flush=True)
                    while not app.closed.is_set():
                        time.sleep(0.5)
                else:
                    from desktop import run
                    run(app, open_page)
            except KeyboardInterrupt:
                pass
            finally:
                app.closed.set()
                voice.stop()
                app.notify()
                server.shutdown()
    finally:
        release_popup_mutex(mutex)


if __name__ == '__main__':
    try:
        main()
    except OSError as exc:
        if not getattr(sys, 'frozen', False):
            raise
        import ctypes
        msg = ('本地端口已被其他程序占用，请关闭占用程序或用 --port 指定端口。'
               if getattr(exc,'winerror',0) == 10048 else '无法启动，请检查本机文件和端口设置。')
        ctypes.windll.user32.MessageBoxW(0, msg, '顺手背词', 16)
        sys.exit(1)
