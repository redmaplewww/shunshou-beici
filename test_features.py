"""Feature acceptance tests for WordPause (REQ-01..REQ-06).

All tests run against :memory: or temporary directories. The real user database
under %LOCALAPPDATA%\\WordPause is never opened.
"""
from __future__ import annotations

import csv
import io
import json
import os
import py_compile
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from datetime import date, datetime, time, timedelta
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

from bridge import Bridge, Handler
from desktop import MODE_LABELS, Card
from playlist import extract
from study import (BOOKS, DECK, Study, answer_correct, card_examples,
                   cloze_sentence, preview)

ROOT = Path(__file__).resolve().parent


class FeatureBase(unittest.TestCase):
    def setUp(self):
        self.s = Study(':memory:')
        self.addCleanup(self.s.db.close)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.port = self.server.server_address[1]
        self.url = f'http://127.0.0.1:{self.port}'
        self.bridge = Bridge(self.s, self.url, popup_owner=False)
        self.server.app = self.bridge
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.opener = build_opener(ProxyHandler({}))
        self.now = 1700000000  # 2023-11-15 06:13:20 +08:00, same calendar day mid-morning

    def tearDown(self):
        self.bridge.closed.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def http(self, method, path, data=None):
        headers = {'Origin': self.url}
        body = None
        if data is not None:
            body = json.dumps(data, ensure_ascii=False).encode('utf-8')
            headers.update({
                'Content-Type': 'application/json',
                'X-Word-Pause': '1',
                'Content-Length': str(len(body)),
            })
        request = Request(self.url + path, data=body, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.status, response.headers, response.read()
        except HTTPError as exc:
            return exc.code, exc.headers, exc.read()


class TC01Mastered(FeatureBase):
    def test_tc01_master_unmaster_and_migration(self):
        w1, w2 = DECK[0]['word'], DECK[1]['word']
        self.s.rate(w1, 0, 'again', self.now)
        # w1 is now a trouble word with version 1.
        self.assertEqual(self.s.db.execute(
            'SELECT version, trouble FROM cards WHERE word=?', (w1,)).fetchone()[:2], (1, 1))

        result = self.s.master(w1, 1, now=self.now + 1)
        self.assertTrue(result['ok'])
        row = self.s.db.execute(
            'SELECT mastered, trouble, version FROM cards WHERE word=?', (w1,)).fetchone()
        self.assertEqual(tuple(row), (1, 0, 2))
        self.assertEqual(self.s.db.execute(
            "SELECT count(*) FROM answers WHERE word=? AND grade='mastered'", (w1,)).fetchone()[0], 1)
        revision = self.s.revision

        # Stale version is rejected.
        with self.assertRaises(ValueError):
            self.s.master(w1, 1, now=self.now + 2)
        with self.assertRaises(ValueError):
            self.s.master('not-a-word', 0)

        snap = self.s.snapshot(self.now + 700)
        self.assertEqual(snap['masteredCount'], 1)
        self.assertEqual([c['id'] for c in snap['masteredList']], [w1])
        self.assertNotIn(w1, [c['id'] for c in snap['deck']])
        self.assertNotIn(w1, [c['id'] for c in snap['mistakes']])
        self.assertNotEqual(snap['next']['id'], w1)
        self.assertEqual(snap['pending'], 0)
        self.assertEqual(snap['trouble'], 0)
        listed = self.s.mastered_page(0)
        self.assertEqual(listed['count'], 1)
        self.assertEqual(listed['items'][0]['id'], w1)

        # Restore learning.
        self.s.unmaster(w1, now=self.now + 800)
        row = self.s.db.execute(
            'SELECT mastered, version FROM cards WHERE word=?', (w1,)).fetchone()
        self.assertEqual(tuple(row), (0, 3))
        restored = self.s.snapshot(self.now + 900)
        self.assertEqual(restored['masteredCount'], 0)
        self.assertEqual(restored['masteredList'], [])
        self.assertEqual(restored['pending'], 1)
        self.assertEqual(restored['next']['id'], w1)
        self.assertIn(w1, [c['id'] for c in restored['deck']])
        self.assertGreater(self.s.revision, revision)

        # HTTP endpoints.
        status, headers, body = self.http('GET', '/status')
        self.assertEqual(status, 200)
        study = json.loads(body)['study']
        word = study['next']['id']
        version = study['next']['version']
        status, _, body = self.http('POST', '/master', {'word': word, 'version': version})
        self.assertEqual(status, 200, body)
        self.assertTrue(json.loads(body)['ok'])
        status, _, body = self.http('GET', '/mastered?page=0')
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data['count'], 1)
        self.assertEqual(data['items'][0]['id'], word)
        # Stale version over HTTP -> 400.
        status, _, _ = self.http('POST', '/master', {'word': word, 'version': version})
        self.assertEqual(status, 400)
        status, _, body = self.http('POST', '/unmaster', {'word': word})
        self.assertEqual(status, 200)
        status, _, body = self.http('GET', '/mastered?page=0')
        self.assertEqual(json.loads(body)['count'], 0)
        status, _, _ = self.http('GET', '/mastered?page=-1')
        self.assertEqual(status, 400)

        # Legacy database without the mastered column is migrated automatically.
        with tempfile.TemporaryDirectory() as root:
            db_path = Path(root) / 'legacy.sqlite'
            legacy = sqlite3.connect(db_path)
            legacy.executescript("""
                CREATE TABLE cards (
                  word TEXT PRIMARY KEY, stage INTEGER, due INTEGER, mistakes INTEGER,
                  trouble INTEGER, streak INTEGER, version INTEGER);
                INSERT INTO cards VALUES ('abandon', 2, 1700000000, 1, 0, 2, 4);
            """)
            legacy.commit()
            legacy.close()
            migrated = Study(db_path)
            try:
                columns = {row['name'] for row in migrated.db.execute('PRAGMA table_info(cards)')}
                self.assertIn('mastered', columns)
                self.assertEqual(migrated.db.execute(
                    "SELECT mastered, version FROM cards WHERE word='abandon'").fetchone()[:2], (0, 4))
                legacy_state = migrated.snapshot(self.now)
                self.assertEqual(legacy_state['masteredCount'], 0)
                self.assertIn('masteredList', legacy_state)
            finally:
                migrated.db.close()


