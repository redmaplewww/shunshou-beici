"""Read only the foreground conversation controls. No key capture or application input."""
from __future__ import annotations

import re
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import comtypes

from watchers import AGY_DB, Submission

Z_INDEX = Path.home()/'.zcode/v2/tasks-index.sqlite'


def normalize(value):
    return re.sub(r'\s+', '', value or '').casefold()


def session_title(event):
    """Local comparison only. Titles are never logged, sent to the page or persisted."""
    if not event or not event.session:
        return ''
    if event.source == 'agy':
        file, sql = AGY_DB, 'SELECT title FROM conversation_summaries WHERE conversation_id=?'
    else:
        file, sql = Z_INDEX, 'SELECT title FROM tasks WHERE task_id=? AND deleted=0 LIMIT 1'
    try:
        with closing(sqlite3.connect(file.as_uri()+'?mode=ro', uri=True, timeout=.08)) as db:
            row = db.execute(sql,(event.session,)).fetchone()
        return normalize(row[0]) if row else ''
    except (OSError, sqlite3.Error):
        return ''


@dataclass(frozen=True)
class Target:
    window: int
    source: str
    event: Submission | None
    created: float


@dataclass(frozen=True)
class Surface:
    box: tuple
    identity: tuple
    caption: str
    busy: bool


class Binding:
    """Bind to the submitted session and never transfer a visible card to another chat."""
    def __init__(self):
        self.initial = None
        self.title = ''

    def accepts(self, view, expected, manual):
        matched = bool(expected and view.caption and expected in view.caption)
        if not manual:
            if expected and view.caption and not matched:
                return False
            if not matched and not view.busy:
                return False
        if self.initial:
            if self.initial.identity != view.identity:
                return False
            if self.title and view.caption != self.title and not matched:
                return False
        else:
            self.initial = view
        self.title = view.caption
        return True


def placement(bounds, box, width, height, scale=1.0):
    """Keep the visible frame centred on the composer, leaving its typing area free."""
    left,top,right,bottom = bounds
    x1,y1,x2,y2 = box
    if (x2 <= left or x1 >= right or y1 >= bottom or y2 <= top or
            width > right-left or height > bottom-top):
        return None
    x = min(right-width,max(left,round((x1+x2-width)/2)))
    # Qt includes 17 px of transparent shadow below the card.
    y = y1-height + round(5*scale)
    if y < top:
        y = y2 + round(2*scale)
    if y < top or y+height > bottom:
        return None
    return x,y,width,height


class Reader:
    """COM objects live on a worker thread, away from the Qt message loop."""
    def __init__(self):
        from comtypes import client
        try:
            from comtypes.gen import UIAutomationClient as u
        except ImportError:
            u = client.GetModule('UIAutomationCore.dll')
        self.u = u
        self.ui = client.CreateObject(u.CUIAutomation, interface=u.IUIAutomation)
        self.body = self.header = None
        self.last = 0

    @staticmethod
    def rect(node):
        r = node.CurrentBoundingRectangle
        return r.left,r.top,r.right,r.bottom

    def find(self, target):
        u,ui = self.u,self.ui
        def prefix(value):
            return ui.CreatePropertyConditionEx(u.UIA_ClassNamePropertyId,value,2)

        root = ui.ElementFromHandle(target.window)
        if target.source == 'agy':
            # Chromium sometimes omits the non-control composer groups from
            # FindAll. The visible editor is still exposed as a combo box.
            body = ui.CreateOrCondition(prefix('surface-composer '),prefix('cursor-text'))
            title = prefix('px-1.5 h-7 flex items-center min-w-0 overflow-hidden')
        else:
            body = ui.CreateOrCondition(prefix('chat-composer-input-surface'),
                    ui.CreatePropertyCondition(u.UIA_ControlTypePropertyId,u.UIA_EditControlTypeId))
            title = prefix('flex min-w-12 max-w-100')
        nodes = root.FindAll(u.TreeScope_Descendants,ui.CreateOrCondition(body,title))
        areas,heads = {},[]
        for i in range(nodes.Length):
            node = nodes.GetElement(i)
            if node.CurrentIsOffscreen:
                continue
            cls = node.CurrentClassName or ''
            if cls.startswith(('px-1.5','flex min-w-12')):
                heads.append(node)
                continue
            if target.source == 'agy':
                # Only accept the actual outer composer, never an unrelated
                # editor, the nested surface-composer-card or a search box.
                for _ in range(10):
                    if not node or 'surface-composer' in (node.CurrentClassName or '').split():
                        break
                    node = ui.RawViewWalker.GetParentElement(node)
                if not node or 'surface-composer' not in (node.CurrentClassName or '').split() or node.CurrentIsOffscreen:
                    continue
            if target.source=='zcode' and node.CurrentControlType==u.UIA_EditControlTypeId:
                if not ('overflow-y-auto' in cls or 'min-h-10' in cls):
                    continue
                for _ in range(8):
                    node = ui.RawViewWalker.GetParentElement(node)
                    if not node or 'chat-composer-input-surface' in (node.CurrentClassName or ''):
                        break
                if not node or 'chat-composer-input-surface' not in (node.CurrentClassName or ''):
                    continue
            box = self.rect(node)
            if box[2]-box[0]>=190 and box[3]-box[1]>=26:
                areas[box] = node
        if len(areas)>1:
            focus=ui.GetFocusedElement()
            if not focus:
                return False
            l,t,r,b=self.rect(focus)
            areas={k:v for k,v in areas.items() if k[0] <= (l+r)/2 <= k[2] and k[1] <= (t+b)/2 <= k[3]}
        if len(areas)!=1:
            return False
        box,self.body = next(iter(areas.items()))
        headers = [n for n in heads if self.rect(n)[1]<box[1] and self.rect(n)[0]<box[2]]
        self.header = max(headers,key=lambda n:self.rect(n)[0],default=None)
        self.last = time.monotonic()
        return True

    def read(self, target):
        if not self.body or time.monotonic()-self.last>1.6:
            if not self.find(target):
                self.body=None
                return None
        if self.body.CurrentIsOffscreen:
            self.body = None
            return None
        caption = normalize(self.header.CurrentName) if self.header else ''
        box = self.rect(self.body)
        buttons = self.body.FindAll(self.u.TreeScope_Descendants,self.ui.CreatePropertyCondition(
            self.u.UIA_ControlTypePropertyId,self.u.UIA_ButtonControlTypeId))
        busy = False
        for i in reversed(range(buttons.Length)):
            button = buttons.GetElement(i)
            if self.rect(button)[2] < box[2]-100:
                continue
            if re.match(r'(?:cancel|stop|interrupt|停止|中断|取消生成)',normalize(button.CurrentName)):
                busy = True
                break
        return Surface(box,tuple(self.body.GetRuntimeId()),caption,busy)


