"""Isolated regression tests. No Agent or real progress database is touched."""
import json
import sqlite3
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from study import Study, DECK, DAYS
from composer import Binding, Surface, placement, Reader, Probe, Target, Pending, resolve
from watchers import Submission, Gate, ZCode, Antigravity, read_source


class Detection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.now = time.time()
        self.file = self.root/'zcode-2026-12-19.jsonl'

    def entry(self, name, key, age=0):
        return json.dumps(dict(timestamp=datetime.fromtimestamp(self.now-age, timezone.utc).isoformat(),
                               event=name,turnId=key)).encode('utf-8')+b'\n'

    def test_log(self):
        z = ZCode(self.root)
        self.file.write_bytes(self.entry('turn.started','stale',500)+self.entry('turn.started','a')+
                              self.entry('turn.started','b')+self.entry('turn.completed','a')+
                              self.entry('model.request.completed','a')+b'not json\n')
        self.assertEqual(z.poll(self.now)[0],{'b'})
        row = self.entry('turn.failed','b')
        with self.file.open('ab') as f:
            f.write(row[:20])
        self.assertEqual(z.poll(self.now)[0],{'b'})
        with self.file.open('ab') as f:
            f.write(row[20:])
        self.assertFalse(z.poll(self.now)[0])
        self.file.write_bytes(self.entry('turn.started','c'))
        self.assertEqual(z.poll(self.now)[0],{'c'})
        (self.root/'zcode-2026-12-20.jsonl').write_bytes(self.entry('turn.cancelled','c')+self.entry('turn.started','d'))
        self.assertEqual(z.poll(self.now)[0],{'d'})
        self.assertFalse(z.poll(self.now+301)[0])
        self.assertEqual(read_source(z,False,0)[2],'offline')

    def test_summary(self):
        path = self.root/'state.db'
        a = Antigravity(path)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE conversation_summaries(conversation_id, last_user_input_time, last_modified_time, status, killed, source, nesting_depth)")
        for i,age in enumerate([0,0,0,400]):
            db.execute("INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?)",
                      (i,'t',datetime.fromtimestamp(self.now-age,timezone.utc).isoformat(' '),
                       'CASCADE_RUN_STATUS_RUNNING',int(i==1),'CORTEX_TRAJECTORY_SOURCE_CLI' if i==2 else '', 0))
        db.commit()
        self.assertEqual(a.poll(self.now)[0],{(0,'t')})
        db.execute("UPDATE conversation_summaries SET status='CASCADE_RUN_STATUS_IDLE'")
        db.commit()
        self.assertFalse(a.poll(self.now)[0])

    def test_agy_send_receipt_before_database(self):
        log,dbfile = self.root/'language_server.log', self.root/'state.db'
        log.write_bytes(b"")
        a=Antigravity(dbfile,log)
        db=sqlite3.connect(dbfile)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE conversation_summaries(conversation_id, last_user_input_time, last_modified_time, status, killed, source, nesting_depth)")
        db.commit()
        g=Gate(self.now-1)
        self.assertFalse(a.poll(self.now)[0])
        stamp=datetime.fromtimestamp(self.now).strftime("I%m%d %H:%M:%S.%f")
        def receipt(cid,ok):
            with log.open("ab") as out:
                out.write((f'{stamp} 1 agentbrowser.go:772] Recorded user message sender window "a" for root_conversation_id="{cid}"\n'
                           f'{stamp} 1 latency_breakdown.go:168] SEND_USER_CASCADE_MESSAGE_LATENCY latency breakdown: map[cascade_id:{cid} status:{ok} total_latency_ms:1]\n').encode())
        receipt("rejected","ERROR")
        self.assertFalse(a.poll(self.now)[0])
        receipt("live","OK")
        live=a.poll(self.now)[0]
        self.assertEqual(g.take(a.inputs,live,True,True,self.now+.02).session,"live")
        stamp=datetime.fromtimestamp(self.now+.004,timezone.utc).isoformat(' ')
        db.execute("INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?)",
                   ('live',stamp,stamp,'CASCADE_RUN_STATUS_RUNNING',0,'',0))
        db.commit()
        for seconds in [1,2,20]:
            active=a.poll(self.now+seconds)[0]
            self.assertEqual(active,live)
            self.assertIsNone(g.take(a.inputs,active,True,True,self.now+seconds))
        db.execute("UPDATE conversation_summaries SET status='CASCADE_RUN_STATUS_IDLE'")
        db.commit()
        self.assertFalse(a.poll(self.now+22)[0])

    def test_legacy(self):
        log = self.root/'language_server.log'
        a = Antigravity(self.root/'missing.db',log)
        log.write_bytes(b'agentbrowser.go:1] Recorded user message\n')
        self.assertFalse(a.poll(self.now)[0])
        with log.open('ab') as f:
            f.write(b'plugins.go:1] tool call\nGetConversationMetadata\n')
        self.assertFalse(a.poll(self.now)[0])
        with log.open('ab') as f:
            f.write(b'agentbrowser.go:1] Recorded user message\n')
        self.assertTrue(a.poll(self.now)[0])
        with log.open('ab') as f:
            f.write(b'provider.go:1] stop hook\n')
        self.assertFalse(a.poll(self.now)[0])

    def test_offer_gate(self):
        g=Gate(100)
        def offer(key,when,fg=True,enabled=True):
            event=Submission("agy",key,"one",when)
            return g.take({key:event},{key},fg,enabled,max(100,when))
        self.assertIsNone(offer('startup',99.5))
        self.assertIsNone(offer('background',101,False))
        self.assertIsNone(offer('background',101))
        self.assertIsNone(offer('paused',102,True,False))
        self.assertEqual(offer('message',103).key,'message')
        self.assertIsNone(offer('message',103))
        self.assertEqual(offer('next',103.2).key,'next')

    def test_zcode_only_desktop_submissions(self):
        z=ZCode(self.root)
        def update(name,key,origin,session):
            r=json.loads(self.entry(name,key))
            r.update(sessionId=session,context={'telemetry.inputOrigin':origin})
            z.event(json.dumps(r).encode(),self.now,0)
        update('turn.started','child','desktop','sess_subagent_7')
        update('turn.started','other','cli','sess_9')
        update('turn.phase.started','phase','desktop','sess_10')
        update('tool.call.started','tool','desktop','sess_10')
        update('model.request.started','model','desktop','sess_10')
        self.assertFalse(z.inputs)
        update('turn.started','turn','desktop','sess_10')
        update('model.request.started','turn','desktop','sess_10')
        self.assertEqual(list(z.inputs),['turn'])
        self.assertEqual(z.inputs['turn'].session,'sess_10')
        update('turn.completed','turn','desktop','sess_10')
        self.assertNotIn('turn',z.turns)

    def test_agy_concurrent_and_repeat(self):
        path=self.root/'db.sqlite'
        db=sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute("CREATE TABLE conversation_summaries(conversation_id,last_user_input_time,last_modified_time,status,killed,source,nesting_depth)")
        a=Antigravity(path)
        g=Gate(self.now-2)
        def write(key,when,child=0):
            stamp=datetime.fromtimestamp(when,timezone.utc).isoformat(' ')
            db.execute("DELETE FROM conversation_summaries WHERE conversation_id=?",(key,))
            db.execute("INSERT INTO conversation_summaries VALUES(?,?,?,?,?,?,?)",(key,stamp,stamp,'CASCADE_RUN_STATUS_RUNNING',0,'',child))
            db.commit()
        def take():
            turns=a.poll(self.now)[0]
            return g.take(a.inputs,turns,True,True,self.now)
        write('old',self.now-60)
        write('child',self.now,1)
        self.assertIsNone(take())
        write('chat',self.now-.5)
        self.assertEqual(take().session,'chat')
        self.assertIsNone(take())
        write('chat',self.now)
        self.assertEqual(take().session,'chat')

    def test_session_switch(self):
        binding=Binding()
        def view(header,uid=1,busy=True):
            return Surface((100,600,700,700),(uid,),header,busy)
        self.assertFalse(binding.accepts(view('B'),'A',False))
        self.assertTrue(binding.accepts(view('A'),'A',False))
        self.assertFalse(binding.accepts(view('B'),'A',False))
        self.assertFalse(binding.accepts(view('A',2),'A',False))
        self.assertFalse(Binding().accepts(view('',busy=False),'',False))
        self.assertTrue(Binding().accepts(view('A',busy=False),'',True))

    def test_agy_raw_composer_parent(self):
        # Chromium can omit non-control groups from FindAll, leaving only
        # the editor and breadcrumbs in the control view.
        reader = Reader.__new__(Reader)
        reader.body = reader.header = None
        reader.last = 0
        reader.ui, reader.u = Mock(), Mock()
        reader.ui.CreatePropertyConditionEx.side_effect = lambda prop, cls, flags: (cls,)
        reader.ui.CreateOrCondition.side_effect = lambda a,b: a+b
        reader.ui.RawViewWalker.GetParentElement.side_effect = lambda n: n.parent
        def node(cls,box,parent=None,name=''):
            n = SimpleNamespace(CurrentClassName=cls,CurrentIsOffscreen=False,CurrentName=name,parent=parent,
                                GetRuntimeId=Mock(),FindAll=Mock())
            n.CurrentBoundingRectangle = SimpleNamespace(left=box[0],top=box[1],right=box[2],bottom=box[3])
            n.GetRuntimeId.return_value = [1,2]
            n.FindAll.return_value.Length = 0
            return n
        box = (301,1286,1070,1368)
        outer = node('surface-composer relative flex',box)
        inner = node('surface-composer-card relative',box,outer)
        wrap = inner
        for _ in range(3):
            wrap = node('relative w-full',box,wrap)
        editor = node('max-h-[300px] rounded-md cursor-text overflow-y-auto',(306,1291,1065,1331),wrap)
        other = node('cursor-text search',(300,80,800,120))
        header = node('px-1.5 h-7 flex items-center min-w-0 overflow-hidden',(411,36,674,64),name='Chat A')
        def find(scope,conditions):
            hits = [n for n in (header,editor,other) if any(c in n.CurrentClassName for c in conditions)]
            return SimpleNamespace(Length=len(hits),GetElement=hits.__getitem__)
        reader.ui.ElementFromHandle.return_value.FindAll.side_effect = find
        job = Target(1,'agy',Submission('agy',1,'id',self.now),time.monotonic())
        probe = Probe(1,'agy',(job,))
        view = reader.read(probe)
        self.assertIsNotNone(view)
        self.assertEqual(view.box,box)
        self.assertEqual(resolve({job:Pending(job)},view,{job:'chata'}),job)
        self.assertIsNone(resolve({job:Pending(job)},view,{job:'chatb'}))
        inner.parent = None
        self.assertFalse(reader.find(probe))

    def test_actual_panes_and_flip(self):
        for area in [(301,1286,1070,1368),(367,1263,1248,1369)]:
            for height in (216,257):
                x,y,w,h=placement((0,0,2560,1392),area,462,height)
                self.assertLessEqual(abs(2*x+w-area[0]-area[2]),1)
                self.assertEqual(y+h-17,area[1]-12)
        self.assertIsNone(placement((0,0,256,200),(10,100,240,140),462,257))
        self.assertGreater(placement((0,0,900,700),(120,80,720,170),462,257)[1],170)