class TC02TagsAndStar(FeatureBase):
    def test_tc02_star_and_custom_tags(self):
        word = DECK[0]['word']
        result = self.s.set_starred(word, True)
        self.assertTrue(result['ok'])
        snap = self.s.snapshot(self.now)
        self.assertEqual(snap['starredCount'], 1)
        self.assertIs(snap['next']['starred'], True)
        self.assertEqual(snap['next']['user_tags'], [])

        # Playlist cards expose starred/user_tags through playlist_detail and _card.
        book = self.s.import_playlist(dict(
            name='Tags', language='both',
            files=[dict(name='tags.json', text=json.dumps([
                dict(title='Song', lyrics='明日の世界へ希望を抱いて歩く abandon and amorphous')]))]))
        cards = {c['word']: c for c in self.s.priority_cards.values()}
        target = cards['abandon']['id']
        self.s.set_starred(target, True)
        self.assertEqual(self.s.set_user_tags(word, ['易混', ' 易混 ', '', '常用'])['tags'], ['易混', '常用'])
        tagged = self.s.set_user_tags(target, ['易混', ' 易混 ', '', '常用'])
        self.assertEqual(tagged['tags'], ['易混', '常用'])
        detail = self.s.playlist_detail(book['id'])
        detail_card = next(c for c in detail['cards'] if c['id'] == target)
        self.assertIs(detail_card['starred'], True)
        self.assertEqual(detail_card['user_tags'], ['易混', '常用'])

        snap = self.s.snapshot(self.now)
        self.assertEqual(snap['starredCount'], 2)
        self.assertEqual(snap['userTags'], ['易混', '常用'])

        # Truncation rules.
        many = self.s.set_user_tags(word, [f't{i}' for i in range(10)])
        self.assertEqual(len(many['tags']), 8)
        self.assertEqual(many['tags'], [f't{i}' for i in range(8)])
        long_tag = self.s.set_user_tags(word, ['x' * 30])
        self.assertEqual(len(long_tag['tags'][0]), 16)

        # Validation.
        with self.assertRaises(ValueError):
            self.s.set_starred(word, 'yes')
        with self.assertRaises(ValueError):
            self.s.set_starred('', True)
        with self.assertRaises(ValueError):
            self.s.set_user_tags(word, 'not-a-list')
        with self.assertRaises(ValueError):
            self.s.set_user_tags(word, [1, 2])
        with self.assertRaises(ValueError):
            self.s.set_user_tags(None, ['x'])

        # preview() includes the two metadata keys for every item.
        preview_page = preview('dev', 1, 5)
        self.assertTrue(all('starred' in item and 'user_tags' in item for item in preview_page['items']))
        status, _, body = self.http(
            'POST', '/preview', dict(book='dev', start=1, end=5))
        self.assertEqual(status, 200)
        preview_items = json.loads(body)['items']
        first = next(item for item in preview_items if item['id'] == word)
        self.assertIs(first['starred'], True)

        # HTTP endpoints.
        status, _, body = self.http('POST', '/star', {'word': target, 'starred': False})
        self.assertEqual(status, 200)
        self.assertFalse(json.loads(body)['starred'])
        status, _, _ = self.http('POST', '/star', {'word': target, 'starred': 'nope'})
        self.assertEqual(status, 400)
        status, _, body = self.http(
            'POST', '/word-tags', {'word': target, 'tags': ['易混', ' 易混 ', '', '常用']})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)['tags'], ['易混', '常用'])
        status, _, _ = self.http('POST', '/word-tags', {'word': target, 'tags': 'bad'})
        self.assertEqual(status, 400)
        status, _, _ = self.http('POST', '/word-tags', {'word': target, 'tags': [3]})
        self.assertEqual(status, 400)


