"""Shared local deck and spaced practice schedule."""
from __future__ import annotations

import csv
import io
import json
import random
import re
import unicodedata
import zipfile
from functools import lru_cache

import sqlite3
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from playlist import make_book, fetch_netease_playlist, netease_playlist_id, classify_card

with Path(__file__).with_name("words.tsv").open(encoding="utf-8-sig") as f:
    DECK = list(csv.DictReader(f, delimiter="\t"))
ARCHIVE = Path(__file__).with_name('books.zip')
with zipfile.ZipFile(ARCHIVE) as z:
    BOOKS = {b['id']: b for b in [dict(id='dev', name='开发英语', lang='en', size=len(DECK)),
                                   *json.loads(z.read('catalog.json'))]}
PAGE = 50


@lru_cache(maxsize=3)
def entries(book):
    """Load only the current book and recent previews. Preserve legacy progress keys."""
    if book == 'dev':
        return [dict(c, id=c['word'], number=n, gloss='') for n,c in enumerate(DECK,1)]
    with zipfile.ZipFile(ARCHIVE) as z:
        rows = json.loads(z.read(book+'.json'))
    return [dict(id=book+':'+key, number=n, word=w, ipa=ipa, pos=p, meaning=m, example=ex, gloss=zh)
            for n,(key,w,ipa,p,m,ex,zh) in enumerate(rows,1)]


def validate(book, start, end):
    if not isinstance(book,str) or book not in BOOKS:
        raise ValueError('请选择词书')
    if type(start) != int or type(end) != int or not 1 <= start <= end <= BOOKS[book]['size']:
        raise ValueError('请检查起始和结束序号')


def preview(book, start, end, query='', offset=0):
    validate(book,start,end)
    if not isinstance(query,str) or len(query)>64 or type(offset)!=int or not 0<=offset<BOOKS[book]['size']:
        raise ValueError('请检查检索条件')
    term = query.strip().casefold()
    lang = BOOKS[book]['lang']
    rows = entries(book)[start-1:end]
    if term:
        rows = [c for c in rows if any(term in c[k].casefold() for k in ('word','ipa','meaning'))]
    page = [dict(c, lang=lang, starred=False, user_tags=[],
                 **classify_card(dict(c, lang=lang))) for c in rows[offset:offset+5]]
    return dict(count=len(rows), items=page)


DAYS = (1, 3, 7, 14, 30, 60)
DEFAULTS = dict(auto=True, agy=True, zcode=True, motion=True)
STUDY_MODES = ('normal', 'spell', 'dictation', 'cloze')
DAILY_GOAL_DEFAULT = 20
DAILY_GOAL_MIN = 1
DAILY_GOAL_MAX = 500


def _norm_answer(value):
    return (unicodedata.normalize('NFKC', (value or '').replace('〜', '').replace('～', ''))
            .strip().casefold())


def answer_correct(card, answer):
    """Compare a typed answer with a card using the shared web/desktop rules."""
    if not isinstance(answer, str):
        return False
    cleaned = answer.strip()
    if not cleaned:
        return False
    word = (card.get('word') or '').strip()
    if not word:
        return False
    if card.get('lang') == 'ja':
        accepted = {_norm_answer(word)}
        reading = (card.get('ipa') or '').strip()
        if reading:
            accepted.add(_norm_answer(reading))
        return _norm_answer(cleaned) in accepted
    return (unicodedata.normalize('NFKC', cleaned).casefold()
            == unicodedata.normalize('NFKC', word).casefold())


def cloze_sentence(card, example=None, match=None):
    """Return the example sentence with the target word blanked, or None."""
    sample = example if example is not None else (card.get('example') or '')
    if not isinstance(sample, str) or not sample:
        return None
    span = match if match is not None else card.get('match')
    if (isinstance(span, (list, tuple)) and len(span) == 2
            and all(type(v) is int for v in span) and 0 <= span[0] < span[1] <= len(sample)):
        return sample[:span[0]] + '______' + sample[span[1]:]
    term = (card.get('word') or '').strip().strip('〜～')
    if not term:
        return None
    if card.get('lang') == 'ja':
        pattern = re.compile(re.escape(term), re.IGNORECASE)
    else:
        pattern = re.compile(r'\b' + re.escape(term) + r'\b', re.IGNORECASE)
    found = pattern.search(sample)
    if not found:
        return None
    return sample[:found.start()] + '______' + sample[found.end():]


