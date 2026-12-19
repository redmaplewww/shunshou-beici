"""Build a local study deck from uploaded playlists and their lyric sidecars."""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import socket
import concurrent.futures as cf
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, ProxyHandler, build_opener
import re
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit
import zipfile

MAX_REQUEST = 3 * 1024 * 1024
FILE_TYPES = {'.m3u', '.m3u8', '.json', '.csv', '.lrc', '.txt'}
KANA = re.compile(r'[ぁ-ゖァ-ヺ]')
TIMESTAMP = re.compile(r'(?:\[\d+:\d+(?:[.:]\d+)?\]\s*)+')
TAG = re.compile(r'^\s*(?:\[[A-Za-z]+:.*\]|<\d+:\d+.*)$')
CREDIT = re.compile(r'^\s*[【\[(]?(?:作[词詞曲]|编[曲輯]|編曲|演唱|歌手|翻[译訳]|纯音乐|純音樂|词曲|歌词|'
                    r'lyrics (?:by|from)|written by|produced by|arranged by|vocal(?:s)?\b|'
                    r'(?:artist|lyrics|music|title|album|composer|translation)\s*[:：])', re.I)
LATIN = re.compile(r"[A-Za-z]+(?:['’-][A-Za-z]+)*")
KATAKANA = str.maketrans({n: n - 96 for n in range(0x30A1, 0x30F7)})
JA_STOP = {'する', '為る', 'いる', '居る', 'ある', '有る', '在る', 'ない', '無い', 'なる', '成る'}
EN_STOP = set("""
a an the i you he she it we they me him her us them my your his its our their
mine yours this that these those here there what who when where which why how all
any both few more most some such no nor not only own same so than too very can
will shall could would should may might must am is are was were be been being
have has had do does did done doing got get go going to in on at for of by
with from as and or if while but because about into up down out then just even
once now again oh ah yeah hey la na ooh wanna gonna gotta dont
""".split())
ENGLISH_LEVELS = {
    'cet4': (1, 'CET-4', 0), 'cet6': (2, 'CET-6', 1), 'kaoyan': (2, '考研', 2),
    'tem4': (3, '专四', 3), 'ielts': (3, '雅思', 4), 'toefl': (3, '托福', 5),
    'tem8': (4, '专八', 6), 'gre': (4, 'GRE', 7),
}
ENGLISH_LEVEL_NAMES = {1: '基础', 2: '中级', 3: '进阶', 4: '高阶'}
JAPANESE_LEVEL_RANKS = {f'n{level}': 6-level for level in range(1, 6)}
JAPANESE_LEVEL_NAMES = {rank: f'N{6-rank}' for rank in range(1, 6)}

NETEASE_API = os.getenv('WORDPAUSE_NETEASE_API', 'https://netease-cloud-music-wheat.vercel.app').rstrip('/')
NETEASE_HOSTS = {'music.163.com', 'www.music.163.com', 'y.music.163.com', '163cn.tv', 'www.163cn.tv'}


def netease_playlist_id(value):
    if not isinstance(value, str) or len(value) > 500:
        raise ValueError('网易云链接格式不正确')
    try:
        parsed = urlsplit(value.strip())
    except ValueError as exc:
        raise ValueError('网易云链接格式不正确') from exc
    if parsed.scheme not in ('http', 'https') or (parsed.hostname or '').lower() not in NETEASE_HOSTS:
        raise ValueError('请粘贴 music.163.com 的歌单链接')
    for query in (parse_qs(parsed.query), parse_qs(parsed.fragment.partition('?')[2])):
        found = query.get('id', [])
        if found and re.fullmatch(r'\d{1,12}', found[0]):
            return found[0]
    match = re.search(r'(?:playlist|id)[^0-9]{0,16}(\d{3,12})', value)
    if match:
        return match.group(1)
    raise ValueError('链接里没有找到网易云歌单 ID')