class TC03GoalHeatmapForecast(FeatureBase):
    def test_tc03_daily_goal_study_mode_heatmap_forecast(self):
        with tempfile.TemporaryDirectory() as root:
            db_path = Path(root) / 'settings.sqlite'
            s = Study(db_path)
            try:
                s.configure({'daily_goal': 30, 'study_mode': 'spell'})
                self.assertEqual(s.snapshot(self.now)['dailyGoal'], 30)
                self.assertEqual(s.snapshot(self.now)['studyMode'], 'spell')
            finally:
                s.db.close()
            s = Study(db_path)
            try:
                snap = s.snapshot(self.now)
                self.assertEqual(snap['dailyGoal'], 30)
                self.assertEqual(snap['studyMode'], 'spell')
                self.assertTrue(snap['settings']['auto'])
                for bad in ({'daily_goal': 0}, {'daily_goal': 999}, {'daily_goal': 'x'},
                            {'daily_goal': True}, {'study_mode': 'bad'}, {'study_mode': None},
                            {'study_mode': 1}, {'unknown': 1}, {}, {'motion': 1}):
                    with self.assertRaises(ValueError):
                        s.configure(bad)
            finally:
                s.db.close()

        # Heatmap: always 84 ascending days, last item is today, distinct words counted.
        w1, w2 = DECK[0]['word'], DECK[1]['word']
        self.s.rate(w1, 0, 'again', self.now)
        self.s.rate(w2, 0, 'known', self.now)
        snap = self.s.snapshot(self.now)
        self.assertEqual(len(snap['heatmap']), 84)
        days = [item['day'] for item in snap['heatmap']]
        self.assertEqual(days, sorted(days))
        self.assertEqual(days[-1], date.fromtimestamp(self.now).isoformat())
        self.assertEqual(snap['heatmap'][-1]['count'], 2)
        self.assertTrue(all(isinstance(item['count'], int) for item in snap['heatmap']))

        # Forecast: exact buckets for overdue/today, tomorrow and day +3, excluding mastered.
        s2 = Study(':memory:')
        self.addCleanup(s2.db.close)
        today = date.fromtimestamp(self.now)
        a, b, c, d, e = (DECK[i]['word'] for i in range(5))
        s2.rate(a, 0, 'again', self.now)                    # due today + 600s -> bucket 0
        s2.rate(b, 0, 'again', self.now - 2 * 86400)        # overdue -> bucket 0
        s2.rate(c, 0, 'hard', self.now)                     # due tomorrow -> bucket 1
        s2.rate(d, 0, 'known', self.now + 2 * 86400)        # due day +3 -> bucket 3
        s2.master(e, 0, now=self.now)                       # mastered -> excluded
        fc = s2.snapshot(self.now)['forecast']
        self.assertEqual(len(fc), 7)
        self.assertEqual([item['day'] for item in fc],
                         [(today + timedelta(days=i)).isoformat() for i in range(7)])
        self.assertTrue(all(isinstance(item['label'], str) and item['label'] for item in fc))
        self.assertEqual(fc[0]['count'], 2)
        self.assertEqual(fc[1]['count'], 1)
        self.assertEqual(fc[2]['count'], 0)
        self.assertEqual(fc[3]['count'], 1)
        self.assertEqual(sum(item['count'] for item in fc), 4)
        self.assertEqual(fc[0]['label'], '今天')
        self.assertEqual(fc[1]['label'], '明天')


