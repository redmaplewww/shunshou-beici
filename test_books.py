"""Offline catalog and plan regression tests. No Agent, user files or external network."""
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from bridge import Bridge, acquire_popup_mutex, release_popup_mutex
from playlist import classify_card, lexicon, EN_STOP
from study import BOOKS, DECK, PAGE, Study, entries, preview


class Books(unittest.TestCase):
    def setUp(self):
        self.s = Study(':memory:')
        self.addCleanup(self.s.db.close)
        self.bridge = Bridge(self.s,'http://127.0.0.1')
        self.now = 1700000000

    def test_catalog(self):
        self.assertEqual(set(BOOKS),set('dev cet4 cet6 tem4 tem8 kaoyan ielts toefl gre n1 n2 n3 n4 n5'.split()))
        ids = set()
        for key, info in BOOKS.items():
            words = entries(key)
            self.assertEqual(len(words),info['size'])
            for row in words:
                self.assertTrue(row['word'] and row['meaning'])
                self.assertNotIn(row['id'],ids)
                ids.add(row['id'])
                if info['lang']=='ja':
                    self.assertTrue(row['ipa'] and row['example'] and row['gloss'])
        self.assertEqual(len(ids),70588)

    def test_preview_reading_and_meaning(self):
        for query in ('明日','あした','明天'):
            page = preview('n5',17,17,query)
            self.assertEqual(page['count'],1)
            self.assertEqual(page['items'][0]['word'],'明日')
        self.assertEqual(preview('cet6',1,10,'ABANDON')['items'][0]['word'],'abandon')
        self.assertEqual(preview('n1',1,12,offset=10)['count'],12)
        self.assertEqual(len(preview('n1',1,12,offset=10)['items']),2)
        self.assertEqual(self.s.book,'dev')

    def test_ranges(self):
        for args in [('n5',0,1),('n3',3,2),('n2',1,9999),('dev',False,2),('xx',1,2),([],1,2)]:
            with self.assertRaises(ValueError):
                self.s.choose(*args,False)
        with self.assertRaises(ValueError):
            self.s.choose('n1',1,2,1)
        self.assertEqual(self.s.book,'dev')
        self.s.choose('n5',17,18,False)
        a = self.s.snapshot(self.now)['next']
        self.s.rate(a['id'],0,'again',self.now)
        self.s.choose('n5',18,18,False)
        self.assertEqual(self.s.snapshot(self.now+700)['trouble'],0)
        with self.assertRaises(ValueError):
            self.s.rate(a['id'],1,'again',self.now)
        self.s.choose('n5',17,18,False)
        state = self.s.snapshot(self.now+700)
        self.assertEqual((state['pending'],state['trouble'],state['total']),(1,1,2))
        self.assertEqual(state['next']['id'],a['id'])

    def test_isolation_and_old_records(self):
        self.s.rate(DECK[0]['word'],0,'again',self.now)
        self.s.choose('cet6',1,1,False)
        c = self.s.snapshot(self.now)['next']
        self.s.rate(c['id'],0,'known',self.now)
        self.assertIsNone(self.s.snapshot(self.now)['next'])
        self.s.choose('tem4',1,1,False)
        t = self.s.snapshot(self.now)['next']
        self.assertEqual(c['word'],t['word'])
        self.assertNotEqual(c['id'],t['id'])
        with self.assertRaises(ValueError):
            self.s.rate(c['id'],1,'again',self.now)
        self.s.choose('dev',1,len(DECK),False)
        state = self.s.snapshot(self.now)
        self.assertEqual((state['learned'],state['trouble'],state['today']),(1,1,2))

    def test_restart(self):
        with tempfile.TemporaryDirectory() as root:
            db = Path(root)/'cards.db'
            s = Study(db)
            s.choose('tem8',201,300,True)
            s.configure({'motion':False})
            order = list(s.current)
            self.assertEqual(len(order),100)
            s.rate(order[0],0,'again',self.now)
            s.choose('n1',11,11,False)
            s.db.close()
            s = Study(db)
            try:
                self.assertEqual(s.book,'n1')
                self.assertFalse(s.settings['motion'])
                self.assertEqual(s.snapshot(self.now)['next']['number'],11)
                s.choose('tem8',201,300,True)
                self.assertEqual(list(s.current),order)
                self.assertEqual(s.snapshot(self.now)['next']['id'],order[1])
            finally:
                s.db.close()

    def test_bridge_and_paging(self):
        self.bridge.apply('/plan',dict(book='tem8',start=1,end=12409,shuffle=False))
        state = self.bridge.status()['study']
        self.assertLess(len(json.dumps(state)),12000)
        self.assertEqual(state['total'],12409)
        for item in entries('tem8')[:PAGE+2]:
            self.bridge.apply('/rate',dict(word=item['id'],version=0,grade='again'))
        state = self.bridge.status(1,1)['study']
        self.assertEqual(len(state['deck']),2)
        self.assertEqual(len(state['mistakes']),2)
        self.assertEqual(state['learned'],PAGE+2)
        self.assertEqual(state['trouble'],PAGE+2)
        self.assertEqual(self.bridge.apply('/preview',dict(book='n5',start=1,end=5))['count'],5)

    def test_standard_plan_clears_playlist_priority(self):
        self.s.import_playlist(dict(name='Example',language='en',
            files=[dict(name='sample.txt',text='Change the world with imagination and music.')]))
        self.assertTrue(self.s.snapshot()['priority'])
        self.s.choose('n5',17,17,False)
        result = self.s.snapshot()
        self.assertFalse(result['priority'])
        self.assertEqual(result['total'],1)
        self.assertEqual(result['next']['word'],'明日')

    def test_playlist_extracts_more_than_600_words(self):
        words = [word for word in lexicon()['en']
                 if word.isascii() and word.isalpha() and len(word) >= 3 and word not in EN_STOP][:650]
        lyrics = '\n'.join(words)
        payload = dict(name='Large', language='en', files=[dict(
            name='large.json', text=json.dumps([dict(title='Track', lyrics=lyrics)]))])
        result = self.s.import_playlist(payload)
        self.assertGreater(result['count'], 600)
        self.assertEqual(self.s.db.execute(
            'SELECT count(*) FROM playlist_words WHERE book=?', (result['id'],)).fetchone()[0], result['count'])

    def test_playlist_import_has_no_120_track_limit(self):
        tracks = [dict(title=f'Track {number}', lyrics='abandon and amorphous')
                  for number in range(121)]
        result = self.s.import_playlist(dict(name='Many tracks', language='en', files=[dict(
            name='many.json', text=json.dumps(tracks))]))
        self.assertEqual(result['tracks'], 121)
        self.assertEqual(self.s.db.execute(
            'SELECT max(json_extract(card, "$.songs")) FROM playlist_words WHERE book=?',
            (result['id'],)).fetchone()[0], 121)

    def test_playlist_levels_and_low_difficulty_filter_data(self):
        ja_info = classify_card(dict(word='明日', ipa='あした', lang='ja'))
        self.assertEqual(ja_info['level'], 'JLPT N5')
        self.assertIn('N5', ja_info['level_tags'])
        self.assertNotIn('JLPT', ja_info['level_tags'])
        en_info = classify_card(dict(word='abandon', lang='en'))
        self.assertEqual(en_info['level_rank'], 1)
        self.assertEqual(en_info['level_tags'][0], 'CET-4')
        self.assertIn('考研', en_info['level_tags'])
        self.assertIn('雅思', en_info['level_tags'])
        self.assertEqual(classify_card(dict(word='amorphous', lang='en'))['level_rank'], 3)
        self.assertEqual(classify_card(dict(word='unlistedword', lang='en'))['level_rank'], 0)

    def test_playlist_difficulty_filter_skips_low_words_during_study(self):
        book = self.s.import_playlist(dict(name='Levels', language='en', files=[dict(
            name='sample.txt', text='abandon and amorphous')]))
        self.assertEqual(len(self.s.priority_cards), 2)
        self.bridge.apply('/priority-filter', dict(hide_low=True))
        self.assertEqual([card['word'] for card in self.s.priority_cards.values()], ['amorphous'])
        self.assertEqual(len(self.s.playlist_detail(book['id'])['cards']), 2)
        self.assertTrue(self.s.snapshot()['hideLowDifficulty'])
        self.bridge.apply('/priority-filter', dict(hide_low=False))
        self.assertEqual(len(self.s.priority_cards), 2)

    def test_reimport_expands_legacy_600_word_netease_book(self):
        old_cards = [dict(id=f'old-{number}', word=f'old-{number}') for number in range(600)]
        with self.s.db:
            old_id = self.s.db.execute(
                'INSERT INTO playlist_books (name,tracks,fingerprint,missing) VALUES (?,?,?,?)',
                ('Legacy Netease',120,'old-fingerprint','[]')).lastrowid
            self.s.db.executemany('INSERT INTO playlist_words VALUES (?,?,?,?)', (
                (old_id, card['id'], number, json.dumps(card))
                for number, card in enumerate(old_cards)))
            self.s.db.execute('INSERT INTO cards (word,stage,due,mistakes,trouble,streak,version) '
                              'VALUES (?,?,?,?,?,?,?)',
                              ('old-0',2,1700000000,1,0,2,4))
        new_cards = [dict(id=f'new-{number}', word=f'new-{number}', level_rank=0)
                     for number in range(601)]
        new_cards[0] = dict(id='old-0', word='old-0', level_rank=0)
        with patch('study.make_book', return_value=(
                'Legacy Netease', 125, 'new-fingerprint', new_cards, [])):
            result = self.s.import_playlist({}, source_id='123456')
        self.assertEqual(result['id'], old_id)
        self.assertEqual(result['count'], 601)
        self.assertEqual(self.s.db.execute('SELECT version FROM cards WHERE word=?',
                                           ('old-0',)).fetchone()[0], 4)
        self.assertEqual(self.s.db.execute('SELECT source_id FROM playlist_books WHERE id=?',
                                           (old_id,)).fetchone()[0], '123456')

    def test_delete_playlist_clears_priority(self):
        book = self.s.import_playlist(dict(name='ToDelete', language='en', files=[dict(
            name='sample.txt', text='abandon and amorphous')]))
        self.assertEqual(self.s.priority, book['id'])
        result = self.bridge.apply('/playlist-delete', dict(book=book['id']))
        self.assertTrue(result['ok'])
        self.assertEqual(result['name'], 'ToDelete')
        self.assertEqual(self.s.priority, 0)
        self.assertEqual(self.s.snapshot()['playlists'], [])
        with self.assertRaises(ValueError):
            self.bridge.apply('/playlist-delete', dict(book=book['id']))

    def test_popup_mutex_prevents_second_owner(self):
        import sys
        if sys.platform != 'win32':
            self.skipTest('Windows named mutex only')
        import uuid
        name = f'Local\\WordPause.TestMutex.{uuid.uuid4().hex}'
        h1, owned1 = acquire_popup_mutex(name)
        self.assertTrue(owned1)
        try:
            h2, owned2 = acquire_popup_mutex(name)
            self.assertFalse(owned2)
            self.assertIsNone(h2)
        finally:
            release_popup_mutex(h1)
        h3, owned3 = acquire_popup_mutex(name)
        self.assertTrue(owned3)
        release_popup_mutex(h3)

    def test_bridge_status_includes_runtime_metadata(self):
        b = Bridge(self.s, 'http://127.0.0.1:4199', popup_owner=False)
        info = b.status()['bridge']
        self.assertEqual(info['port'], 4199)
        self.assertFalse(info['popupOwner'])
        self.assertIsInstance(info['pid'], int)

    def test_selectable_skip_difficulty_thresholds(self):
        self.s.import_playlist(dict(name='Mixed', language='both', files=[dict(
            name='mixed.json', text=json.dumps([
                dict(title='Mix', lyrics='明日の世界へ希望を抱いて歩く abandon coherent amorphous')
            ]))]))
        snap = self.s.snapshot()
        self.assertEqual(snap['playlists'][0]['langs'], ['en', 'ja'])
        # Skip N5 & N4 (ja=2) while keeping all English words (en=0)
        self.bridge.apply('/priority-filter', dict(ja=2, en=0))
        ja_words = [c['word'] for c in self.s.priority_cards.values() if c['lang'] == 'ja']
        en_words = [c['word'] for c in self.s.priority_cards.values() if c['lang'] == 'en']
        self.assertTrue(all(c['level_rank'] == 0 or c['level_rank'] > 2
                            for c in self.s.priority_cards.values() if c['lang'] == 'ja'))
        self.assertIn('abandon', en_words)
        self.assertNotIn('明日', ja_words)
        # Skip English basic & intermediate (en=2)
        self.bridge.apply('/priority-filter', dict(ja=2, en=2))
        en_words2 = [c['word'] for c in self.s.priority_cards.values() if c['lang'] == 'en']
        self.assertNotIn('abandon', en_words2)
        self.assertNotIn('coherent', en_words2)
        self.assertIn('amorphous', en_words2)
        # Invalid thresholds rejected
        with self.assertRaises(ValueError):
            self.bridge.apply('/priority-filter', dict(ja=9))
        with self.assertRaises(ValueError):
            self.bridge.apply('/priority-filter', dict(en=-1))
        # Reset
        self.bridge.apply('/priority-filter', dict(ja=0, en=0))
        self.assertEqual(self.s.snapshot()['skipBelow'], {'ja': 0, 'en': 0})

    def test_pronunciation_supports_ja_and_en(self):
        self.s.import_playlist(dict(name='Pronounce', language='both', files=[dict(
            name='p.json', text=json.dumps([dict(title='T', lyrics='明日の世界 abandon')]))]))
        cards = {c['word']: c for c in self.s.priority_cards.values()}
        text_ja, lang_ja = self.s.pronunciation(cards['明日']['id'])
        self.assertEqual(lang_ja, 'ja')
        self.assertTrue(text_ja)
        text_en, lang_en = self.s.pronunciation(cards['abandon']['id'])
        self.assertEqual((text_en, lang_en), ('abandon', 'en'))


if __name__ == '__main__':
    unittest.main()