def netease_json(path):
    request = Request(NETEASE_API + path,
                      headers={'User-Agent': 'WordPause/1.0', 'Accept': 'application/json'})
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=18) as response:
            raw = response.read(8 * 1024 * 1024)
    except (OSError, socket.timeout) as exc:
        raise ValueError('网易云接口暂时无法连接') from exc
    try:
        data = json.loads(raw.decode('utf-8-sig'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError('网易云接口返回格式异常') from exc
    if not isinstance(data, dict) or data.get('code') not in (None, 200):
        raise ValueError('网易云接口拒绝了请求')
    return data


def netease_lyrics(song_id):
    try:
        data = netease_json('/lyric?id=' + str(int(song_id)))
    except (ValueError, TypeError):
        return ''
    lyric = data.get('lrc', {}).get('lyric', '') if isinstance(data.get('lrc'), dict) else ''
    return lyric if isinstance(lyric, str) else ''


def fetch_netease_playlist(url, language='both'):
    playlist_id = netease_playlist_id(url)
    detail = netease_json('/playlist/detail?id=' + playlist_id).get('playlist') or {}
    title = normalized(detail.get('name') or ('网易云歌单 ' + playlist_id))
    identifiers = [item.get('id') for item in detail.get('trackIds', [])
                   if isinstance(item, dict) and str(item.get('id', '')).isdigit()]
    if not identifiers:
        identifiers = [item.get('id') for item in detail.get('tracks', [])
                       if isinstance(item, dict) and str(item.get('id', '')).isdigit()]
    identifiers = list(dict.fromkeys(identifiers))
    if not identifiers:
        raise ValueError('这个网易云歌单没有可读取的歌曲')
    songs = []
    for start in range(0, len(identifiers), 100):
        batch = ','.join(str(i) for i in identifiers[start:start + 100])
        result = netease_json('/song/detail?ids=' + batch).get('songs', [])
        if isinstance(result, list):
            songs.extend(item for item in result if isinstance(item, dict))
    if not songs:
        raise ValueError('网易云歌单歌曲详情为空')
    missing = []
    def make_file(song):
        song_id = song.get('id')
        name = normalized(song.get('name') or ('歌曲 ' + str(song_id)))
        artists = ', '.join(normalized(a.get('name', '')) for a in song.get('ar', [])
                            if isinstance(a, dict) and a.get('name'))
        lyric = netease_lyrics(song_id)
        if not lyric:
            missing.append(name)
        return dict(title=name, lyrics=lyric, artist=artists)
    with cf.ThreadPoolExecutor(max_workers=8) as executor:
        rows = list(executor.map(make_file, songs))
    if not any(row['lyrics'].strip() for row in rows):
        raise ValueError('网易云歌单暂时没有可用歌词')
    payload = dict(name=title, language=language,
                   files=[dict(name='netease.json', text=json.dumps(rows, ensure_ascii=False))])
    return payload, len(rows), missing


def normalized(text):
    return unicodedata.normalize('NFKC', text).strip()


def stem(text):
    return PurePosixPath(text.replace('\\', '/')).stem


def track_key(text):
    return re.sub(r'[\W_]+', '', normalized(text).casefold())


def local_lyrics():
    """Index names from the music folder without dereferencing playlist paths."""
    root = Path(os.getenv('WORDPAUSE_MUSIC_DIR', r'G:\music')).resolve()
    matches = defaultdict(list)
    for path in root.rglob('*.lrc'):
        matches[track_key(path.stem)].append(path)
        artist, separator, title = path.stem.partition(' - ')
        if separator:
            matches[track_key(title)].append(path)
    return root, matches


def read_sidecar(path, root):
    try:
        path = path.resolve(strict=True)
        if not path.is_relative_to(root) or path.stat().st_size > 256 * 1024:
            return ''
        raw = path.read_bytes()
        try:
            return raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            return raw.decode('gb18030')
    except (OSError, UnicodeError):
        return ''


def field(row, *names):
    for key in names:
        value = row.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict) and isinstance(value.get('lyric'), str):
            return value['lyric'].strip()
    return ''


def parse_list(file_type, text):
    if file_type == '.json':
        rows = json.loads(text)
        if isinstance(rows, dict):
            rows = rows.get('playlist', rows)
        if isinstance(rows, dict):
            rows = rows.get('tracks', rows.get('songs'))
        if not isinstance(rows, list):
            raise ValueError('JSON 歌单需要 tracks 或 songs 列表')
    elif file_type == '.csv':
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames or not set(reader.fieldnames) & {'title', 'name', '歌曲', '歌名', 'path', 'file'}:
            raise ValueError('CSV 歌单需要 title、歌名或 path 列')
        rows = reader
    else:
        pending = ''
        for line in text.splitlines():
            line = line.strip()
            if line.upper().startswith('#EXTINF:'):
                pending = line.partition(',')[2].strip()
            elif line and not line.startswith('#'):
                # The path is a matching hint. Never open it or request a URL from it.
                path = unquote(urlsplit(line).path) if '://' in line else line
                yield pending or stem(path), stem(path), ''
                pending = ''
        return
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('请检查歌单中每首歌的格式')
        path = field(row, 'path', 'file')
        title = field(row, 'title', 'name', '歌曲', '歌名') or stem(path)
        artist = field(row, 'artist', '歌手')
        if not artist and isinstance(row.get('ar'), list):
            artist = ', '.join(field(a, 'name') for a in row['ar'] if isinstance(a, dict))
        hint = stem(path) or (f'{artist} - {title}' if artist else title)
        yield title, hint, field(row, 'lyrics', 'lyric', 'lrc', '歌词')


def parse_upload(data):
    files = data.get('files')
    name = data.get('name', '')
    language = data.get('language', 'both')
    if (not isinstance(files, list) or not files
            or not isinstance(name, str) or len(name) > 80 or language not in ('both', 'ja', 'en')):
        raise ValueError('请检查文件数量、词书名称和学习语言')
    sidecars = {}
    lists = []
    for file in files:
        if not isinstance(file, dict):
            raise ValueError('文件格式不正确')
        filename, content = file.get('name'), file.get('text')
        if (not isinstance(filename, str) or not 1 <= len(filename) <= 320
                or not isinstance(content, str)):
            raise ValueError('文件格式不正确')
        filename = PurePosixPath(filename.replace('\\', '/')).name
        file_type = Path(filename).suffix.lower()
        content = content.lstrip('\ufeff')
        if file_type not in FILE_TYPES:
            raise ValueError('请上传 M3U、JSON、CSV 歌单或 LRC、TXT 歌词文件')
        if file_type in ('.lrc', '.txt'):
            key = track_key(stem(filename))
            if key in sidecars and sidecars[key][1] != content:
                raise ValueError('请检查同名歌词文件：' + filename)
            sidecars[key] = (stem(filename), content)
        else:
            lists.append((filename, file_type, content))
    if len(lists) > 1:
        raise ValueError('每次导入一份歌单，可附带多份歌词')
    if lists:
        filename, file_type, content = lists[0]
        name = name.strip() or stem(filename)
        rows = parse_list(file_type, content)
        music = None
    else:
        name = name.strip() or ('我的歌词词书' if len(sidecars) > 1 else next(iter(sidecars.values()))[0])
        rows = ((title, title, lyrics) for title, lyrics in sidecars.values())

    tracks = {}
    for title, hint, lyrics in rows:
        key = track_key(hint or title)
        title = title.strip()[:160]
        if not title:
            continue
        if not lyrics:
            lyrics = sidecars.get(key, sidecars.get(track_key(title), ('', '')))[1]
        if lists and not lyrics.strip():
            if music is None:
                music = local_lyrics()
            root, matches = music
            candidates = matches.get(key) or matches.get(track_key(title), [])
            if len(candidates) == 1:
                lyrics = read_sidecar(candidates[0], root)
        if key not in tracks or (lyrics.strip() and not tracks[key][1].strip()):
            tracks[key] = (title, lyrics)
    if not tracks:
        raise ValueError('没有读到歌曲，请检查歌单格式')
    return name[:80], language, list(tracks.values())


def lyric_lines(lyrics):
    for raw in lyrics.splitlines():
        line = normalized(TIMESTAMP.sub('', raw).lstrip('\ufeff'))
        if not line or line.startswith(('{', '#', 'http://', 'https://')) or TAG.match(line) or CREDIT.match(line):
            continue
        yield line[:360]


@lru_cache(maxsize=1)
def lexicon():
    return json.loads(Path(__file__).with_name('playlist_lexicon.json').read_bytes())


def japanese_key(value):
    return normalized(value).translate(KATAKANA)


@lru_cache(maxsize=1)
def difficulty_index():
    archive = Path(__file__).with_name('books.zip')
    japanese = defaultdict(set)
    english = defaultdict(set)
    with zipfile.ZipFile(archive) as books:
        catalog = json.loads(books.read('catalog.json'))
        for book in catalog:
            book_id = book['id']
            if book_id not in ENGLISH_LEVELS and book_id not in JAPANESE_LEVEL_RANKS:
                continue
            for row in json.loads(books.read(book_id + '.json')):
                if book_id in ENGLISH_LEVELS:
                    english[row[1].casefold()].add(book_id)
                else:
                    japanese[japanese_key(row[1])].add(book_id)
                    if len(row) > 2:
                        japanese[japanese_key(row[2])].add(book_id)
    return japanese, english


def classify_card(card):
    japanese, english = difficulty_index()
    if card.get('lang') == 'ja':
        levels = set()
        for term in (card.get('word', ''), card.get('ipa', '')):
            levels.update(japanese.get(japanese_key(term), ()))
        if not levels:
            return dict(level='未分级', level_rank=0, level_tags=[])
        ordered = sorted(levels, key=lambda item: JAPANESE_LEVEL_RANKS[item])
        best = ordered[0]
        rank = JAPANESE_LEVEL_RANKS[best]
        tags = [JAPANESE_LEVEL_NAMES[JAPANESE_LEVEL_RANKS[item]] for item in ordered]
        return dict(level='JLPT ' + JAPANESE_LEVEL_NAMES[rank],
                    level_rank=rank, level_tags=tags)

    sources = sorted(english.get(card.get('word', '').casefold(), ()),
                     key=lambda s: ENGLISH_LEVELS[s][2])
    if not sources:
        return dict(level='未分级', level_rank=0, level_tags=[])
    rank = min(ENGLISH_LEVELS[source][0] for source in sources)
    tags = [ENGLISH_LEVELS[source][1] for source in sources]
    return dict(level=ENGLISH_LEVEL_NAMES[rank], level_rank=rank, level_tags=tags)


def english_form(token, words):
    if token in EN_STOP or len(token) < 3:
        return ''
    if token in words:
        return token
    # Only accept a base form that exists in the dictionary.
    for suffix, replacements in (
        ("'s", ('',)), ('ies', ('y',)), ('s', ('',)), ('es', ('', 'e')),
        ('ied', ('y',)), ('ed', ('', 'e')), ('ing', ('', 'e')),
    ):
        if token.endswith(suffix):
            root = token[:-len(suffix)]
            for candidate in (root+r for r in replacements):
                if candidate in words and candidate not in EN_STOP:
                    return candidate
            if suffix in ('ed', 'ing') and len(root) > 2 and root[-1] == root[-2] and root[:-1] in words:
                return root[:-1]
    return ''


def japanese_tokenizer():
    try:
        from sudachipy import dictionary
        return dictionary.Dictionary().tokenizer()
    except (ImportError, OSError, RuntimeError) as exc:
        raise ValueError('日语分词组件不可用，请检查 Sudachi 词典是否已安装') from exc


def extract(tracks, language):
    ja, en = (lexicon()[lang] for lang in ('ja', 'en'))
    analyzer = japanese_tokenizer() if language != 'en' else None
    hits, spread, cards = Counter(), Counter(), {}
    missing = []
    for title, lyrics in tracks:
        lines = list(lyric_lines(lyrics))
        if not lines:
            missing.append(title)
            continue
        seen = set()
        for line in lines:
            matches = []
            # LRC files often contain Chinese translations on separate lines.
            if analyzer and KANA.search(line):
                for token in analyzer.tokenize(line):
                    pos = token.part_of_speech()
                    if pos[0] not in ('名詞', '動詞', '形容詞', '形状詞', '副詞') or '固有名詞' in pos:
                        continue
                    word = token.dictionary_form()
                    if word in JA_STOP:
                        continue
                    gloss = ja.get(word) or ja.get(token.normalized_form())
                    if not gloss or LATIN.fullmatch(word):
                        continue
                    # The reading of an inflected surface is not the reading of its lemma.
                    reading = token.reading_form()
                    if token.surface() != word:
                        reading = next((t.reading_form() for t in analyzer.tokenize(word)
                                        if t.surface() == word), reading)
                    reading = reading.translate(KATAKANA)
                    matches.append((f'ja:{word}:{reading}', word, reading, pos[0], gloss,
                                    token.begin(), token.end()))
            if language != 'ja':
                for match in LATIN.finditer(line):
                    word = english_form(match[0].lower().replace('’', "'"), en)
                    if word:
                        gloss, pos, ipa = en[word]
                        matches.append((word, word, ipa, pos, gloss, match.start(), match.end()))
            for key, word, ipa, pos, meaning, start, end in matches:
                hits[key] += 1
                seen.add(key)
                entry = dict(text=line, match=[start, end], track=title)
                if key not in cards:
                    cards[key] = dict(id=key, word=word, ipa=ipa, pos=pos, meaning=meaning,
                                      lang='ja' if key.startswith('ja:') else 'en', example=line,
                                      match=[start, end], track=title, examples=[entry])
                else:
                    examples = cards[key]['examples']
                    if len(examples) < 5 and all(item['text'] != line for item in examples):
                        examples.append(entry)
        spread.update(seen)
    if not cards:
        if len(missing) == len(tracks):
            raise ValueError('歌单里没有歌词。请同时选中同名 LRC，或上传带 lyrics 的 JSON / CSV 歌单')
        raise ValueError('歌词里没有匹配到所选语言的词条，请核对歌词和学习语言')
    ordered = sorted(cards, key=lambda key: (-spread[key], -hits[key], key))
    result = []
    for key in ordered:
        card = dict(cards[key], occurrences=hits[key], songs=spread[key])
        card.update(classify_card(card))
        result.append(card)
    return result, missing


def make_book(data):
    name, language, tracks = parse_upload(data)
    # Same files and name can be submitted again without creating duplicate books.
    raw = json.dumps([name, language, sorted(tracks)], ensure_ascii=False).encode()
    fingerprint = hashlib.sha256(raw).hexdigest()
    cards, missing = extract(tracks, language)
    return name, len(tracks), fingerprint, cards, missing