class TC04ModesAndDesktop(unittest.TestCase):
    def test_tc04_answer_and_cloze_helpers(self):
        # English: ignore case and surrounding whitespace; empty input never scores.
        en = {'word': 'Abandon', 'lang': 'en'}
        self.assertTrue(answer_correct(en, ' abandon '))
        self.assertTrue(answer_correct(en, 'ABANDON'))
        self.assertFalse(answer_correct(en, 'abandons'))
        self.assertFalse(answer_correct(en, ''))
        self.assertFalse(answer_correct(en, '   '))
        self.assertFalse(answer_correct(en, None))

        # Japanese: accepts kanji headword or kana reading, strips 〜～ and NFKC normalizes.
        ja = {'word': '明日', 'ipa': 'あした', 'lang': 'ja'}
        self.assertTrue(answer_correct(ja, '明日'))
        self.assertTrue(answer_correct(ja, 'あした'))
        self.assertTrue(answer_correct(ja, ' あした '))
        self.assertTrue(answer_correct(ja, '〜明日〜'))
        self.assertTrue(answer_correct(ja, '～あした～'))
        self.assertTrue(answer_correct({'word': '明日', 'ipa': 'アシタ', 'lang': 'ja'}, 'アシタ'))
        self.assertFalse(answer_correct(ja, 'あす'))
        self.assertFalse(answer_correct(ja, ''))

        # Cloze: match slice first, then case-insensitive word-boundary fallback.
        self.assertEqual(
            cloze_sentence({'word': 'abandon', 'lang': 'en', 'example': 'I abandon it', 'match': [2, 9]}),
            'I ______ it')
        self.assertEqual(
            cloze_sentence({'word': 'abandon', 'lang': 'en', 'example': 'We ABANDON it'}),
            'We ______ it')
        self.assertIsNone(
            cloze_sentence({'word': 'abandon', 'lang': 'en', 'example': 'abandonment is here'}))
        self.assertEqual(
            cloze_sentence({'word': '明日', 'lang': 'ja', 'example': '明日の世界へ歩く'}),
            '______の世界へ歩く')
        self.assertIsNone(cloze_sentence({'word': 'abandon', 'lang': 'en', 'example': ''}))

        # Example list normalisation keeps compatibility with legacy example/match/track.
        card = {'word': 'abandon', 'lang': 'en', 'example': 'abandon it', 'match': [0, 7], 'track': 'T'}
        self.assertEqual(card_examples(card), [dict(text='abandon it', match=[0, 7], track='T')])
        self.assertEqual(len(card_examples({'word': 'x', 'example': 'x', 'examples': [
            {'text': f'line {i}', 'match': [0, 1], 'track': 'S'} for i in range(8)]})), 5)

    def test_tc04_desktop_four_modes_and_default_no_focus(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        calls = []

        class StudyPrefs:
            study_mode = 'normal'

        class FakeApp:
            study = StudyPrefs()
            voice = None

            def apply(self, action, data):
                calls.append((action, data))
                return {'ok': True}

            def log(self, *args):
                pass

        class FakeController:
            hwnd = 0
            owner = 1
            source = 'agy'
            app = FakeApp()

            def touch(self):
                pass

            def position(self):
                pass

            def dismiss(self):
                calls.append(('dismiss', None))

        card = Card(FakeController())
        self.addCleanup(card.deleteLater)
        self.assertTrue(card.windowFlags() & Qt.WindowDoesNotAcceptFocus)
        data = dict(
            id='demo:1', word='abandon', ipa='/əˈbændən/', pos='v.', meaning='放弃',
            example='Never abandon hope.', gloss='放弃；抛弃', book='Demo', lang='en',
            version=0, intervals=[600, 86400, 86400], starred=False,
            user_tags=['易混'], level_tags=['CET-4'], track='Song',
            examples=[
                dict(text='Never abandon hope.', match=[6, 13], track='Song'),
                dict(text='We abandon the plan.', match=[3, 10], track='Song 2'),
            ],
        )
        card.load(data, 'agy', False)
        card.show()
        app.processEvents()
        self.assertEqual(card.mode, 'normal')
        self.assertEqual(MODE_LABELS['normal'], '看')
        self.assertTrue(card.windowFlags() & Qt.WindowDoesNotAcceptFocus)
        self.assertTrue(card.term.isVisible())
        self.assertFalse(card.practice.isVisible())
        self.assertTrue(card.reveal.isVisible())

        card.set_mode('spell')
        app.processEvents()
        self.assertEqual(card.mode, 'spell')
        self.assertFalse(card.term.isVisible())
        self.assertTrue(card.practice.isVisible())
        self.assertTrue(card.translation.isVisible())
        card.answer.setText('  ABANDON ')
        card.check_answer()
        app.processEvents()
        self.assertTrue(card.checked)
        self.assertIn('abandon', card.verdict.text())
        self.assertTrue(card.term.isVisible())
        self.assertTrue(card.grades.isVisible())

        card.set_mode('dictation')
        app.processEvents()
        self.assertEqual(card.mode, 'dictation')
        self.assertFalse(card.term.isVisible())
        self.assertFalse(card.translation.isVisible())
        self.assertTrue(card.play.isVisible())

        card.set_mode('cloze')
        app.processEvents()
        self.assertEqual(card.mode, 'cloze')
        self.assertTrue(card.sample.isVisible())
        self.assertIn('______', card.sample.text())
        card.step_example(1)
        app.processEvents()
        self.assertIn('plan', card.sample.text())
        self.assertFalse(card.checked)

        card.set_mode('normal')
        app.processEvents()
        self.assertEqual(card.mode, 'normal')
        self.assertTrue(card.term.isVisible())
        self.assertFalse(card.practice.isVisible())
        self.assertTrue(card.windowFlags() & Qt.WindowDoesNotAcceptFocus)

        card.toggle_star()
        self.assertEqual(calls[-1][0], '/star')
        self.assertEqual(calls[-1][1], {'word': 'demo:1', 'starred': True})
        self.assertEqual(card.star.text(), '★')
        card.hide()


class TC05ExtractAndExport(FeatureBase):
    def test_tc05_extract_text_and_exports(self):
        text = '明日の世界へ希望を抱いて歩く abandon and amorphous'
        status, _, body = self.http('POST', '/extract-text', {
            'name': 'Text Book', 'language': 'both', 'text': text})
        self.assertEqual(status, 200, body)
        book = json.loads(body)
        for key in ('id', 'name', 'count', 'tracks', 'missing'):
            self.assertIn(key, book)
        self.assertEqual(book['name'], 'Text Book')
        self.assertEqual(book['tracks'], 1)
        self.assertEqual(book['missing'], [])
        self.assertGreaterEqual(book['count'], 4)
        detail = self.s.playlist_detail(book['id'])
        words = {c['word'] for c in detail['cards']}
        self.assertIn('abandon', words)
        self.assertIn('明日', words)

        # Validation failures.
        for payload in (
            {'name': 'Empty', 'language': 'en', 'text': '   '},
            {'name': 'Empty', 'language': 'en', 'text': ''},
            {'name': 'Bad', 'language': 'fr', 'text': 'abandon'},
            {'name': 'x' * 81, 'language': 'en', 'text': 'abandon'},
            {'name': 'Big', 'language': 'en', 'text': 'a' * (1024 * 1024 + 1)},
        ):
            status, _, _ = self.http('POST', '/extract-text', payload)
            self.assertEqual(status, 400, payload.get('name'))

        # Prepare one word per export scope.
        cards = {c['word']: c for c in self.s.priority_cards.values()}
        trouble = cards['abandon']
        starred = cards['amorphous']
        mastered = cards['明日']
        status, _, _ = self.http('POST', '/rate', {
            'word': trouble['id'], 'version': 0, 'grade': 'again'})
        self.assertEqual(status, 200)
        status, _, _ = self.http('POST', '/star', {'word': starred['id'], 'starred': True})
        self.assertEqual(status, 200)
        status, _, _ = self.http('POST', '/master', {
            'word': mastered['id'], 'version': 0})
        self.assertEqual(status, 200)

        playlist_words = {c['word'] for c in detail['cards']}
        all_words = playlist_words | {c['word'] for c in self.s.current.values()}
        self.assertTrue({'abandon', 'amorphous', '明日'} <= playlist_words)
        all_count = self.s.snapshot()['total']
        scopes = {
            'mistakes': ({'abandon'}, 1),
            'starred': ({'amorphous'}, 1),
            'mastered': ({'明日'}, 1),
            'all': (all_words, all_count),
            f'playlist:{book["id"]}': (playlist_words, len(detail['cards'])),
        }
        for scope, (expected_words, expected_count) in scopes.items():
            for fmt, mime, ext in (
                ('csv', 'text/csv', 'csv'),
                ('anki', 'text/tab-separated-values', 'txt'),
                ('md', 'text/markdown', 'md'),
            ):
                status, headers, body = self.http(
                    'GET', f'/export?scope={scope}&format={fmt}')
                self.assertEqual(status, 200, (scope, fmt, body))
                self.assertIn(mime, headers.get('Content-Type', ''))
                self.assertEqual(headers.get('X-Content-Type-Options'), 'nosniff')
                disposition = headers.get('Content-Disposition', '')
                self.assertTrue(disposition.startswith('attachment; filename="'))
                self.assertRegex(disposition, r'^attachment; filename="[A-Za-z0-9_.-]+"$')
                self.assertNotIn('\n', disposition)
                self.assertNotIn('\r', disposition)
                if fmt == 'csv':
                    self.assertTrue(body.startswith(b'\xef\xbb\xbf'))
                    text_body = body.decode('utf-8-sig')
                    self.assertIn('单词,读音,词性,释义,例句,标签', text_body)
                    rows = list(csv.reader(io.StringIO(text_body)))
                    self.assertEqual(len(rows), expected_count + 1)
                    for word in expected_words:
                        self.assertIn(word, text_body)
                elif fmt == 'anki':
                    self.assertFalse(body.startswith(b'\xef\xbb\xbf'))
                    text_body = body.decode('utf-8')
                    lines = [line for line in text_body.splitlines() if line.strip()]
                    self.assertEqual(len(lines), expected_count)
                    for line in lines:
                        self.assertEqual(len(line.split('\t')), 6)
                    for word in expected_words:
                        self.assertIn(word, text_body)
                else:
                    text_body = body.decode('utf-8')
                    self.assertIn('| 单词 | 读音 | 词性 | 释义 | 例句 | 标签 |', text_body)
                    self.assertIn('| --- | --- | --- | --- | --- | --- |', text_body)
                    for word in expected_words:
                        self.assertIn(word, text_body)

        for path in (
            '/export?scope=bogus&format=csv',
            '/export?scope=mistakes&format=json',
            '/export?scope=&format=csv',
            '/export?scope=mistakes',
            '/export?scope=playlist:9999&format=csv',
            '/export?scope=playlist:1%0d%0aX&format=csv',
        ):
            status, _, _ = self.http('GET', path)
            self.assertEqual(status, 400, path)


class TC06Examples(FeatureBase):
    def test_tc06_examples_collection_and_pronunciation_whitelist(self):
        lyrics = '\n'.join([
            'abandon the old plan',
            'never abandon hope',
            'we abandon ship',
            'they abandon it',
            'abandon all fear',
            'abandon again',
        ])
        cards, missing = extract([('Track A', lyrics)], 'en')
        self.assertEqual(missing, [])
        abandon = next(c for c in cards if c['word'] == 'abandon')
        self.assertEqual(abandon['example'], 'abandon the old plan')
        self.assertTrue(abandon['match'])
        self.assertEqual(len(abandon['examples']), 5)
        self.assertEqual(abandon['examples'][0]['text'], abandon['example'])
        self.assertEqual({item['text'] for item in abandon['examples']},
                         {'abandon the old plan', 'never abandon hope', 'we abandon ship',
                          'they abandon it', 'abandon all fear'})
        for entry in abandon['examples']:
            self.assertEqual(set(entry), {'text', 'match', 'track'})
            self.assertEqual(entry['track'], 'Track A')

        # Persist through playlist import and verify example pronunciation lookup.
        payload = json.dumps([dict(title='Track A', lyrics=lyrics)])
        book = self.s.import_playlist(dict(
            name='Examples', language='en',
            files=[dict(name='examples.json', text=payload)]))
        self.assertGreater(book['count'], 0)
        en_cards = {c['word']: c for c in self.s.priority_cards.values()}
        key = en_cards['abandon']['id']
        self.assertGreaterEqual(len(en_cards['abandon']['examples']), 2)
        first_text, lang = self.s.pronunciation(key, mode='example', example_index=0)
        self.assertEqual(lang, 'en')
        self.assertEqual(first_text, en_cards['abandon']['example'])
        second_text, _ = self.s.pronunciation(key, mode='example', example_index=1)
        self.assertEqual(second_text, en_cards['abandon']['examples'][1]['text'])
        self.assertNotEqual(first_text, second_text)
        # Out-of-range index safely falls back; wrong type is rejected.
        fallback, _ = self.s.pronunciation(key, mode='example', example_index=99)
        self.assertEqual(fallback, first_text)
        fallback_neg, _ = self.s.pronunciation(key, mode='example', example_index=-5)
        self.assertEqual(fallback_neg, first_text)
        with self.assertRaises(ValueError):
            self.s.pronunciation(key, mode='example', example_index='zero')
        with self.assertRaises(ValueError):
            self.s.pronunciation(key, mode='bogus', example_index=0)
        with self.assertRaises(ValueError):
            self.s.pronunciation('missing-key', mode='example')

        # Japanese example pronunciation returns stored sentence and language.
        ja_book = self.s.import_playlist(dict(
            name='JA Examples', language='ja',
            files=[dict(name='ja.json', text=json.dumps([
                dict(title='JP', lyrics='明日の世界へ歩く\n明日も希望を抱く')]))]))
        self.assertGreater(ja_book['count'], 0)
        ja_cards = {c['word']: c for c in self.s.priority_cards.values()}
        ja_text, ja_lang = self.s.pronunciation(
            ja_cards['明日']['id'], mode='example', example_index=1)
        self.assertEqual(ja_lang, 'ja')
        self.assertIn('明日', ja_text)

        # /pronounce only speaks stored card content; arbitrary client text is ignored.
        class RecordingVoice:
            def __init__(self):
                self.calls = []

            def mp3(self, text, lang):
                self.calls.append((text, lang))
                return b'ID3-test'

        voice = RecordingVoice()
        self.bridge.voice = voice
        status, headers, body = self.http('POST', '/pronounce', {
            'id': key, 'mode': 'example', 'exampleIndex': 1, 'text': 'INJECTED TEXT'})
        self.assertEqual(status, 200, body)
        self.assertEqual(headers.get('Content-Type'), 'audio/mpeg')
        self.assertEqual(body, b'ID3-test')
        self.assertEqual(voice.calls[-1], (second_text, 'en'))
        self.assertNotEqual(voice.calls[-1][0], 'INJECTED TEXT')
        status, _, _ = self.http('POST', '/pronounce', {'id': key, 'mode': 'bogus'})
        self.assertEqual(status, 400)
        status, _, _ = self.http('POST', '/pronounce', {
            'id': key, 'mode': 'example', 'exampleIndex': 'bad'})
        self.assertEqual(status, 400)


class RegressionAndStaticChecks(unittest.TestCase):
    def test_tc_reg_01_existing_suite_count(self):
        loader = unittest.TestLoader()
        suite = unittest.TestSuite([
            loader.loadTestsFromName('test_wordpause'),
            loader.loadTestsFromName('test_books'),
        ])
        self.assertEqual(suite.countTestCases(), 29)

    def test_tc_py_01_py_compile(self):
        files = ['study.py', 'playlist.py', 'bridge.py', 'desktop.py', 'voice.py',
                 'test_features.py']
        with tempfile.TemporaryDirectory() as root:
            for name in files:
                target = Path(root) / (name.replace('.py', '.pyc'))
                py_compile.compile(str(ROOT / name), cfile=str(target), doraise=True)

    def test_tc_js_01_app_js_syntax(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('node executable is not available')
        result = subprocess.run(
            [node, '--check', 'app.js'], cwd=str(ROOT), capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_tc_ui_01_assets_and_residue(self):
        files = ['study.py', 'playlist.py', 'bridge.py', 'desktop.py', 'voice.py',
                 'index.html', 'style.css', 'app.js']
        contents = {name: (ROOT / name).read_text(encoding='utf-8') for name in files}
        for name, text in contents.items():
            self.assertNotIn('赫萝', text, name)
            self.assertNotIn('HoloVoice', text, name)
            self.assertNotIn('holovoice', text.lower(), name)
        for name in ('index.html', 'style.css', 'app.js'):
            self.assertNotRegex(contents[name], r'(?:src|href)\s*=\s*["\']\s*(?:https?:)?//', name)
            self.assertNotRegex(contents[name], r'@import\s+(?:url\()?\s*["\']?\s*(?:https?:)?//', name)
            self.assertNotIn('cdn', contents[name].lower(), name)
            self.assertNotIn('<script src="http', contents[name], name)
            self.assertNotIn('<link rel="stylesheet" href="http', contents[name], name)


if __name__ == '__main__':
    unittest.main()