@dataclass(frozen=True)
class Probe:
    window: int
    source: str
    jobs: tuple


@dataclass
class Pending:
    """A confirmed card belongs to one submitted turn, even across focus changes."""
    job: Target
    card: dict | None = None
    last: Surface | None = None
    touched: bool = False

    def match(self, view, expected):
        if not self.job.event:
            if not self.last:
                return 5
            return 5 if (self.last.identity == view.identity and self.last.caption == view.caption) else 0
        # A reopened tab can have a different UIA runtime ID. Use its current
        # session title, or the observed caption if the DB title is missing.
        title = expected or (self.last.caption if self.last else '')
        if title and view.caption:
            if title == view.caption:
                return 4
            if title in view.caption:
                return 3
            return 0
        if not view.busy:
            return 0
        if not self.last:
            return 2
        if self.last.identity != view.identity or self.last.caption != view.caption:
            return 0
        return 1

    @property
    def keep(self):
        return self.card is not None and self.job.event is not None and not self.touched


def resolve(pending, view, titles):
    """Never guess between multiple indistinguishable chats in the same window."""
    if not view:
        return None
    scores = [(entry.match(view,titles.get(job,'')),job) for job,entry in pending.items()]
    best = max((score for score,_ in scores),default=0)
    winners = [job for score,job in scores if score == best and score]
    if len(winners)==1:
        return winners[0]
    # Only a fresh submission can disambiguate identical visible titles.
    new = [j for j in winners if not pending[j].last]
    if len(new)==1:
        return new[0]
    same = [j for j in winners if pending[j].last and pending[j].last.identity == view.identity]
    return same[0] if len(same)==1 else None


class Locator:
    """One UIA scan for all pending turns in the foreground window, only while needed."""
    def __init__(self):
        self.wake = threading.Event()
        self.job = self.result = None
        threading.Thread(target=self._loop,daemon=True,name='word-pause-composer').start()

    def select(self, probe):
        if probe != self.job:
            self.result = None
            self.job = probe
            self.wake.set()
        return self.job

    def _loop(self):
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
        current = reader = None
        while True:
            probe = self.job
            if probe is None:
                reader = current = None
                self.wake.wait()
                self.wake.clear()
                continue
            if current is not probe:
                current, reader = probe, None
                titles, last_titles = {}, 0
            view = None
            try:
                if reader is None:
                    reader = Reader()
                view = reader.read(probe)
                if view and time.monotonic()-last_titles>.75:
                    titles = {j:session_title(j.event) for j in probe.jobs}
                    last_titles = time.monotonic()
            except (OSError,comtypes.COMError,ValueError,AttributeError,ImportError,RuntimeError):
                reader, view = None, None
            if self.job is probe:
                self.result = (probe,view,titles,time.monotonic())
            self.wake.wait(.18 if view else .12)
            self.wake.clear()
