"""Read only runtime states. Never expose identifiers, paths or log lines to clients."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

AGY_DB = Path.home() / ".gemini/antigravity/conversation_summaries.db"
AGY_LOG = Path(os.environ.get("APPDATA", "")) / "Antigravity/logs/language_server.log"
Z_LOGS = Path.home() / ".zcode/cli/log"
LABELS = {"agy": "AGY", "zcode": "ZCode"}


def epoch(s):
    if not isinstance(s, str):
        return 0
    try:
        return datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", s.replace("Z", "+00:00"))).timestamp()
    except (ValueError, OverflowError, OSError):
        return 0


class Tail:
    """Split complete lines in binary mode, including across rotation and partial UTF-8 writes."""
    def __init__(self):
        self.positions = {}

    def lines(self, file, initial=0):
        with file.open('rb') as f:
            st = os.fstat(f.fileno())
            mark = self.positions.get(file)
            if mark is None or mark[0] != st.st_ino or mark[1] > st.st_size:
                start = max(0, st.st_size - initial) if mark is None else 0
                f.seek(start)
                if start:
                    if initial:
                        f.readline()
                    elif start == st.st_size:
                        self.positions[file] = st.st_ino, f.tell()
                        return
            else:
                f.seek(mark[1])
            end = f.tell()
            while end < st.st_size:
                line = f.readline(2**20)
                if not line.endswith(b'\n'):
                    if len(line) < 2**20:
                        break
                    while line and not line.endswith(b'\n'):
                        line = f.readline(2**20)
                    end = f.tell()
                    continue
                end = f.tell()
                yield line
            self.positions[file] = st.st_ino, end


@dataclass(frozen=True)
class Submission:
    source: str
    key: object
    session: str
    at: float


class Antigravity:
    def __init__(self, db=AGY_DB, log=AGY_LOG):
        self.db, self.log = db, log
        self.tail = Tail()
        self.until = 0
        self.fallback_id = 0
        self.inputs = {}
        self.sending = {}
        self.receipts = {}

    def _read_receipts(self, now):
        # Pair a desktop sender with its accepted message. Standalone network
        # traffic, failed sends and background service calls never qualify.
        try:
            for line in self.tail.lines(self.log):
                if b'Recorded user message sender window' in line:
                    cid = re.search(rb'root_conversation_id="([a-zA-Z0-9_-]+)"',line)
                    stamp = re.search(rb'\bI(\d{4} \d\d:\d\d:\d\d\.\d+)',line)
                    if not (cid and stamp):
                        continue
                    when = datetime.strptime(str(datetime.fromtimestamp(now).year)+stamp[1].decode(),
                                              '%Y%m%d %H:%M:%S.%f').timestamp()
                    if abs(now-when)<10:
                        self.sending[cid[1].decode()] = when
                elif b'SEND_USER_CASCADE_MESSAGE_LATENCY' in line:
                    cid = re.search(rb'\bcascade_id:([a-zA-Z0-9_-]+)',line)
                    if not cid:
                        continue
                    session = cid[1].decode()
                    when = self.sending.pop(session,None)
                    if not when or now-when>=10 or not re.search(rb'\bstatus:OK\b',line):
                        continue
                    prev = next((item for item in self.inputs.values() if item.session == session
                                 and abs(when-item.at)<.08 and item.key[1] != 'send'), None)
                    self.receipts[session] = prev or Submission('agy',(session,'send',when),session,when)
        except (OSError,ValueError):
            pass
        self.sending = {k:v for k,v in self.sending.items() if now-v<10}
        self.receipts = {k:v for k,v in self.receipts.items() if now-v.at<45}

    def poll(self, now, launched=0):
        if self.db.is_file():
            self._read_receipts(now)
            cutoff = datetime.fromtimestamp(max(launched - 3, now - 240), timezone.utc).isoformat(' ')
            # Use the indexed time column, exclude CLI conversations, abandoned runs and killed tasks.
            with closing(sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True, timeout=0.25)) as db:
                rows = db.execute("""
                    SELECT conversation_id, last_user_input_time, last_modified_time
                    FROM conversation_summaries WHERE last_modified_time >= ?
                    AND coalesce(nesting_depth,0)=0 AND status = 'CASCADE_RUN_STATUS_RUNNING' AND coalesce(killed,0)=0
                    AND coalesce(source,'') != 'CORTEX_TRAJECTORY_SOURCE_CLI'
                """, (cutoff,)).fetchall()
                inputs = {}
                for cid,stamp,changed in rows:
                    if not (-10 <= now-epoch(changed) < 240):
                        continue
                    current = Submission('agy',(cid,stamp),cid,epoch(stamp))
                    receipt = self.receipts.get(cid)
                    if receipt and abs(receipt.at-current.at)<.08:
                        # Keep the same popup identity after the summary catches up.
                        self.receipts.pop(cid)
                        current = receipt
                    elif receipt and receipt.at > current.at:
                        continue
                    elif receipt:
                        self.receipts.pop(cid)
                    old = next((event for event in self.inputs.values() if event.session==cid
                                and event.key[1]=='send' and abs(event.at-current.at)<.08),None)
                    if old and current.key[1]!='send':
                        current = old
                    inputs[current.key] = current
                for cid,receipt in list(self.receipts.items()):
                    row = db.execute('SELECT last_user_input_time,status,killed,nesting_depth FROM '
                                     'conversation_summaries WHERE conversation_id=?',(cid,)).fetchone()
                    if row and (row[3] or (epoch(row[0])>=receipt.at-.08 and
                               (row[1] != 'CASCADE_RUN_STATUS_RUNNING' or row[2]))):
                        self.receipts.pop(cid)
                        continue
                    inputs[receipt.key] = receipt
            self.inputs = inputs
            return set(inputs), "会话提交"
        # Older client builds may only expose the language server log.
        for line in self.tail.lines(self.log):
            if b'agentbrowser.go:' in line and b'Recorded user message' in line:
                self.fallback_id += 1
                self.until = now + 45
                m = re.search(rb'root_conversation_id="([a-zA-Z0-9_-]+)"', line)
                self.inputs = {self.fallback_id:Submission('agy',self.fallback_id,
                               m[1].decode() if m else '', now)}
            elif b'http_helpers.go:' in line and b'streamGenerateContent' in line and self.until > now:
                self.until = now + 45
            elif b'provider.go:' in line and b'stop hook' in line:
                self.until = 0
        return ({self.fallback_id} if self.until > now else set()), "日志估计"


class ZCode:
    """A turn can outlive a day, a model call or another concurrent turn."""
    starts = {'turn.started', 'model.request.started', 'tool.call.started', 'turn.phase.started'}
    updates = {'model.request.completed', 'tool.call.completed', 'model.retry.scheduled',
               'ttft.model.first_content', 'turn.phase.completed'}
    ends = {'turn.completed', 'turn.cancelled', 'turn.canceled', 'turn.failed',
            'turn.interrupted', 'turn.aborted', 'turn.stopped', 'turn.ended'}
    ttl = 300

    def __init__(self, folder=Z_LOGS):
        self.folder = folder
        self.tail = Tail()
        self.turns = {}
        self.inputs = {}

    def event(self, line, now, launched):
        if b'"turnId"' not in line:
            return
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(row, dict):
            return
        event, key = row.get('event'), row.get('turnId')
        if not isinstance(event, str) or not isinstance(key, str) or not key:
            return
        stamp = epoch(row.get('timestamp'))
        if stamp < max(now-self.ttl, launched-3) or stamp > now+10:
            return
        session = row.get('sessionId')
        if isinstance(session, str) and session.startswith('sess_subagent'):
            return
        if event == 'turn.started' and isinstance(session,str) and session:
            context = row.get('context')
            # Desktop turns carry an explicit origin. Retries, children and CLI requests cannot offer cards.
            if isinstance(context,dict) and context.get('telemetry.inputOrigin') == 'desktop':
                self.inputs[key] = Submission('zcode',key,session,stamp)
        if event in self.ends:
            self.turns.pop(key, None)
        elif event in self.starts or (key in self.turns and event in self.updates):
            self.turns[key] = stamp

    def poll(self, now, launched=0):
        files = sorted(self.folder.glob('zcode-????-??-??.jsonl'))[-2:]
        if not files:
            raise FileNotFoundError
        for path in files:
            if path.stat().st_mtime < now-self.ttl:
                continue
            for line in self.tail.lines(path, 8*1024*1024):
                self.event(line, now, launched)
        self.tail.positions = {k:v for k,v in self.tail.positions.items() if k in files}
        self.turns = {k:v for k,v in self.turns.items() if v >= max(now-self.ttl, launched-3)}
        self.inputs = {k:s for k,s in self.inputs.items() if k in self.turns}
        return set(self.turns), "任务日志"


def read_source(watcher, handle, launched):
    if not handle:
        return set(), "未打开", "offline"
    try:
        active, kind = watcher.poll(time.time(), launched)
        return active, kind, "working" if active else "idle"
    except (OSError, sqlite3.Error, ValueError):
        return set(), "暂时无法读取状态", "unavailable"


class Gate:
    """Consume each real input on first observation, even when its app is in the background."""
    def __init__(self, started=None):
        self.started = time.time() if started is None else started
        self.seen = {}

    def take(self, records, active, foreground, enabled, now):
        self.seen = {k:t for k,t in self.seen.items() if now-t < 60}
        fresh = []
        for k, event in records.items():
            if k not in active or k in self.seen:
                continue
            self.seen[k] = now
            if enabled and foreground and self.started <= event.at <= now+1 and now-event.at < 10:
                fresh.append(event)
        return max(fresh, key=lambda event:event.at, default=None)