def card_examples(item):
    """Normalized example list for a card, keeping the legacy first-example fields."""
    result = []
    raw = item.get('examples')
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict):
                text = entry.get('text')
                if isinstance(text, str) and text.strip():
                    result.append(dict(text=text, match=entry.get('match'), track=entry.get('track')))
    if not result and isinstance(item.get('example'), str) and item['example'].strip():
        result.append(dict(text=item['example'], match=item.get('match'), track=item.get('track')))
    return result[:5]


def schedule(stage, grade):
    if grade == 'again':
        return 0, 600
    if grade == 'hard':
        return max(0, stage-1), 86400
    if grade == 'known':
        return min(stage+1, len(DAYS)), DAYS[min(stage, len(DAYS)-1)] * 86400
    raise ValueError('无效评分')


class Study:
    def __init__(self, file):
        self.lock = threading.RLock()
        self.db = sqlite3.connect(file, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS cards (
          word TEXT PRIMARY KEY, stage INTEGER, due INTEGER, mistakes INTEGER,
          trouble INTEGER, streak INTEGER, version INTEGER, mastered INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS answers (word TEXT, grade TEXT, at INTEGER, day TEXT);
        CREATE TABLE IF NOT EXISTS word_meta (
          word TEXT PRIMARY KEY, starred INTEGER DEFAULT 0, tags TEXT DEFAULT '[]');
        CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, val INTEGER);
        CREATE TABLE IF NOT EXISTS plans (
          book TEXT PRIMARY KEY, first INTEGER, last INTEGER, seed INTEGER);
        CREATE TABLE IF NOT EXISTS active (slot INTEGER PRIMARY KEY, book TEXT);
        CREATE INDEX IF NOT EXISTS history_days ON answers(day,word);
        CREATE TABLE IF NOT EXISTS playlist_books (
          id INTEGER PRIMARY KEY, name TEXT NOT NULL, tracks INTEGER NOT NULL,
          fingerprint TEXT NOT NULL UNIQUE, missing TEXT NOT NULL, source_id TEXT);
        CREATE TABLE IF NOT EXISTS playlist_words (
          book INTEGER NOT NULL, word TEXT NOT NULL, rank INTEGER NOT NULL, card TEXT NOT NULL,
          PRIMARY KEY (book, word));
        CREATE INDEX IF NOT EXISTS playlist_words_word ON playlist_words(word);
        """)
        playlist_columns = {row['name'] for row in self.db.execute('PRAGMA table_info(playlist_books)')}
        if 'source_id' not in playlist_columns:
            self.db.execute('ALTER TABLE playlist_books ADD COLUMN source_id TEXT')
        card_columns = {row['name'] for row in self.db.execute('PRAGMA table_info(cards)')}
        if 'mastered' not in card_columns:
            self.db.execute('ALTER TABLE cards ADD COLUMN mastered INTEGER DEFAULT 0')
        self.db.execute('CREATE UNIQUE INDEX IF NOT EXISTS playlist_books_source_id '
                        'ON playlist_books(source_id) WHERE source_id IS NOT NULL')
        self.settings = DEFAULTS.copy()
        self.daily_goal = DAILY_GOAL_DEFAULT
        self.study_mode = 'normal'
        for k, v in self.db.execute("SELECT name,val FROM settings"):
            if k in DEFAULTS:
                self.settings[k] = bool(v)
            elif k == 'daily_goal':
                try:
                    goal = int(v)
                except (TypeError, ValueError):
                    goal = DAILY_GOAL_DEFAULT
                self.daily_goal = goal if DAILY_GOAL_MIN <= goal <= DAILY_GOAL_MAX else DAILY_GOAL_DEFAULT
            elif k == 'study_mode':
                self.study_mode = v if isinstance(v, str) and v in STUDY_MODES else 'normal'

        self.plans = {k:dict(book=k, start=1, end=b['size'], seed=0) for k,b in BOOKS.items()}
        for key,first,last,seed in self.db.execute('SELECT book,first,last,seed FROM plans'):
            if key in BOOKS:
                last = min(last,BOOKS[key]['size'])
                self.plans[key].update(start=min(first,last), end=last, seed=seed)
        row = self.db.execute('SELECT book FROM active WHERE slot=1').fetchone()
        self.revision = self.plan_revision = 0
        row_priority = self.db.execute("SELECT val FROM settings WHERE name='playlist_priority'").fetchone()
        self.priority = row_priority['val'] if row_priority else 0
        row_filter = self.db.execute("SELECT val FROM settings WHERE name='playlist_hide_low'").fetchone()
        legacy_hide = int(bool(row_filter['val'])) if row_filter else 0
        row_ja = self.db.execute("SELECT val FROM settings WHERE name='playlist_skip_below_ja'").fetchone()
        row_en = self.db.execute("SELECT val FROM settings WHERE name='playlist_skip_below_en'").fetchone()
        self.skip_below = {
            'ja': max(0, min(4, int(row_ja['val']))) if row_ja is not None else (2 if legacy_hide else 0),
            'en': max(0, min(3, int(row_en['val']))) if row_en is not None else (2 if legacy_hide else 0),
        }
        self.hide_low_difficulty = bool(self.skip_below['ja'] or self.skip_below['en'])
        self.priority_cards = self._learning_playlist_cards(self.priority)
        self._activate(self.plans[row[0] if row and row[0] in BOOKS else 'dev'])

    def _activate(self, plan):
        self.book = plan['book']
        self.plans[self.book] = plan
        rows = entries(self.book)[plan['start']-1:plan['end']]
        if plan['seed']:
            random.Random(plan['seed']).shuffle(rows)
        self.current = {c['id']:c for c in rows}
        self.plan_revision += 1
        self.revision += 1

    def choose(self, book, start, end, shuffle):
        validate(book,start,end)
        if type(shuffle) != bool:
            raise ValueError('请选择学习顺序')
        with self.lock:
            seed = (self.plans[book]['seed'] or random.randrange(1,2**31)) if shuffle else 0
            entries(book)
            with self.db:
                self.db.execute('INSERT OR REPLACE INTO plans VALUES (?,?,?,?)',(book,start,end,seed))
                self.db.execute('INSERT OR REPLACE INTO active VALUES (1,?)',(book,))
                self.db.execute("DELETE FROM settings WHERE name='playlist_priority'")
            self.priority, self.priority_cards = 0, {}
            self._activate(dict(book=book, start=start, end=end, seed=seed))

    def configure(self, values):
        if not isinstance(values, dict) or not values:
            raise ValueError('设置为空')
        updates = {}
        for k, v in values.items():
            if k in DEFAULTS:
                if type(v) is not bool:
                    raise ValueError('设置无效')
                updates[k] = int(v)
            elif k == 'daily_goal':
                if type(v) is not int or not DAILY_GOAL_MIN <= v <= DAILY_GOAL_MAX:
                    raise ValueError('每日目标需在 1 到 500 之间')
                updates[k] = v
            elif k == 'study_mode':
                if not isinstance(v, str) or v not in STUDY_MODES:
                    raise ValueError('练习模式无效')
                updates[k] = v
            else:
                raise ValueError('设置无效')
        with self.lock:
            with self.db:
                self.db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)", updates.items())
            for k, v in updates.items():
                if k in DEFAULTS:
                    self.settings[k] = bool(v)
                elif k == 'daily_goal':
                    self.daily_goal = v
                elif k == 'study_mode':
                    self.study_mode = v

    def import_playlist(self, data, source_id=None):
        name, tracks, fingerprint, cards, missing = make_book(data)
        with self.lock, self.db:
            existing = self.db.execute('SELECT id FROM playlist_books WHERE source_id=?',
                                       (source_id,)).fetchone() if source_id is not None else None
            if existing is None:
                existing = self.db.execute('SELECT id FROM playlist_books WHERE fingerprint=?',
                                           (fingerprint,)).fetchone()
            if existing is None and source_id is not None:
                # Upgrade an older NetEase import that stopped at the former 120-song limit.
                existing = self.db.execute(
                    """SELECT b.id FROM playlist_books b JOIN playlist_words w ON w.book=b.id
                       WHERE b.source_id IS NULL AND b.name=? AND b.tracks=120
                       GROUP BY b.id HAVING count(w.word)=600 LIMIT 1""", (name,)).fetchone()
            if existing:
                book = existing['id']
                self.db.execute(
                    'UPDATE playlist_books SET name=?, tracks=?, fingerprint=?, missing=?, source_id=? WHERE id=?',
                    (name, tracks, fingerprint, json.dumps(missing, ensure_ascii=False), source_id, book))
                self.db.execute('DELETE FROM playlist_words WHERE book=?', (book,))
            else:
                book = self.db.execute(
                    'INSERT INTO playlist_books (name, tracks, fingerprint, missing, source_id) VALUES (?,?,?,?,?)',
                    (name, tracks, fingerprint, json.dumps(missing, ensure_ascii=False), source_id)).lastrowid
            self.db.executemany('INSERT INTO playlist_words VALUES (?,?,?,?)', (
                (book, card['id'], rank, json.dumps(card, ensure_ascii=False))
                for rank, card in enumerate(cards)))
            self.db.execute("INSERT OR REPLACE INTO settings VALUES ('playlist_priority',?)", (book,))
            self.priority, self.priority_cards = book, self._learning_playlist_cards(book)
            self.plan_revision += 1
            self.revision += 1
        return dict(id=book, name=name, count=len(cards), tracks=tracks, missing=missing)

    def import_netease(self, data):
        if not isinstance(data, dict):
            raise ValueError('网易云导入数据格式不正确')
        url, language = data.get('url'), data.get('language', 'both')
        payload, song_count, missing = fetch_netease_playlist(url, language)
        source_id = netease_playlist_id(url)
        result = self.import_playlist(payload, source_id)
        result.update(source='netease', tracks=song_count, fetched_missing=len(missing))
        return result

    def _meta(self, word):
        row = self.db.execute('SELECT starred, tags FROM word_meta WHERE word=?', (word,)).fetchone()
        if not row:
            return False, []
        try:
            tags = json.loads(row['tags'] or '[]')
        except (TypeError, ValueError):
            tags = []
        if not isinstance(tags, list):
            tags = []
        return bool(row['starred']), [tag for tag in tags if isinstance(tag, str)][:8]

    def _save_meta(self, word, starred, tags):
        self.db.execute('INSERT OR REPLACE INTO word_meta (word,starred,tags) VALUES (?,?,?)',
                        (word, int(bool(starred)), json.dumps(tags, ensure_ascii=False)))

    @staticmethod
    def _valid_word(word):
        return isinstance(word, str) and 0 < len(word) <= 320

    def set_starred(self, word, starred):
        if not self._valid_word(word) or type(starred) is not bool:
            raise ValueError('星标参数不正确')
        with self.lock, self.db:
            _, tags = self._meta(word)
            self._save_meta(word, starred, tags)
            self.revision += 1
        return dict(ok=True, word=word, starred=starred)

    def set_user_tags(self, word, tags):
        if not self._valid_word(word) or not isinstance(tags, list):
            raise ValueError('标签格式不正确')
        cleaned = []
        for item in tags:
            if not isinstance(item, str):
                raise ValueError('标签格式不正确')
            tag = item.strip()[:16].strip()
            if not tag or tag in cleaned:
                continue
            cleaned.append(tag)
            if len(cleaned) == 8:
                break
        with self.lock, self.db:
            starred, _ = self._meta(word)
            self._save_meta(word, starred, cleaned)
            self.revision += 1
        return dict(ok=True, word=word, tags=cleaned)

    def _playlist_cards(self, book):
        rows = self.db.execute(
            """SELECT w.card, w.rank, b.name FROM playlist_words w
               JOIN playlist_books b ON b.id=w.book WHERE w.book=? ORDER BY w.rank""", (book,)
        ).fetchall()
        cards = {}
        for row in rows:
            raw = json.loads(row['card'])
            card = dict(raw, number=row['rank']+1, book=row['name'],
                        playlist=book, bookSize=len(rows), gloss='')
            # Always refresh tags from the current lexicon so older imports gain complete exam/JLPT badges.
            card.update(classify_card(card))
            starred, tags = self._meta(card['id'])
            card.update(starred=starred, user_tags=tags)
            cards[card['id']] = card
        return cards

    def _learning_playlist_cards(self, book):
        cards = self._playlist_cards(book)
        if self.skip_below['ja'] or self.skip_below['en']:
            cards = {
                key: card for key, card in cards.items()
                if card['level_rank'] == 0
                or card['level_rank'] > self.skip_below.get(card.get('lang', 'en'), 0)
            }
        return cards

    def playlist_detail(self, book):
        if type(book) != int or book <= 0:
            raise ValueError('无效词书')
        with self.lock:
            meta = self.db.execute('SELECT name, missing FROM playlist_books WHERE id=?', (book,)).fetchone()
            if not meta:
                raise ValueError('找不到该词书')
            cards = self._playlist_cards(book)
            return dict(name=meta['name'], missing=json.loads(meta['missing']), cards=list(cards.values()))

    def mastered_page(self, page=0):
        if type(page) is not int or page < 0:
            raise ValueError('无效页码')
        with self.lock:
            active = {**self.priority_cards, **{key: item for key, item in self.current.items()
                                               if key not in self.priority_cards}}
            rows = {row['word']: row for row in self.db.execute(
                'SELECT * FROM cards WHERE mastered=1') if row['word'] in active}
            keys = [key for key in active if key in rows]
            max_page = max(0, (len(keys) - 1) // PAGE)
            page = min(page, max_page)
            items = [self._card(active[key], rows[key]) for key in keys[page*PAGE:(page+1)*PAGE]]
            return dict(count=len(keys), page=page, pageSize=PAGE, items=items)

    def master(self, word, version, now=None):
        now = int(time.time() if now is None else now)
        with self.lock, self.db:
            if (not isinstance(word, str) or type(version) != int
                    or (word not in self.current and word not in self.priority_cards)):
                raise ValueError("词书或范围已更改，请刷新")
            row = self.db.execute('SELECT * FROM cards WHERE word=?', (word,)).fetchone()
            if version != (row['version'] if row else 0):
                raise ValueError('这张词卡已在另一处评分，请刷新')
            stage = row['stage'] if row else 0
            due = row['due'] if row else now
            mistakes = row['mistakes'] if row else 0
            streak = row['streak'] if row else 0
            self.db.execute(
                """INSERT OR REPLACE INTO cards
                   (word,stage,due,mistakes,trouble,streak,version,mastered)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (word, stage, due, mistakes, 0, streak, version+1, 1))
            self.db.execute('INSERT INTO answers VALUES (?,?,?,?)',
                            (word, 'mastered', now, date.fromtimestamp(now).isoformat()))
            self.revision += 1
        return dict(ok=True, word=word)

    def unmaster(self, word, now=None):
        now = int(time.time() if now is None else now)
        with self.lock, self.db:
            if not isinstance(word, str) or not word:
                raise ValueError('无效词卡')
            row = self.db.execute('SELECT * FROM cards WHERE word=?', (word,)).fetchone()
            if not row:
                raise ValueError('找不到该词卡')
            due = row['due']
            if due is None or due > now:
                due = now
            self.db.execute('UPDATE cards SET mastered=0, due=?, version=? WHERE word=?',
                            (due, row['version']+1, word))
            self.revision += 1
        return dict(ok=True, word=word)

    def set_priority(self, book):
        if type(book) != int or book < 0:
            raise ValueError('无效词书')
        with self.lock:
            if book and not self.db.execute('SELECT 1 FROM playlist_books WHERE id=?', (book,)).fetchone():
                raise ValueError('找不到该词书')
            cards = self._learning_playlist_cards(book)
            with self.db:
                self.db.execute("INSERT OR REPLACE INTO settings VALUES ('playlist_priority',?)", (book,))
            if self.priority != book:
                self.priority, self.priority_cards = book, cards
                self.plan_revision += 1
                self.revision += 1

    def set_playlist_filter(self, hide_low=None, ja=None, en=None):
        if hide_low is not None and type(hide_low) is not bool:
            raise ValueError('无效难度筛选')
        if ja is not None and (type(ja) is not int or not 0 <= ja <= 4):
            raise ValueError('无效的日语难度等级')
        if en is not None and (type(en) is not int or not 0 <= en <= 3):
            raise ValueError('无效的英语难度等级')
        new_ja = self.skip_below['ja']
        new_en = self.skip_below['en']
        if hide_low is not None:
            new_ja = 2 if hide_low else 0
            new_en = 2 if hide_low else 0
        if ja is not None:
            new_ja = ja
        if en is not None:
            new_en = en
        with self.lock, self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES ('playlist_skip_below_ja',?)", (new_ja,))
            self.db.execute("INSERT OR REPLACE INTO settings VALUES ('playlist_skip_below_en',?)", (new_en,))
            self.db.execute("INSERT OR REPLACE INTO settings VALUES ('playlist_hide_low',?)", (int(bool(new_ja or new_en)),))
            self.skip_below = {'ja': new_ja, 'en': new_en}
            self.hide_low_difficulty = bool(new_ja or new_en)
            self.priority_cards = self._learning_playlist_cards(self.priority)
            self.plan_revision += 1
            self.revision += 1

    def delete_playlist(self, book):
        if type(book) != int or book <= 0:
            raise ValueError('无效词书')
        with self.lock, self.db:
            row = self.db.execute('SELECT name FROM playlist_books WHERE id=?', (book,)).fetchone()
            if not row:
                raise ValueError('找不到该词书')
            self.db.execute('DELETE FROM playlist_words WHERE book=?', (book,))
            self.db.execute('DELETE FROM playlist_books WHERE id=?', (book,))
            if self.priority == book:
                self.db.execute("DELETE FROM settings WHERE name='playlist_priority'")
                self.priority, self.priority_cards = 0, {}
            self.plan_revision += 1
            self.revision += 1
            return row['name']

    def pronunciation(self, key, mode='word', example_index=0):
        if not isinstance(key, str) or len(key) > 160:
            raise ValueError('无效词卡')
        if mode not in ('word', 'example'):
            raise ValueError('无效发音模式')
        with self.lock:
            item = self.priority_cards.get(key) or self.current.get(key)
            if not item:
                # Allow pronouncing words from an opened playlist detail view even when filtered/inactive.
                row = self.db.execute('SELECT card FROM playlist_words WHERE word=? LIMIT 1', (key,)).fetchone()
                item = json.loads(row['card']) if row else None
            lang = item.get('lang', BOOKS[self.book]['lang']) if item else None
        if not item:
            raise ValueError('找不到该词卡')
        if mode == 'word':
            text = (item.get('ipa') or item['word']).strip('〜～') if lang == 'ja' else item['word']
            return text, lang
        examples = card_examples(item)
        if not examples:
            raise ValueError('该词条没有例句')
        if type(example_index) is not int:
            raise ValueError('无效例句序号')
        if not 0 <= example_index < len(examples):
            example_index = 0
        text = examples[example_index].get('text')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('该词条没有例句')
        return text, lang

    def rate(self, word, version, grade, now=None):
        now = int(time.time() if now is None else now)
        with self.lock, self.db:
            if not isinstance(word, str) or type(version) != int or (word not in self.current
                    and word not in self.priority_cards):
                raise ValueError("词书或范围已更改，请刷新")
            row = self.db.execute("SELECT * FROM cards WHERE word=?", (word,)).fetchone()
            if version != (row['version'] if row else 0):
                raise ValueError('这张词卡已在另一处评分，请刷新')
            stage, seconds = schedule(row['stage'] if row else 0, grade)
            mistakes = (row['mistakes'] if row else 0) + int(grade == 'again')
            streak = (row['streak'] if row else 0) + 1 if grade == 'known' else 0
            trouble = int(grade == 'again' or (row is not None and row['trouble'] and streak < 2))
            mastered = (row['mastered'] if row else 0) or 0
            self.db.execute(
                """INSERT OR REPLACE INTO cards
                   (word,stage,due,mistakes,trouble,streak,version,mastered)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (word, stage, now+seconds, mistakes, trouble, streak, version+1, mastered))
            self.db.execute("INSERT INTO answers VALUES (?,?,?,?)",
                            (word, grade, now, date.fromtimestamp(now).isoformat()))
            self.revision += 1
            return seconds

    def _card(self, item, record=None):
        r = dict(record) if record else dict(stage=0, due=0, version=0, trouble=0, mistakes=0)
        r.pop('word', None)
        b = BOOKS[self.book]
        card = dict({'book': b['name'], 'lang': b['lang']}, **item, **r, revision=self.revision,
                    plan_revision=self.plan_revision,
                    intervals=[schedule(r['stage'],g)[1] for g in ('again','hard','known')])
        if 'level_tags' not in card or card.get('level_tags') == ['JLPT']:
            card.update(classify_card(card))
        if not card.get('examples'):
            examples = card_examples(card)
            if examples:
                card['examples'] = examples
        starred, tags = self._meta(card['id'])
        card.update(starred=starred, user_tags=tags)
        return card

    def still_valid(self, card):
        """A grade in another session keeps unrelated pending words intact."""
        with self.lock:
            if card['plan_revision'] != self.plan_revision:
                return False
            if card['revision'] != self.revision:
                row = self.db.execute('SELECT version FROM cards WHERE word=?',(card['id'],)).fetchone()
                if (row[0] if row else 0) != card['version']:
                    return False
                card['revision'] = self.revision
            return True

    def snapshot(self, now=None, review=0, mistake=0, reserved=()):
        now = int(time.time() if now is None else now)
        today = date.fromtimestamp(now)
        with self.lock:
            all_rows = {r['word']: r for r in self.db.execute("SELECT * FROM cards")
                        if r['word'] in self.current or r['word'] in self.priority_cards}
            rows = {key: row for key, row in all_rows.items() if not (row['mastered'] or 0)}
            mastered_rows = {key: row for key, row in all_rows.items() if (row['mastered'] or 0)}
            history = dict(self.db.execute("SELECT day, count(distinct word) FROM answers GROUP BY day"))
            streak = 0
            day = today if today.isoformat() in history else today - timedelta(days=1)
            while day.isoformat() in history:
                streak += 1
                day -= timedelta(days=1)
            active = {**self.priority_cards, **{key: item for key, item in self.current.items()
                                               if key not in self.priority_cards}}
            ranked = sorted(rows, key=lambda key: (rows[key]['due'] > now,
                            key not in self.priority_cards, rows[key]['due']))
            wrong = [key for key in ranked if rows[key]['trouble']]
            pending = sum(rows[key]['due'] <= now for key in ranked)
            next_key = next((k for k in ranked[:pending] if k not in reserved),None)
            if next_key is None:
                next_key = next((k for k in active if k not in all_rows and k not in reserved),None)
            if next_key is None and reserved:
                # One remaining word can be shared. Version checks prevent duplicate grading.
                next_key = ranked[0] if pending else next((k for k in active if k not in all_rows), None)
            review = max(0, min(review, (len(ranked)-1)//PAGE))
            mistake = max(0, min(mistake, (len(wrong)-1)//PAGE))
            deck = [self._card(active[k], rows[k]) for k in ranked[review*PAGE:(review+1)*PAGE]]
            mistakes = [self._card(active[k], rows[k]) for k in wrong[mistake*PAGE:(mistake+1)*PAGE]]
            books = [dict(b, start=self.plans[k]['start'], end=self.plans[k]['end'],
                          shuffle=bool(self.plans[k]['seed'])) for k, b in BOOKS.items()]
            playlists = [dict(row) for row in self.db.execute(
                """SELECT b.id, b.name, b.tracks, b.missing, count(w.word) AS count
                   FROM playlist_books b JOIN playlist_words w ON w.book=b.id
                   GROUP BY b.id ORDER BY b.id DESC""")]
            for playlist in playlists:
                playlist['missing'] = json.loads(playlist['missing'])
                lang_rows = self.db.execute(
                    "SELECT DISTINCT json_extract(card, '$.lang') AS lang FROM playlist_words WHERE book=?",
                    (playlist['id'],)).fetchall()
                playlist['langs'] = sorted(r['lang'] for r in lang_rows if r['lang'])
            mastered_keys = [key for key in active if key in mastered_rows]
            mastered_list = [self._card(active[key], mastered_rows[key])
                             for key in mastered_keys[:PAGE]]
            heatmap = []
            cursor = today - timedelta(days=83)
            while cursor <= today:
                key = cursor.isoformat()
                heatmap.append(dict(day=key, count=int(history.get(key, 0))))
                cursor += timedelta(days=1)
            forecast_counts = [0] * 7
            for row in rows.values():
                due = row['due']
                if due is None:
                    continue
                offset = (date.fromtimestamp(due) - today).days
                bucket = 0 if offset <= 0 else offset
                if 0 <= bucket < 7:
                    forecast_counts[bucket] += 1
            weekday_names = '一二三四五六日'
            forecast = [dict(
                day=(today + timedelta(days=i)).isoformat(),
                label=('今天' if i == 0 else '明天' if i == 1
                       else '周' + weekday_names[(today + timedelta(days=i)).weekday()]),
                count=forecast_counts[i]) for i in range(7)]
            meta_rows = {r['word']: r for r in self.db.execute(
                'SELECT word, starred, tags FROM word_meta')}
            starred_count = 0
            user_tags = []
            for word in active:
                meta = meta_rows.get(word)
                if not meta:
                    continue
                if meta['starred']:
                    starred_count += 1
                try:
                    tags = json.loads(meta['tags'] or '[]')
                except (TypeError, ValueError):
                    tags = []
                if isinstance(tags, list):
                    for tag in tags:
                        if isinstance(tag, str) and tag and tag not in user_tags:
                            user_tags.append(tag)
            return dict(deck=deck, mistakes=mistakes, settings=self.settings.copy(),
                        next=self._card(active[next_key], rows.get(next_key)) if next_key else None,
                        nextDue=min((row['due'] for row in rows.values()), default=None),
                        today=history.get(today.isoformat(),0), streak=streak, pending=pending,
                        learned=len(ranked), total=len(active), trouble=len(wrong), now=now, books=books,
                        active=self.book, revision=self.revision, reviewPage=review, mistakePage=mistake,
                        pageSize=PAGE, playlists=playlists, priority=self.priority,
                        hideLowDifficulty=self.hide_low_difficulty, skipBelow=self.skip_below.copy(),
                        masteredCount=len(mastered_keys), masteredList=mastered_list,
                        starredCount=starred_count, userTags=user_tags,
                        dailyGoal=self.daily_goal, studyMode=self.study_mode,
                        heatmap=heatmap, forecast=forecast)

    def _export_cards(self, scope):
        if not isinstance(scope, str) or not scope:
            raise ValueError('无效导出范围')
        with self.lock:
            active = {**self.priority_cards, **{key: item for key, item in self.current.items()
                                               if key not in self.priority_cards}}
            rows = {row['word']: row for row in self.db.execute('SELECT * FROM cards')}
            if scope == 'mistakes':
                cards = [self._card(active[k], rows[k]) for k in active
                         if k in rows and not (rows[k]['mastered'] or 0) and rows[k]['trouble']]
            elif scope == 'starred':
                cards = [self._card(active[k], rows.get(k)) for k in active if self._meta(k)[0]]
            elif scope == 'mastered':
                cards = [self._card(active[k], rows[k]) for k in active
                         if k in rows and (rows[k]['mastered'] or 0)]
            elif scope == 'all':
                cards = [self._card(active[k], rows.get(k)) for k in active]
            elif scope.startswith('playlist:'):
                raw = scope.split(':', 1)[1]
                if not raw.isdigit() or int(raw) <= 0:
                    raise ValueError('无效导出范围')
                book = int(raw)
                if not self.db.execute('SELECT 1 FROM playlist_books WHERE id=?', (book,)).fetchone():
                    raise ValueError('找不到该词书')
                cards = list(self._playlist_cards(book).values())
            else:
                raise ValueError('无效导出范围')
            return cards

    def export(self, scope, fmt):
        if fmt not in ('csv', 'anki', 'md'):
            raise ValueError('无效导出格式')
        cards = self._export_cards(scope)
        header = ['单词', '读音', '词性', '释义', '例句', '标签']

        def row(card):
            exam = [t for t in (card.get('level_tags') or []) if t and t != 'JLPT']
            tags = []
            for tag in exam + list(card.get('user_tags') or []):
                if tag and tag not in tags:
                    tags.append(tag)
            return [str(card.get(k) or '').strip()
                    for k in ('word', 'ipa', 'pos', 'meaning', 'example')] + [' '.join(tags)]

        def clean_cell(value):
            return re.sub(r'\s+', ' ', str(value)).strip()

        if fmt == 'csv':
            out = io.StringIO(newline='')
            writer = csv.writer(out)
            writer.writerow(header)
            for card in cards:
                writer.writerow([clean_cell(cell) for cell in row(card)])
            return ('\ufeff' + out.getvalue()).encode('utf-8')
        if fmt == 'anki':
            lines = ['\t'.join(clean_cell(cell) for cell in row(card)) for card in cards]
            return ('\n'.join(lines) + ('\n' if lines else '')).encode('utf-8')

        def md_escape(cell):
            return clean_cell(cell).replace('|', '\\|')

        lines = ['| ' + ' | '.join(header) + ' |',
                 '| ' + ' | '.join(['---'] * len(header)) + ' |']
        lines.extend('| ' + ' | '.join(md_escape(cell) for cell in row(card)) + ' |'
                     for card in cards)
        return ('\n'.join(lines) + '\n').encode('utf-8')