class Learning(unittest.TestCase):
    def setUp(self):
        self.s=Study(':memory:')
        self.addCleanup(self.s.db.close)
        self.now=int(time.time())

    def test_grades(self):
        a, b = DECK[0]['word'], DECK[1]['word']
        self.s.rate(a,0,'again',self.now)
        with self.assertRaises(ValueError):
            self.s.rate(a,0,'known',self.now)
        self.assertEqual(self.s.snapshot(self.now+599)['next']['word'],b)
        self.assertEqual(self.s.snapshot(self.now+600)['next']['word'],a)
        self.assertTrue(self.s.snapshot(self.now)['deck'][0]['trouble'])
        for i,days in enumerate(DAYS,1):
            self.assertEqual(self.s.rate(a,i,'known',self.now),days*86400)
        self.assertFalse(self.s.snapshot(self.now)['deck'][0]['trouble'])
        self.assertEqual(self.s.rate(a,len(DAYS)+1,'hard',self.now),86400)
        self.assertEqual(self.s.snapshot(self.now)['today'],1)

    def test_deck(self):
        for card in DECK:
            self.assertIn(card['word'],card['example'])
            self.s.rate(card['word'],0,'known',self.now)
        self.assertIsNone(self.s.snapshot(self.now)['next'])
        self.assertEqual(self.s.snapshot(self.now+86400)['pending'],len(DECK))

if __name__ == '__main__':
    unittest.main()
