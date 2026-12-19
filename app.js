'use strict';

const $ = id => document.getElementById(id);
const all = sel => [...document.querySelectorAll(sel)];

const paths = {
  books: 'M4 4v16M8 4v16M12 6v14M15 4l5 15M4 8h4m-4 9h4',
  book: 'M12 6Q8 3 2 4v15q6-1 10 2 4-3 10-2V4Q16 3 12 6v15',
  bookmark: 'M6 3h12v18l-6-4-6 4z',
  music: 'M9 18V5l12-2v13M9 18a3 3 0 1 1-3-2 3 3 0 0 1 3 2zm12-2a3 3 0 1 1-3-2 3 3 0 0 1 3 2z',
  rotate: 'M3 11a9 9 0 1 1 2 7M3 4v7h7m2-4v5l4 2',
  sliders: 'M3 7h4m4 0h10M3 17h10m4 0h4M11 7a2 2 0 1 1-4 0 2 2 0 1 1 4 0M17 17a2 2 0 1 1-4 0 2 2 0 1 1 4 0',
  volume: 'M3 9h4l5-5v16l-5-5H3zM16 8q4 4 0 8m3-11q7 7 0 14'
};

all('[data-icon]').forEach(node => {
  node.insertAdjacentHTML(
    'afterbegin',
    '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="' + paths[node.dataset.icon] + '"/></svg>'
  );
});

const labels = { agy: 'AGY', zcode: 'ZCode' };
const views = {
  today: '今日学习',
  books: '单词书',
  create: '音乐拾词',
  review: '复习计划',
  mistakes: '错题本',
  settings: '弹窗设置'
};
const grades = all('[data-grade]');
const bookTabs = all('[data-book-tab]');
const duration = seconds => (seconds < 3600 ? Math.max(1, Math.round(seconds / 60)) + ' 分钟后' : Math.round(seconds / 86400) + ' 天后');
const dateText = stamp =>
  new Date(stamp * 1000).toLocaleString('zh-CN', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false
  });

let pages = { review: 0, mistake: 0 };
let showMeanings = { review: false, mistake: false };
let shownBook = 0;
let bookRenderKey = '';
let playlistCards = [];
let playlistPage = 0;
let activeTagFilter = '';
let booksTab = 'library';
let booksTabInitialized = false;
let skipBelow = { ja: 0, en: 0 };
let importing = false;
let audio, audioUrl;
let soundToken = 0;
let model, selected = null, card, opened = false, saving = false, online = false;
let timer, serial = 0;
let draft = null, offset = 0, previewTimer, previewSeq = 0;
let pendingDeleteBook = null;
let practiceMode = 'normal';
let practiceChecked = false;
let practiceVerdict = null;
let exampleIndex = 0;
let cardIdentity = '';
let letterHintShown = false;
let dictationTimer;
let userInteracted = false;
let reviewFilter = 'all';
let mistakeFilter = 'all';
let masteredExtra = null;
let activeStarOnly = false;

const MODES = ['normal', 'spell', 'dictation', 'cloze'];
const MODE_HINTS = {
  normal: '',
  spell: '拼写 · 根据释义和读音输入完整单词',
  dictation: '听写 · 听发音后输入你听到的单词',
  cloze: '填空 · 补全例句中缺少的单词'
};

function normalizeAnswer(value) {
  return String(value ?? '').replace(/[〜～]/g, '').normalize('NFKC').trim().toLowerCase();
}

function answerCorrect(c, answer) {
  const cleaned = String(answer ?? '').trim();
  if (!cleaned) return false;
  const word = String(c?.word || '').trim();
  if (!word) return false;
  if (c.lang === 'ja') {
    const accepted = new Set([normalizeAnswer(word)]);
    if (c.ipa) accepted.add(normalizeAnswer(c.ipa));
    return accepted.has(normalizeAnswer(cleaned));
  }
  return normalizeAnswer(cleaned) === normalizeAnswer(word);
}

function escapeRe(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function clozeSentence(c, example, match) {
  const sample = example !== undefined ? (example || '') : (c?.example || '');
  if (!sample) return null;
  const span = match !== undefined ? match : c?.match;
  if (Array.isArray(span) && span.length === 2 && span.every(Number.isInteger)
      && span[0] >= 0 && span[0] < span[1] && span[1] <= sample.length) {
    return sample.slice(0, span[0]) + '______' + sample.slice(span[1]);
  }
  const term = String(c?.word || '').trim().replace(/^[〜～]+|[〜～]+$/g, '');
  if (!term) return null;
  const pattern = c.lang === 'ja'
    ? new RegExp(escapeRe(term), 'i')
    : new RegExp('\\b' + escapeRe(term) + '\\b', 'i');
  const found = pattern.exec(sample);
  if (!found) return null;
  return sample.slice(0, found.index) + '______' + sample.slice(found.index + found[0].length);
}

function cardExamples(c) {
  const list = Array.isArray(c?.examples)
    ? c.examples.filter(item => item && typeof item.text === 'string' && item.text.trim())
    : [];
  if (list.length) return list.slice(0, 5);
  return c?.example ? [{ text: c.example, match: c.match, track: c.track }] : [];
}

function currentExample(c) {
  const examples = cardExamples(c);
  if (!examples.length) return { text: '', match: null, track: c?.track || '' };
  exampleIndex = Math.max(0, Math.min(exampleIndex, examples.length - 1));
  return examples[exampleIndex];
}

function toast(text) {
  $('toast').textContent = text;
  clearTimeout(timer);
  if (text) {
    timer = setTimeout(() => { $('toast').textContent = ''; }, 3200);
  }
}

function element(tag, text, cls) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null && text !== '') node.textContent = text;
  if (cls) node.className = cls;
  return node;
}

const TAG_STYLE_MAP = {
  N5: 'tag-n5', N4: 'tag-n4', N3: 'tag-n3', N2: 'tag-n2', N1: 'tag-n1',
  'CET-4': 'tag-cet4', 'CET-6': 'tag-cet6', '考研': 'tag-kaoyan',
  '专四': 'tag-tem4', 'TEM-4': 'tag-tem4', '雅思': 'tag-ielts', 'IELTS': 'tag-ielts',
  '托福': 'tag-toefl', 'TOEFL': 'tag-toefl', '专八': 'tag-tem8', 'TEM-8': 'tag-tem8',
  GRE: 'tag-gre'
};
const TAG_DISPLAY_MAP = { 'TEM-4': '专四', 'TEM-8': '专八', IELTS: '雅思', TOEFL: '托福' };

function cardExamTags(c) {
  const raw = Array.isArray(c?.level_tags) ? c.level_tags : [];
  if (raw.length && !(raw.length === 1 && raw[0] === 'JLPT')) {
    return raw.map(t => TAG_DISPLAY_MAP[t] || t);
  }
  if (c?.level && c.level !== '未分级') {
    const cleaned = c.level.replace(/^JLPT\s+/, '');
    if (cleaned) return [cleaned];
  }
  return [];
}

function cardTagNodes(c, { max = 10, showFreq = false, showStatus = false, showUngraded = true } = {}) {
  const nodes = [];
  const tags = cardExamTags(c);
  if (tags.length) {
    tags.slice(0, max).forEach(label => {
      nodes.push(element('span', label, 'tag ' + (TAG_STYLE_MAP[label] || '')));
    });
    if (tags.length > max) {
      const more = element('span', '+' + (tags.length - max), 'tag tag-pos');
      more.title = tags.slice(max).join(' / ');
      nodes.push(more);
    }
  } else if (showUngraded) {
    nodes.push(element('span', '未分级', 'tag tag-ungraded'));
  }
  if (showFreq && (c.songs >= 3 || c.occurrences >= 5)) {
    const freq = element('span', '高频', 'tag tag-freq');
    freq.title = (c.songs || 0) + ' 首 · ' + (c.occurrences || 0) + ' 次';
    nodes.push(freq);
  }
  if (showStatus) {
    if (c.trouble) nodes.push(element('span', '错题', 'tag tag-trouble'));
    else if (c.mistakes >= 2) nodes.push(element('span', '易错', 'tag tag-trouble'));
  }
  return nodes;
}

function view() {
  const id = location.hash.slice(1);
  if (id === 'playlists') {
    booksTab = 'mine';
    booksTabInitialized = true;
    return 'books';
  }
  return Object.hasOwn(views, id) ? id : 'today';
}

function setBooksTab(tab, focusTab = false) {
  booksTab = tab;
  booksTabInitialized = true;
  bookTabs.forEach(button => {
    const active = button.dataset.bookTab === tab;
    button.setAttribute('aria-selected', String(active));
    button.tabIndex = active ? 0 : -1;
    if (active && focusTab) button.focus();
  });
  $('libraryPanel').hidden = tab !== 'library';
  $('myBooksPanel').hidden = tab !== 'mine';
  if (model && view() === 'books') {
    const book = model.study.books.find(item => item.id === model.study.active);
    const priority = model.study.playlists.find(item => item.id === model.study.priority);
    $('date').textContent =
      tab === 'mine'
        ? (priority ? '当前优先  /  ' + priority.name : '词书  /  我的词书')
        : (priority ? '当前优先  /  ' + priority.name + '（内置词库备用）' : '正在学习  /  ' + (book ? book.name : ''));
    if (tab === 'mine') renderBooks();
    if (tab === 'library' && !draft && book) editBook(book);
  }
}

bookTabs.forEach((button, index) => {
  button.onclick = () => setBooksTab(button.dataset.bookTab);
  button.onkeydown = e => {
    let next = -1;
    if (e.key === 'ArrowRight') next = (index + 1) % bookTabs.length;
    else if (e.key === 'ArrowLeft') next = (index - 1 + bookTabs.length) % bookTabs.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = bookTabs.length - 1;
    if (next >= 0) {
      e.preventDefault();
      setBooksTab(bookTabs[next].dataset.bookTab, true);
    }
  };
});

function navigate() {
  const currentView = view();
  $('title').textContent = views[currentView];
  document.title = views[currentView] + ' · 顺手背词';
  all('nav a').forEach(node => {
    const isActive = node.hash === '#' + currentView;
    node.classList.toggle('active', isActive);
    if (isActive) node.setAttribute('aria-current', 'page');
    else node.removeAttribute('aria-current');
  });
  all('.page').forEach(node => { node.hidden = !model || node.id !== currentView; });
  if (currentView !== 'today') selected = null;
  if (!model) return;
  const { study } = model;
  const book = study.books.find(b => b.id === study.active);
  const playlist = study.playlists.find(b => b.id === study.priority);
  if (['review', 'mistakes'].includes(currentView)) {
    $('date').textContent = (playlist ? playlist.name + ' + ' : '') + book.name + '   ·   第 ' + book.start + '–' + book.end + ' 词';
  } else if (currentView === 'create') {
    $('date').textContent = '歌单 · 歌词 · 文本生词提取';
  } else if (currentView === 'books') {
    setBooksTab(booksTab);
    if (booksTab === 'library') {
      if (!draft) editBook(book);
      else markCurrent();
    }
  } else {
    const now = new Date();
    $('date').textContent = now.toLocaleDateString('zh-CN', { month: 'long', day: 'numeric' }) + ' · ' + now.toLocaleDateString('zh-CN', { weekday: 'long' });
  }
  if (currentView === 'today') renderCard();
  if (currentView === 'books' && booksTab === 'mine') renderBooks();
}

function connectivity(ok) {
  online = ok;
  $('offline').hidden = ok;
  $('health').classList.toggle('live', ok);
  $('health').textContent = ok ? '本地桥接在线' : '正在重连';
  all('[data-pref], [data-grade], #masterWord').forEach(n => { n.disabled = !ok; });
  all('[data-mode], #starWord').forEach(n => { n.disabled = !ok; });
  if (draft) $('saveBook').disabled = !ok || !valid() || saving;
  updateUpload();
  if (!ok) all('.agent button').forEach(n => { n.disabled = true; });
}

async function refresh() {
  const seq = ++serial;
  try {
    const r = await fetch('/status?' + new URLSearchParams(pages), { cache: 'no-store' });
    if (!r.ok) throw Error();
    const data = await r.json();
    if (seq !== serial) return;
    if (model && (model.study.active !== data.study.active || model.study.revision !== data.study.revision)) {
      selected = null;
    }
    if (model && (model.study.active !== data.study.active || model.study.total !== data.study.total) && view() !== 'books') {
      draft = null;
    }
    model = data;
    if (!booksTabInitialized) {
      booksTab = data.study.priority ? 'mine' : 'library';
      booksTabInitialized = true;
    }
    pages.review = data.study.reviewPage;
    pages.mistake = data.study.mistakePage;
    connectivity(true);
    render();
  } catch {
    if (seq === serial) connectivity(false);
  }
}

function send(action, data) {
  return fetch('/' + action, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Word-Pause': '1' },
    body: JSON.stringify(data)
  });
}

async function post(action, data) {
  const response = await send(action, data);
  const result = await response.json();
  if (!response.ok) throw Error(result.error || '操作失败');
  return result;
}

function renderSampleContent(sample, match, masked) {
  const target = $('sample');
  if (!sample) {
    target.textContent = '';
    return;
  }
  if (masked) {
    const parts = sample.split('______');
    const nodes = [];
    parts.forEach((part, i) => {
      if (i > 0) nodes.push(element('strong', '______'));
      if (part) nodes.push(document.createTextNode(part));
    });
    target.replaceChildren(...nodes);
    return;
  }
  if (Array.isArray(match) && match.length === 2 && match.every(Number.isInteger)) {
    const chars = [...sample];
    const start = Math.max(0, Math.min(match[0], chars.length));
    const end = Math.max(start, Math.min(match[1], chars.length));
    target.replaceChildren(
      chars.slice(0, start).join(''),
      element('strong', chars.slice(start, end).join('')),
      chars.slice(end).join('')
    );
    return;
  }
  const term = (card?.word || '').replace(/[〜～]/g, '');
  const index = sample.toLowerCase().indexOf(term.toLowerCase());
  if (
    index >= 0 &&
    term &&
    (card.lang === 'ja' || (!/[a-z]/i.test(sample[index - 1] || '') && !/[a-z]/i.test(sample[index + term.length] || '')))
  ) {
    target.replaceChildren(
      sample.slice(0, index),
      element('strong', sample.slice(index, index + term.length)),
      sample.slice(index + term.length)
    );
  } else {
    target.textContent = sample;
  }
}

function renderUserTags() {
  const tags = Array.isArray(card?.user_tags) ? card.user_tags : [];
  $('tagForm').hidden = !card;
  $('userChips').replaceChildren(...tags.map(tag => {
    const chip = element('span', '', 'tag-chip');
    chip.append(document.createTextNode(tag));
    const remove = element('button', '×');
    remove.type = 'button';
    remove.title = '删除标签 ' + tag;
    remove.setAttribute('aria-label', '删除标签 ' + tag);
    remove.onclick = () => updateUserTags(tags.filter(item => item !== tag));
    chip.append(remove);
    return chip;
  }));
  $('tagInput').disabled = !online || tags.length >= 8;
  $('tagInput').placeholder = tags.length >= 8 ? '最多 8 个标签' : '添加自定义标签，回车保存';
}

function autoPlayDictation() {
  clearTimeout(dictationTimer);
  if (practiceMode !== 'dictation' || !card) return;
  dictationTimer = setTimeout(() => {
    if (practiceMode === 'dictation' && card && !practiceChecked && userInteracted) $('sound').click();
  }, 220);
}

function renderCard() {
  const { next, books, active, nextDue, total, hideLowDifficulty: filtered } = model.study;
  const current = books.find(b => b.id === active);
  const chosen = selected || next;
  const identity = chosen ? chosen.id + ':' + chosen.version : '';
  card = chosen;
  if (cardIdentity !== identity) {
    cardIdentity = identity;
    opened = false;
    practiceChecked = false;
    practiceVerdict = null;
    exampleIndex = 0;
    letterHintShown = false;
    stopAudio();
    const stored = model.study.studyMode;
    practiceMode = MODES.includes(stored) ? stored : 'normal';
    $('answerInput').value = '';
    $('answerVerdict').hidden = true;
    if (chosen) autoPlayDictation();
  }
  $('activeCard').hidden = !card;
  $('complete').hidden = !!card;
  $('exitReview').hidden = !selected;
  $('escHint').hidden = !selected;
  if (!card) {
    if (!total) {
      $('completeTitle').textContent = filtered ? '当前难度过滤下没有可学词条' : '当前词书暂无词条';
      $('nextTime').textContent = filtered
        ? '你可以在「我的词书」中放宽跳过的难度等级，或切换到其他词书。'
        : '去「单词书」选择一本词书或调整范围即可开始学习。';
    } else if (nextDue) {
      $('completeTitle').textContent = '这一轮学完了';
      $('nextTime').textContent = '下次复习在 ' + dateText(nextDue);
    } else {
      $('completeTitle').textContent = '这一轮学完了';
      $('nextTime').textContent = '暂无到期复习词，可以先休息或切换新的学习范围。';
    }
    return;
  }
  const kind = selected ? '自主复习' : card.version ? '到期复习' : '新词';
  $('kind').textContent = card.track ? '歌单 · ' + kind : kind;
  $('word').lang = card.lang;
  $('sound').title = '播放发音 (R)';
  $('sound').setAttribute('aria-label', '播放发音');
  $('currentBook').href = '#books';
  $('currentBook').textContent = card.book + '  ›';
  $('currentBook').onclick = () => {
    booksTab = card.playlist ? 'mine' : 'library';
    booksTabInitialized = true;
  };
  const num = card.playlist ? card.number : Math.max(1, card.number - current.start + 1);
  const denom = card.bookSize || current.end - current.start + 1;
  $('number').textContent = String(num).padStart(2, '0') + ' / ' + denom;
  $('word').style.setProperty('--length', Math.max(7, card.word.length));
  ['word', 'ipa', 'sample'].forEach(k => { $(k).lang = card.lang; });
  ['word', 'ipa', 'meaning', 'pos'].forEach(key => { $(key).textContent = card[key] || ''; });
  const tagNodes = cardTagNodes(card, { max: 8, showFreq: true, showStatus: true, showUngraded: false });
  if (card.pos && card.lang === 'ja') tagNodes.unshift(element('span', card.pos, 'tag tag-pos'));
  (card.user_tags || []).forEach(tag => tagNodes.push(element('span', tag, 'tag tag-user')));
  $('wordTags').replaceChildren(...tagNodes);
  $('wordTags').hidden = !tagNodes.length;

  // Star + mode controls
  $('starWord').textContent = card.starred ? '★' : '☆';
  $('starWord').classList.toggle('starred', Boolean(card.starred));
  $('starWord').setAttribute('aria-pressed', String(Boolean(card.starred)));
  $('starWord').title = card.starred ? '取消收藏' : '收藏单词';
  $('starWord').setAttribute('aria-label', card.starred ? '取消收藏' : '收藏单词');
  all('[data-mode]').forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.mode === practiceMode)));
  renderUserTags();

  const examples = cardExamples(card);
  const example = currentExample(card);
  let effMode = practiceMode;
  if (effMode === 'cloze' && !clozeSentence(card, example.text, example.match)) effMode = 'spell';
  const isPractice = effMode !== 'normal';
  const revealed = isPractice ? practiceChecked : opened;
  const isJa = card.lang === 'ja';
  const hasJaRuby = isJa && Boolean(card.ipa) && card.ipa !== card.word;
  $('word').hidden = !(effMode === 'normal' || practiceChecked);
  // Hide Japanese kana reading by default; show it as ruby furigana above the word inside the revealed meaning.
  $('ipa').hidden = isJa || !card.ipa || effMode === 'dictation' || (effMode === 'cloze' && !practiceChecked);
  const rubyWrap = $('rubyWrap');
  const rubyTerm = $('rubyTerm');
  if (revealed && hasJaRuby) {
    rubyTerm.replaceChildren(document.createTextNode(card.word), element('rt', card.ipa));
    rubyWrap.hidden = false;
  } else {
    rubyWrap.hidden = true;
    rubyTerm.replaceChildren();
  }
  $('dictationPlay').hidden = effMode !== 'dictation' || practiceChecked;
  $('sound').title = effMode === 'dictation' ? '重听发音' : '播放发音 (R)';
  $('sound').setAttribute('aria-label', effMode === 'dictation' ? '重听发音' : '播放发音');

  const sampleText = example.text || '';
  const context = $('sample').closest('.context');
  let showContext = false;
  if (effMode === 'normal') {
    showContext = Boolean(sampleText);
    renderSampleContent(sampleText, example.match, false);
  } else if (effMode === 'cloze') {
    showContext = true;
    if (practiceChecked) renderSampleContent(sampleText, example.match, false);
    else renderSampleContent(clozeSentence(card, sampleText, example.match) || sampleText, null, true);
  } else if (practiceChecked) {
    showContext = Boolean(sampleText);
    renderSampleContent(sampleText, example.match, false);
  }
  context.hidden = !showContext;
  const track = example.track || card.track || '';
  $('sampleSource').hidden = !track || !showContext;
  $('sampleSource').textContent = track ? '《' + track + '》' : '';
  $('exampleTools').hidden = !showContext || !examples.length;
  const multi = examples.length > 1;
  $('examplePrev').hidden = !multi;
  $('exampleNext').hidden = !multi;
  $('exampleCounter').hidden = !multi;
  $('exampleCounter').textContent = (exampleIndex + 1) + ' / ' + examples.length;
  $('readExample').hidden = !sampleText.trim();

  const prompt = $('practicePrompt');
  if (isPractice && !practiceChecked) {
    prompt.hidden = false;
    if (effMode === 'dictation') {
      prompt.textContent = MODE_HINTS.dictation;
    } else {
      const meaning = ((card.pos ? card.pos + '  ' : '') + (card.meaning || '')).trim() || MODE_HINTS[effMode];
      const first = ([...(card.word || '')].find(ch => !/[〜～\s]/.test(ch)) || '');
      prompt.textContent = meaning + (effMode === 'spell' && letterHintShown && first ? ' · 首字母 ' + first : '');
    }
  } else {
    prompt.hidden = true;
  }
  $('practiceBox').hidden = !isPractice;
  $('answerInput').hidden = practiceChecked;
  $('checkAnswer').hidden = practiceChecked;
  $('hintLetter').hidden = practiceChecked || effMode !== 'spell';
  $('hintLetter').textContent = letterHintShown ? '已提示首字母' : '首字母提示';
  $('hintLetter').setAttribute('aria-pressed', String(letterHintShown));
  $('showAnswer').hidden = practiceChecked || effMode !== 'cloze';
  $('answerInput').disabled = practiceChecked || !online;
  $('checkAnswer').disabled = !online;
  const verdict = $('answerVerdict');
  if (practiceVerdict) {
    verdict.hidden = false;
    verdict.textContent = practiceVerdict.text;
    verdict.className = 'answer-verdict ' + (practiceVerdict.cls || 'neutral');
  } else {
    verdict.hidden = true;
  }

  $('gloss').textContent = card.gloss || '';
  $('gloss').hidden = !card.gloss;
  $('solution').hidden = !revealed;
  $('reveal').hidden = isPractice || opened;
  grades.forEach((button, i) => {
    button.querySelector('small').textContent = duration(card.intervals[i]);
  });
}

$('exitReview').onclick = () => {
  selected = null;
  opened = false;
  renderCard();
};

async function updateUserTags(tags) {
  if (!online || !card) return;
  try {
    const result = await post('word-tags', { word: card.id, tags });
    card.user_tags = result.tags;
    $('tagInput').value = '';
    renderCard();
    await refresh();
  } catch (e) {
    toast(e.message);
  }
}

async function setPracticeMode(mode) {
  if (!MODES.includes(mode) || !card || practiceMode === mode) return;
  practiceMode = mode;
  practiceChecked = false;
  practiceVerdict = null;
  letterHintShown = false;
  opened = false;
  $('answerInput').value = '';
  stopAudio();
  renderCard();
  if (mode === 'dictation') autoPlayDictation();
  try {
    await post('settings', { study_mode: mode });
    if (model) model.study.studyMode = mode;
  } catch (e) {
    toast(e.message);
  }
}

function checkAnswer() {
  if (!card || practiceMode === 'normal' || practiceChecked || saving) return;
  const text = $('answerInput').value;
  if (!text.trim()) {
    practiceVerdict = { text: '请输入答案', cls: 'neutral' };
    renderCard();
    $('answerInput').focus();
    return;
  }
  const ok = answerCorrect(card, text);
  practiceChecked = true;
  practiceVerdict = {
    text: ok ? '✓ 回答正确 · ' + card.word : '✗ 正确答案：' + card.word,
    cls: ok ? 'correct' : 'wrong'
  };
  renderCard();
}

function revealAnswer() {
  if (!card || practiceMode !== 'cloze' || practiceChecked) return;
  practiceChecked = true;
  practiceVerdict = { text: '答案：' + card.word, cls: 'neutral' };
  renderCard();
}

async function toggleStar() {
  if (!online || !card) return;
  const target = !card.starred;
  try {
    await post('star', { word: card.id, starred: target });
    card.starred = target;
    toast(target ? '已收藏 · ' + card.word : '已取消收藏 · ' + card.word);
    renderCard();
    await refresh();
  } catch (e) {
    toast(e.message);
  }
}

async function masterCurrent() {
  if (!online || !card || saving) return;
  saving = true;
  try {
    await post('master', { word: card.id, version: card.version });
    selected = null;
    opened = false;
    practiceChecked = false;
    practiceVerdict = null;
    toast('已标熟 · ' + card.word);
  } catch (e) {
    toast(e.message);
  } finally {
    await refresh();
    saving = false;
  }
}

function stepExample(delta) {
  if (!card) return;
  const examples = cardExamples(card);
  if (examples.length < 2) return;
  exampleIndex = (exampleIndex + delta + examples.length) % examples.length;
  renderCard();
}

$('starWord').onclick = toggleStar;

$('tagForm').onsubmit = e => {
  e.preventDefault();
  if (!online || !card) return;
  const value = $('tagInput').value.trim();
  if (!value) return;
  const tags = Array.isArray(card.user_tags) ? card.user_tags : [];
  if (tags.length >= 8) return toast('最多添加 8 个标签');
  const tag = value.slice(0, 16);
  if (tags.includes(tag)) {
    $('tagInput').value = '';
    return;
  }
  updateUserTags([...tags, tag]);
};

$('answerInput').addEventListener('keydown', e => {
  if (e.key === 'Enter') {
    e.preventDefault();
    if (!practiceChecked) checkAnswer();
  }
});

$('answerInput').addEventListener('input', () => {
  if (!practiceChecked && practiceVerdict) {
    practiceVerdict = null;
    $('answerVerdict').hidden = true;
  }
});

$('checkAnswer').onclick = checkAnswer;
$('showAnswer').onclick = revealAnswer;
$('masterWord').onclick = masterCurrent;
$('hintLetter').onclick = () => {
  if (!card || practiceMode !== 'spell' || practiceChecked) return;
  letterHintShown = true;
  renderCard();
};
$('dictationPlay').onclick = () => $('sound').click();
$('examplePrev').onclick = () => stepExample(-1);
$('exampleNext').onclick = () => stepExample(1);
all('[data-mode]').forEach(btn => { btn.onclick = () => setPracticeMode(btn.dataset.mode); });

$('readExample').onclick = async () => {
  if (!card) return;
  const example = currentExample(card);
  const text = (example.text || '').trim();
  if (!text) return toast('该词条没有例句');
  stopAudio();
  const lang = card.lang;
  if (!online) {
    speakBrowserFallback(text, lang);
    return;
  }
  const token = soundToken;
  $('readExample').disabled = true;
  $('readExample').setAttribute('aria-busy', 'true');
  try {
    const result = await send('pronounce', { id: card.id, mode: 'example', exampleIndex });
    if (!result.ok) throw Error((await result.json()).error);
    const blob = await result.blob();
    if (token !== soundToken) return;
    audioUrl = URL.createObjectURL(blob);
    audio = new Audio(audioUrl);
    audio.addEventListener('ended', () => { if (token === soundToken) stopAudio(); }, { once: true });
    await audio.play();
  } catch {
    if (token === soundToken) speakBrowserFallback(text, lang);
  } finally {
    if (token === soundToken) {
      $('readExample').disabled = false;
      $('readExample').removeAttribute('aria-busy');
    }
  }
};

document.addEventListener('pointerdown', () => { userInteracted = true; }, { passive: true });
document.addEventListener('keydown', () => { userInteracted = true; }, { passive: true });

function filterListItems(items, key) {
  if (!key || key === 'all') return items;
  if (key === 'starred') return items.filter(c => c.starred);
  if (key.startsWith('tag:')) {
    const tag = key.slice(4);
    return items.filter(c => Array.isArray(c.user_tags) && c.user_tags.includes(tag));
  }
  return items;
}

function renderFilterChips(listId, items, mistakes) {
  const host = $(listId + 'Filters');
  if (!host) return;
  const active = mistakes ? mistakeFilter : reviewFilter;
  const tags = Array.isArray(model.study.userTags) ? model.study.userTags : [];
  const options = [['all', '全部'], ['starred', '★ 收藏'], ...tags.map(tag => ['tag:' + tag, tag])];
  host.replaceChildren(...options.map(([key, label]) => {
    const btn = element('button', label, 'filter-chip');
    btn.type = 'button';
    btn.setAttribute('aria-pressed', String(active === key));
    btn.onclick = () => {
      if (mistakes) mistakeFilter = mistakeFilter === key ? 'all' : key;
      else reviewFilter = reviewFilter === key ? 'all' : key;
      renderList(listId, items, mistakes);
    };
    return btn;
  }));
}

function renderList(id, items, mistakes) {
  const list = $(id + 'List');
  const count = mistakes ? model.study.trouble : model.study.learned;
  const pageSize = model.study.pageSize;
  const show = showMeanings[id];
  $(id + 'Count').textContent = count + ' 个词';
  renderFilterChips(id, items, mistakes);
  list.replaceChildren();
  if (!items.length) {
    list.append(
      element(
        'div',
        mistakes ? '还没有错题。遇到不熟的词，选「再看」即可。' : '学完第一个词后，这里会显示下次复习时间。',
        'empty'
      )
    );
    return;
  }
  const filterKey = mistakes ? mistakeFilter : reviewFilter;
  const visible = filterListItems(items, filterKey);
  if (!visible.length) {
    list.append(element('div', '没有符合该筛选条件的词条。', 'empty'));
    return;
  }
  visible.forEach(c => {
    const due = c.due <= model.study.now;
    const row = element('div', '', 'row');
    const copy = element('div');
    const head = element('b');
    if (c.starred) head.append(element('span', '★', 'star-mark'));
    head.append(document.createTextNode(c.word + (c.lang === 'ja' && c.ipa && c.ipa !== c.word ? '  ·  ' + c.ipa : '')));
    head.lang = c.lang;
    const meta = element('small');
    if (due) meta.append(element('span', '已到期', 'badge-due'));
    const stageText = (mistakes ? '再看 ' + c.mistakes + ' 次 · ' : '') + (due ? '' : dateText(c.due) + ' · ') + (c.stage ? '第 ' + c.stage + ' 阶段' : '初记');
    meta.append(document.createTextNode(stageText));
    copy.append(head);
    const pills = cardTagNodes(c, { max: 4, showFreq: true, showStatus: !mistakes && c.mistakes >= 2, showUngraded: false });
    const userPills = (Array.isArray(c.user_tags) ? c.user_tags : []).map(tag => element('span', tag, 'tag tag-user'));
    if (pills.length || userPills.length) {
      const tagRow = element('div', '', 'row-tags');
      tagRow.append(...pills, ...userPills);
      copy.append(tagRow);
    }
    if (show && c.meaning) {
      copy.append(element('div', (c.pos ? c.pos + '  ' : '') + c.meaning, 'row-meaning'));
    }
    copy.append(meta);
    const btn = element('button', due ? '复习' : '提前复习');
    btn.type = 'button';
    btn.onclick = () => {
      selected = c;
      opened = false;
      location.hash = 'today';
      window.scrollTo(0, 0);
    };
    const actions = element('div', '', 'row-actions');
    actions.append(btn);
    row.append(copy, actions);
    list.append(row);
  });
  if (count > pageSize) {
    const nav = element('div', '', 'cap pages');
    const prev = element('button', '上一页');
    const next = element('button', '下一页');
    prev.type = next.type = 'button';
    const current = pages[id];
    const totalPages = Math.ceil(count / pageSize);
    prev.disabled = !current;
    next.disabled = current + 1 >= totalPages;
    const move = n => {
      pages[id] = n;
      refresh();
      window.scrollTo(0, 0);
    };
    prev.onclick = () => move(current - 1);
    next.onclick = () => move(current + 1);
    nav.append(prev, element('span', (current + 1) + ' / ' + totalPages), next);
    list.append(nav);
  }
}

['review', 'mistake'].forEach(key => {
  const btn = $(key + 'Meanings');
  btn.onclick = () => {
    showMeanings[key] = !showMeanings[key];
    btn.setAttribute('aria-pressed', String(showMeanings[key]));
    btn.textContent = showMeanings[key] ? '隐藏释义' : '显示释义';
    if (model) {
      renderList(key, key === 'review' ? model.study.deck : model.study.mistakes, key === 'mistake');
    }
  };
});

function renderAgents() {
  const { sources, study, bridge, events } = model;
  const prefs = study.settings;
  $('sourceList').replaceChildren();
  for (const [key, s] of Object.entries(sources)) {
    const row = element('div', '', 'agent ' + s.state);
    const logo = element('span', key === 'agy' ? 'A' : 'Z', 'logo ' + key);
    const info = element('div');
    const status = {
      offline: '未打开',
      idle: '等待任务',
      unavailable: '状态不可用',
      working: s.count + ' 个任务执行中'
    };
    const extra = bridge.popup === key ? ' · 已弹出' : (!prefs[key] ? ' · 已暂停' : '');
    info.append(element('b', labels[key]), element('small', status[s.state] + extra));
    const pending = bridge.request === key;
    const button = element('button', pending ? '取消' : '背一个');
    button.type = 'button';
    button.disabled = !online || !bridge.popupOwner || s.state === 'offline' || (!pending && !study.next);
    button.title = bridge.popupOwner ? '切回 ' + labels[key] + ' 窗口立即背一个词' : '当前实例仅提供网页学习（未接管桌面弹窗）';
    button.onclick = async () => {
      try {
        await post('offer', { source: pending ? null : key });
        toast(pending ? '已取消' : '请在 2 分钟内切回 ' + labels[key] + '，词卡会贴在对话输入框旁');
        await refresh();
      } catch (e) {
        toast(e.message);
      }
    };
    row.append(logo, info, button);
    $('sourceList').append(row);
  }
  $('rule').textContent = !bridge.popupOwner
    ? '当前服务以网页模式运行（--no-popup），不接管桌面弹窗。'
    : bridge.request
      ? '切回 ' + labels[bridge.request] + ' 即可看到词卡。'
      : prefs.auto
        ? '发出消息后，Agent 一开始工作，词卡就会弹在当前对话输入框上方。'
        : '自动弹词已暂停。点击「背一个」，再切回对应窗口即可学习。';

  $('runtimeInfo').replaceChildren(
    element('b', '本机运行状态：'),
    document.createTextNode(
      '端口 ' + (bridge.port || location.port || '4173') +
      ' · 进程 PID ' + (bridge.pid || '-') +
      ' · ' + (bridge.popupOwner ? '桌面弹词单实例已锁定（防双弹窗）' : '网页只读监控模式')
    )
  );

  $('events').replaceChildren();
  if (!events.length) {
    $('events').append(element('div', '暂无活动记录。发一条消息给 AGY 或 ZCode 后，这里会显示触发状态。', 'empty'));
    return;
  }
  events.forEach(e => {
    const row = element('div', '', 'event');
    row.append(element('time', e.at), element('b', labels[e.source] || '本机'), element('span', e.text));
    $('events').append(row);
  });
}

function renderGoal(study) {
  const goal = Math.max(1, Number(study.dailyGoal) || 20);
  const today = Number(study.today) || 0;
  const ratio = Math.max(0, Math.min(1, today / goal));
  const circumference = 2 * Math.PI * 18;
  const ring = $('goalProgress');
  ring.style.strokeDasharray = String(circumference);
  ring.style.strokeDashoffset = String(circumference * (1 - ratio));
  $('goalRow').classList.toggle('reached', today >= goal);
  $('dailyGoalText').textContent = today + ' / ' + goal;
  $('goalRing').setAttribute(
    'aria-label',
    '今日已学 ' + today + ' / 目标 ' + goal + (today >= goal ? '，已达成' : '')
  );
}

function renderHeatmap(study) {
  const host = $('heatmap');
  const data = Array.isArray(study.heatmap) ? study.heatmap : [];
  const max = Math.max(1, ...data.map(item => Number(item.count) || 0));
  host.replaceChildren(...data.map(item => {
    const count = Number(item.count) || 0;
    const level = count === 0 ? 0 : Math.min(4, 1 + Math.ceil(count / max * 3));
    const cell = element('span', '', 'heat-cell' + (level ? ' lv' + level : ''));
    cell.title = item.day + ' · ' + count + ' 词';
    cell.setAttribute('aria-label', item.day + ' 学习 ' + count + ' 词');
    return cell;
  }));
  const total = data.reduce((n, item) => n + (Number(item.count) || 0), 0);
  $('heatmapSummary').textContent = data.length + ' 天共 ' + total + ' 词';
}

function renderForecast(study) {
  const host = $('forecast');
  const data = Array.isArray(study.forecast) ? study.forecast : [];
  const max = Math.max(1, ...data.map(item => Number(item.count) || 0));
  host.replaceChildren(...data.map((item, i) => {
    const count = Number(item.count) || 0;
    const day = element('div', '', 'forecast-day' + (i === 0 ? ' today' : '') + (i === 0 && count > 0 ? ' overdue' : ''));
    day.title = item.day + ' · ' + item.label + ' · 到期 ' + count + ' 词';
    const wrap = element('div', '', 'forecast-bar-wrap');
    const bar = element('div', '', 'forecast-bar');
    bar.style.height = count ? Math.max(6, Math.round(count / max * 90)) + 'px' : '4px';
    wrap.append(bar);
    day.append(
      element('b', String(count), 'forecast-count'),
      wrap,
      element('span', item.label || item.day, 'forecast-label')
    );
    return day;
  }));
}

function renderMastered(study) {
  const host = $('masteredList');
  const base = Array.isArray(study.masteredList) ? study.masteredList : [];
  if (!study.masteredCount) masteredExtra = null;
  const extra = Array.isArray(masteredExtra) ? masteredExtra : [];
  const items = [...base];
  extra.forEach(item => {
    if (!items.some(existing => existing.id === item.id)) items.push(item);
  });
  $('masteredCount').textContent = (study.masteredCount || 0) + ' 个词';
  host.replaceChildren();
  if (!items.length) {
    host.append(element('div', '还没有斩词。在词卡上选「熟词」即可移出学习队列。', 'empty'));
    return;
  }
  items.forEach(c => {
    const row = element('div', '', 'row');
    const copy = element('div');
    const head = element('b', c.word + (c.lang === 'ja' && c.ipa && c.ipa !== c.word ? '  ·  ' + c.ipa : ''));
    head.lang = c.lang;
    copy.append(head, element('small', '已掌握 · 可随时恢复学习'));
    const actions = element('div', '', 'row-actions');
    const btn = element('button', '恢复学习');
    btn.type = 'button';
    btn.onclick = async () => {
      try {
        await post('unmaster', { word: c.id });
        masteredExtra = null;
        toast('已恢复学习 · ' + c.word);
        await refresh();
      } catch (e) {
        toast(e.message);
      }
    };
    actions.append(btn);
    row.append(copy, actions);
    host.append(row);
  });
  if ((study.masteredCount || 0) > items.length) {
    const more = element('button', '加载更多已斩词', 'chip-btn');
    more.type = 'button';
    more.onclick = async () => {
      try {
        const pageSize = Math.max(1, Number(study.pageSize) || 50);
        const page = Math.floor(items.length / pageSize);
        const r = await fetch('/mastered?page=' + page, { cache: 'no-store' });
        const data = await r.json();
        if (!r.ok) throw Error(data.error || '读取失败');
        masteredExtra = [...items, ...(data.items || [])];
        renderMastered(study);
      } catch (e) {
        toast(e.message);
      }
    };
    host.append(more);
  }
}

function render() {
  const { study } = model;
  const { deck, learned, today, streak, pending, settings } = study;
  const book = study.books.find(b => b.id === study.active);
  const priority = study.playlists.find(b => b.id === study.priority);
  $('deckTitle').textContent = priority ? priority.name : book.name;
  $('deckTitle').href = '#books';
  const openTargetTab = () => {
    booksTab = priority ? 'mine' : 'library';
    booksTabInitialized = true;
  };
  $('deckTitle').onclick = openTargetTab;
  $('switchDeckLink').onclick = openTargetTab;
  $('deckRange').textContent = priority
    ? '歌单优先 · ' + priority.count + ' 个歌单词'
    : (book.end - book.start + 1 === book.size ? '整本' : '第 ' + book.start + '–' + book.end + ' 词') +
      ' · ' + (book.shuffle ? '乱序' : '顺序');
  $('streak').textContent = streak ? '连续 ' + streak + ' 天' : '今天开始';
  $('learned').textContent = today;
  $('due').textContent = pending;
  $('wrong').textContent = study.trouble;
  $('progress').max = Math.max(1, study.total);
  $('progress').value = learned;
  $('progressText').textContent = learned + ' / ' + study.total;
  all('[data-pref]').forEach(el => {
    const v = settings[el.dataset.pref];
    if (el.type === 'checkbox') el.checked = v;
    else el.value = v;
  });
  if (document.activeElement !== $('dailyGoal')) $('dailyGoal').value = study.dailyGoal ?? 20;
  if (document.activeElement !== $('studyMode')) $('studyMode').value = study.studyMode || 'normal';
  renderGoal(study);
  renderHeatmap(study);
  renderForecast(study);
  renderMastered(study);
  renderAgents();
  renderBooks();
  renderList('review', deck, false);
  renderList('mistake', study.mistakes, true);
  navigate();
}

function flip() {
  if (card && practiceMode === 'normal') {
    opened = true;
    practiceVerdict = null;
    renderCard();
  }
}

async function score(grade) {
  if (!online || !card || saving) return;
  if (practiceMode === 'normal' ? !opened : !practiceChecked) return;
  saving = true;
  const wasTrouble = Boolean(card.trouble);
  try {
    const result = await post('rate', { word: card.id, grade, version: card.version });
    selected = null;
    opened = false;
    practiceChecked = false;
    practiceVerdict = null;
    const prefix = grade === 'again'
      ? '已加入错题本 · '
      : (grade === 'known' && wasTrouble ? '继续巩固 · ' : '');
    toast(prefix + duration(result.seconds) + '复习');
  } catch (e) {
    toast(e.message);
  } finally {
    await refresh();
    saving = false;
  }
}

$('reveal').onclick = flip;

function stopAudio() {
  soundToken++;
  if (audio) audio.pause();
  if (audioUrl) URL.revokeObjectURL(audioUrl);
  audio = audioUrl = null;
  $('sound').disabled = false;
  $('sound').removeAttribute('aria-busy');
  $('readExample').disabled = false;
  $('readExample').removeAttribute('aria-busy');
  window.speechSynthesis?.cancel();
}

function speakBrowserFallback(word, lang) {
  if (!('speechSynthesis' in window)) return toast('当前环境无法播放发音');
  const speech = new SpeechSynthesisUtterance(word);
  speech.lang = lang === 'ja' ? 'ja-JP' : 'en-US';
  const voices = speechSynthesis.getVoices();
  const prefix = lang === 'ja' ? 'ja' : 'en';
  const voice = voices.find(v => v.lang === speech.lang) || voices.find(v => v.lang.toLowerCase().startsWith(prefix));
  if (voices.length && !voice) {
    toast(lang === 'ja' ? '在线发音暂不可用，且系统未安装日语语音包' : '未能播放，请检查英语语音包');
    return;
  }
  if (voice) speech.voice = voice;
  speech.onerror = e => {
    if (!['interrupted', 'canceled'].includes(e.error)) toast('发音播放失败，请稍后重试');
  };
  speechSynthesis.speak(speech);
}

$('sound').onclick = async () => {
  if (!card) return;
  stopAudio();
  const spoken = card.lang === 'ja' ? (card.ipa || card.word).replace(/[〜～]/g, '') : card.word;
  const lang = card.lang;
  if (!online) {
    speakBrowserFallback(spoken, lang);
    return;
  }
  const token = soundToken;
  $('sound').disabled = true;
  $('sound').setAttribute('aria-busy', 'true');
  try {
    const result = await send('pronounce', { id: card.id });
    if (!result.ok) throw Error((await result.json()).error);
    const blob = await result.blob();
    if (token !== soundToken) return;
    audioUrl = URL.createObjectURL(blob);
    audio = new Audio(audioUrl);
    audio.addEventListener('ended', () => { if (token === soundToken) stopAudio(); }, { once: true });
    await audio.play();
  } catch {
    if (token === soundToken) speakBrowserFallback(spoken, lang);
  } finally {
    if (token === soundToken) {
      $('sound').disabled = false;
      $('sound').removeAttribute('aria-busy');
    }
  }
};

grades.forEach(button => { button.onclick = () => score(button.dataset.grade); });

all('[data-pref]').forEach(el => {
  el.onchange = async () => {
    try {
      await post('settings', { [el.dataset.pref]: el.type === 'checkbox' ? el.checked : Number(el.value) });
    } catch (e) {
      toast(e.message);
    }
    await refresh();
  };
});

$('dailyGoal').onchange = async () => {
  const value = Number($('dailyGoal').value);
  if (!Number.isInteger(value) || value < 1 || value > 500) {
    toast('每日目标需为 1 到 500 的整数');
    $('dailyGoal').value = model?.study?.dailyGoal || 20;
    return;
  }
  try {
    await post('settings', { daily_goal: value });
    toast('每日目标已设为 ' + value + ' 词');
  } catch (e) {
    toast(e.message);
  }
  await refresh();
};

$('studyMode').onchange = async () => {
  const mode = $('studyMode').value;
  try {
    await post('settings', { study_mode: mode });
    if (MODES.includes(mode)) {
      practiceMode = mode;
      practiceChecked = false;
      practiceVerdict = null;
      opened = false;
    }
  } catch (e) {
    toast(e.message);
  }
  await refresh();
};

all('[data-playlist-export]').forEach(btn => {
  btn.onclick = () => {
    if (!shownBook) return toast('请先选择一本词书');
    window.location.href = '/export?scope=playlist:' + shownBook + '&format=' + btn.dataset.playlistExport;
  };
});

all('[data-export-format]').forEach(btn => {
  btn.onclick = () => {
    const scope = $('exportScope').value || 'all';
    window.location.href = '/export?scope=' + encodeURIComponent(scope) + '&format=' + btn.dataset.exportFormat;
  };
});

document.addEventListener('keydown', e => {
  if (e.repeat || view() !== 'today' || !card || e.ctrlKey || e.metaKey || e.altKey) return;
  if ($('confirmDeleteDialog').open) return;
  if (e.target.matches('input,select,textarea')) return;
  const inPractice = practiceMode !== 'normal';
  if (e.key === 'Escape' && selected) {
    e.preventDefault();
    selected = null;
    opened = false;
    renderCard();
    return;
  }
  if (inPractice) {
    if (e.key === 'Enter' && !practiceChecked) {
      e.preventDefault();
      checkAnswer();
      return;
    }
    if (practiceChecked && ['1', '2', '3'].includes(e.key)) {
      score(grades[Number(e.key) - 1].dataset.grade);
      return;
    }
    if ((e.key === '4' || e.key.toLowerCase() === 's') && !e.target.matches('a,button')) {
      e.preventDefault();
      masterCurrent();
      return;
    }
    if (e.key.toLowerCase() === 'r' && !e.target.matches('a,button')) {
      e.preventDefault();
      $('sound').click();
    }
    return;
  }
  if ((e.code === 'Space' || e.key === 'Enter') && !opened && !e.target.matches('a,button')) {
    e.preventDefault();
    flip();
    return;
  }
  if (e.key.toLowerCase() === 'r' && !e.target.matches('a,button')) {
    e.preventDefault();
    $('sound').click();
    return;
  }
  if ((e.key === '4' || e.key.toLowerCase() === 's') && !e.target.matches('a,button')) {
    e.preventDefault();
    masterCurrent();
    return;
  }
  if (opened && ['1', '2', '3'].includes(e.key)) {
    score(grades[Number(e.key) - 1].dataset.grade);
  }
});

// Memory curve chart
[1, 3, 7, 14, 30, 60].forEach(n => {
  const bar = element('div', n + ' 天');
  bar.style.height = (30 + Math.round(2.2 * n)) + 'px';
  document.querySelector('.chart').append(bar);
});

// Built-in books & range plan
const covers = {
  dev: ['DEV', '#3b56a2', '开发英语'],
  cet4: ['CET 4', '#327976', '大学四级'],
  cet6: ['CET 6', '#286699', '大学六级'],
  tem4: ['TEM 4', '#725399', '英语专四'],
  tem8: ['TEM 8', '#994162', '英语专八'],
  kaoyan: ['考研', '#b15233', '考研英语'],
  ielts: ['IELTS', '#96602e', '雅思'],
  toefl: ['TOEFL', '#485e95', '托福'],
  gre: ['GRE', '#385663', 'GRE'],
  n5: ['N5', '#217965', '入门'],
  n4: ['N4', '#3674a2', '初级'],
  n3: ['N3', '#7459a0', '中级'],
  n2: ['N2', '#ae5332', '中高级'],
  n1: ['N1', '#973960', '高级']
};

function markCurrent() {
  if (!model || !draft) return;
  all('[data-book]').forEach(el => {
    el.classList.toggle('current', !model.study.priority && el.dataset.book === model.study.active);
    el.setAttribute('aria-pressed', String(el.dataset.book === draft.id));
  });
}

function editBook(book) {
  draft = { ...book };
  all('[data-lang]').forEach(btn => btn.setAttribute('aria-pressed', String(btn.dataset.lang === book.lang)));
  const shelf = $('library');
  if (shelf.dataset.lang !== book.lang) {
    shelf.dataset.lang = book.lang;
    shelf.replaceChildren();
    model.study.books
      .filter(b => b.lang === book.lang)
      .forEach(b => {
        const [abbr, color, short] = covers[b.id];
        const button = element('button', '', 'book');
        button.type = 'button';
        button.dataset.book = b.id;
        const cover = element('span', abbr, 'cover');
        cover.style.setProperty('--color', color);
        cover.setAttribute('aria-hidden', 'true');
        const about = element('span', '', 'book-meta');
        const name = b.lang === 'ja' ? 'JLPT ' + abbr + ' · ' + short : short;
        const titleNode = element('b', name);
        titleNode.title = name;
        about.append(titleNode, element('small', b.size.toLocaleString('zh-CN') + ' 词'));
        button.append(cover, about);
        button.onclick = () => editBook(model.study.books.find(current => current.id === b.id));
        shelf.append(button);
      });
  }
  markCurrent();
  $('bookNote').textContent =
    book.lang === 'ja'
      ? '按假名读音整理，含中文释义和双语例句。JLPT 分级供参考，日语词库仅限非商业用途。'
      : '考试词书按字母排列，已合并书内相同拼写。考试分级来自社区整理，供学习参考。';
  $('planTitle').textContent = book.name;
  $('size').textContent = book.size.toLocaleString('zh-CN') + ' 词';
  $('blocks').replaceChildren(new Option('整本', 'all'), new Option('自定义', 'custom'));
  if (book.size > 100) {
    for (let n = 1; n <= book.size; n += 100) {
      $('blocks').add(new Option('第 ' + n + '–' + Math.min(n + 99, book.size) + ' 词', n));
    }
  }
  $('first').max = $('last').max = book.size;
  $('first').value = book.start;
  $('last').value = book.end;
  $('filter').value = '';
  setOrder(book.shuffle);
  rangeChange();
}

function setOrder(shuffle) {
  draft.shuffle = shuffle;
  all('[data-order]').forEach(btn => btn.setAttribute('aria-pressed', String((btn.dataset.order === 'random') === shuffle)));
}

function valid() {
  return (
    Boolean(draft) &&
    Number.isInteger(draft.start) &&
    Number.isInteger(draft.end) &&
    draft.start >= 1 &&
    draft.start <= draft.end &&
    draft.end <= draft.size
  );
}

function rangeChange() {
  if (!draft) return;
  const start = (draft.start = $('first').valueAsNumber);
  const end = (draft.end = $('last').valueAsNumber);
  const block = (start - 1) % 100 === 0 && end === Math.min(start + 99, draft.size);
  $('blocks').value = start === 1 && end === draft.size ? 'all' : block ? String(start) : 'custom';
  $('rangeText').textContent = valid()
    ? '本次范围共 ' + (end - start + 1).toLocaleString('zh-CN') + ' 词'
    : '请填写 1 至 ' + draft.size + ' 之间的序号，起始序号不能超过结束序号';
  $('rangeText').classList.toggle('invalid', !valid());
  $('saveBook').disabled = !valid() || !online || saving;
  preview(0);
}

function preview(startAt) {
  clearTimeout(previewTimer);
  const seq = ++previewSeq;
  offset = startAt;
  $('prev').disabled = $('next').disabled = true;
  $('examples').replaceChildren();
  $('page').textContent = valid() ? '读取中…' : '调整范围后预览';
  if (!valid()) return;
  previewTimer = setTimeout(async () => {
    try {
      const result = await post('preview', {
        book: draft.id,
        start: draft.start,
        end: draft.end,
        offset,
        query: $('filter').value
      });
      if (seq !== previewSeq) return;
      for (const c of result.items) {
        const row = element('div', '', 'example');
        const term = element('b', c.word);
        term.lang = draft.lang;
        term.title = c.word + '  ' + c.ipa;
        if (draft.lang === 'ja' && c.ipa !== c.word) term.append(element('small', c.ipa));
        const previewTags = cardTagNodes(c, { max: 3, showUngraded: false });
        if (previewTags.length) {
          const tagRow = element('div', '', 'row-tags');
          tagRow.append(...previewTags);
          term.append(tagRow);
        }
        const meaning = element('span', c.meaning);
        meaning.title = c.meaning;
        row.append(element('small', String(c.number)), term, meaning);
        $('examples').append(row);
      }
      $('page').textContent = result.count
        ? (offset + 1) + '–' + (offset + result.items.length) + ' / ' + result.count
        : '没有匹配的词';
      $('prev').disabled = !offset;
      $('next').disabled = offset + result.items.length >= result.count;
    } catch {
      if (seq === previewSeq) $('page').textContent = '预览失败，请检查本地连接';
    }
  }, 150);
}

all('[data-lang]').forEach(btn => {
  btn.onclick = () => {
    if (!model || !draft) return;
    const books = model.study.books.filter(b => b.lang === btn.dataset.lang);
    if (draft.lang !== btn.dataset.lang) {
      editBook(books.find(b => b.id === model.study.active) || books[0]);
    }
  };
});

all('[data-order]').forEach(btn => {
  btn.onclick = () => setOrder(btn.dataset.order === 'random');
});

$('blocks').onchange = () => {
  const value = $('blocks').value;
  if (value === 'custom') {
    $('first').select();
    return;
  }
  $('first').value = value === 'all' ? 1 : Number(value);
  $('last').value = value === 'all' ? draft.size : Math.min(Number(value) + 99, draft.size);
  rangeChange();
};

$('first').oninput = $('last').oninput = rangeChange;
$('filter').oninput = () => preview(0);
$('prev').onclick = () => preview(Math.max(0, offset - 5));
$('next').onclick = () => preview(offset + 5);

$('configure').onsubmit = async e => {
  e.preventDefault();
  if (!valid() || saving || !online) return;
  saving = true;
  $('saveBook').disabled = true;
  const { id: book, start, end, shuffle, name } = draft;
  try {
    await post('plan', { book, start, end, shuffle });
    selected = null;
    opened = false;
    pages = { review: 0, mistake: 0 };
    await refresh();
    draft = null;
    location.hash = 'today';
    toast('已切换到' + name + ' · 共 ' + (end - start + 1).toLocaleString('zh-CN') + ' 词');
  } catch (err) {
    toast(err.message);
  } finally {
    saving = false;
    $('saveBook').disabled = !online || !valid();
  }
};

window.addEventListener('hashchange', () => {
  stopAudio();
  navigate();
  window.scrollTo(0, 0);
});
window.addEventListener('focus', refresh);

// Playlist creation (dedicated tab) & My Books shelf
const PLAYLIST_PALETTE = ['#2b7a78', '#4f5bd5', '#8f4f6b', '#b25e34', '#3d6e9e', '#6f529b'];

$('goCreateBook').onclick = () => { location.hash = 'create'; };
$('emptyCreateBook').onclick = () => { location.hash = 'create'; };

function selectedFiles() {
  return [...$('bookFiles').files, ...[...$('bookFolder').files].filter(file => /\.lrc$/i.test(file.name))];
}

function updateUpload() {
  $('importBook').disabled = importing || !online || !selectedFiles().length;
  $('importNetease').disabled = importing || !online || !$('neteaseUrl').value.trim();
  $('extractTextBtn').disabled = importing || !online || !$('textContent').value.trim();
}

$('bookFiles').onchange = $('bookFolder').onchange = updateUpload;
$('neteaseUrl').oninput = updateUpload;
$('textContent').oninput = updateUpload;

function setStatusBox(id, text, error = false) {
  const node = $(id);
  node.textContent = text;
  node.dataset.error = String(error);
  node.hidden = !text;
}

async function fileText(file) {
  const bytes = await file.arrayBuffer();
  const head = new Uint8Array(bytes, 0, Math.min(2, bytes.byteLength));
  if (head[0] === 255 && head[1] === 254) return new TextDecoder('utf-16le').decode(bytes);
  if (head[0] === 254 && head[1] === 255) return new TextDecoder('utf-16be').decode(bytes);
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    return new TextDecoder('gb18030').decode(bytes);
  }
}

async function openCreatedBook(book, extraNote) {
  shownBook = book.id;
  bookRenderKey = '';
  booksTab = 'mine';
  booksTabInitialized = true;
  $('playlistFilter').value = '';
  await refresh();
  location.hash = 'books';
  toast('已制作「' + book.name + '」· ' + book.count + ' 个词' + (extraNote ? '，' + extraNote : ''));
}

$('playlistForm').onsubmit = async e => {
  e.preventDefault();
  const files = selectedFiles();
  if (!online || importing || !files.length) return;
  if (files.length > 128 || files.reduce((n, file) => n + file.size, 0) > 3 * 1024 * 1024) {
    return setStatusBox('importResult', '一次最多选 128 个文件，文件总大小上限为 3 MB。', true);
  }
  importing = true;
  updateUpload();
  setStatusBox('importResult', '正在从歌词中提取词条…');
  try {
    const sources = await Promise.all(files.map(async file => ({ name: file.name, text: await fileText(file) })));
    const payload = { name: $('bookName').value, language: $('bookLanguage').value, files: sources };
    if (new Blob([JSON.stringify(payload)]).size > 3 * 1024 * 1024) {
      throw Error('文件内容超过 3 MB，请分批导入。');
    }
    const book = await post('playlist', payload);
    setStatusBox(
      'importResult',
      '已生成 ' + book.count + ' 个词并加入「我的词书」。' +
      (book.missing.length ? '\n缺少歌词的歌曲 ' + book.missing.length + ' 首：' + book.missing.join('、') : '')
    );
    $('playlistForm').reset();
    await openCreatedBook(book, book.missing.length ? book.missing.length + ' 首缺歌词已跳过' : '');
  } catch (error) {
    setStatusBox('importResult', error.message || '导入失败', true);
  } finally {
    importing = false;
    updateUpload();
  }
};

$('neteaseForm').onsubmit = async e => {
  e.preventDefault();
  const url = $('neteaseUrl').value.trim();
  if (!online || importing || !url) return;
  importing = true;
  updateUpload();
  setStatusBox('neteaseResult', '正在读取网易云歌单并自动提取歌词…');
  try {
    const book = await post('netease', { url, language: $('neteaseLanguage').value });
    setStatusBox(
      'neteaseResult',
      '已生成 ' + book.count + ' 个词并加入「我的词书」。' +
      (book.fetched_missing ? '\n有 ' + book.fetched_missing + ' 首歌曲没有可用歌词，已自动跳过。' : '')
    );
    $('neteaseUrl').value = '';
    await openCreatedBook(book, book.fetched_missing ? book.fetched_missing + ' 首无歌词已跳过' : '');
  } catch (error) {
    setStatusBox('neteaseResult', error.message || '网易云歌单导入失败', true);
  } finally {
    importing = false;
    updateUpload();
  }
};

$('textForm').onsubmit = async e => {
  e.preventDefault();
  const text = $('textContent').value;
  if (!online || importing || !text.trim()) return;
  if (new TextEncoder().encode(text).length > 1024 * 1024) {
    return setStatusBox('textResult', '文本内容不能超过 1 MB，请分段提取。', true);
  }
  importing = true;
  updateUpload();
  setStatusBox('textResult', '正在从文本中提取生词…');
  try {
    const book = await post('extract-text', {
      name: $('textBookName').value.trim(),
      language: $('textLanguage').value,
      text
    });
    setStatusBox('textResult', '已生成 ' + book.count + ' 个词并加入「我的词书」。');
    $('textForm').reset();
    await openCreatedBook(book, book.missing.length ? book.missing.length + ' 首缺少歌词已跳过' : '');
  } catch (error) {
    setStatusBox('textResult', error.message || '文本提取失败', true);
  } finally {
    importing = false;
    updateUpload();
  }
};

// Native delete confirmation dialog with closedby light-dismiss fallback
const deleteDialog = $('confirmDeleteDialog');
deleteDialog.addEventListener('close', async () => {
  const choice = deleteDialog.returnValue;
  deleteDialog.returnValue = '';
  const target = pendingDeleteBook;
  pendingDeleteBook = null;
  if (choice !== 'confirm' || !target) return;
  try {
    await post('playlist-delete', { book: target.id });
    if (shownBook === target.id) shownBook = 0;
    bookRenderKey = '';
    toast('已删除词书「' + target.name + '」');
    await refresh();
  } catch (e) {
    toast(e.message);
  }
});

if (!('closedBy' in HTMLDialogElement.prototype)) {
  const outside = (e, dialog) => {
    const r = dialog.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  let pressedOutside = false;
  deleteDialog.addEventListener('pointerdown', e => { pressedOutside = outside(e, deleteDialog); });
  deleteDialog.addEventListener('pointerup', e => {
    if (pressedOutside && outside(e, deleteDialog)) deleteDialog.close();
  });
}

function askDeletePlaylist(book) {
  pendingDeleteBook = book;
  $('confirmDeleteText').textContent = '确认删除歌单词书「' + book.name + '」？已记录的学习进度仍会保留在本地数据库中。';
  deleteDialog.showModal();
}

function coverMetaForPlaylist(book, idx) {
  const langs = book.langs || [];
  const label = langs.length === 1 ? (langs[0] === 'ja' ? '日语' : '英语') : '双语';
  const color = PLAYLIST_PALETTE[(book.id || idx) % PLAYLIST_PALETTE.length];
  return [label, color];
}

function renderBooks() {
  const { playlists, priority } = model.study;
  skipBelow = {
    ja: Number(model.study.skipBelow?.ja || 0),
    en: Number(model.study.skipBelow?.en || 0)
  };
  if (playlists.length && !playlists.some(b => b.id === shownBook)) {
    shownBook = (playlists.find(b => b.id === priority) || playlists[0]).id;
  }
  const key = JSON.stringify([
    playlists.map(b => [b.id, b.count, b.tracks, b.name, b.langs]),
    priority,
    shownBook,
    skipBelow.ja,
    skipBelow.en
  ]);
  if (key === bookRenderKey) return;
  bookRenderKey = key;

  $('bookCount').textContent = playlists.length + ' 本';
  $('myBooksEmpty').hidden = playlists.length > 0;
  $('bookList').hidden = playlists.length === 0;

  const list = $('bookList');
  list.replaceChildren();
  playlists.forEach((book, idx) => {
    const isPriority = book.id === priority;
    const isSelected = book.id === shownBook;
    const [badge, color] = coverMetaForPlaylist(book, idx);
    const cardBtn = element('button', '', 'book' + (isPriority ? ' current' : ''));
    cardBtn.type = 'button';
    cardBtn.setAttribute('aria-pressed', String(isSelected));
    const cover = element('span', badge, 'cover');
    cover.style.setProperty('--color', color);
    cover.setAttribute('aria-hidden', 'true');
    const meta = element('span', '', 'book-meta');
    const nameNode = element('b', book.name);
    nameNode.title = book.name;
    meta.append(
      nameNode,
      element('small', book.count.toLocaleString('zh-CN') + ' 词 · ' + Math.max(0, book.tracks - book.missing.length) + ' 首')
    );
    cardBtn.append(cover, meta);
    cardBtn.onclick = () => {
      if (shownBook === book.id) return;
      shownBook = book.id;
      activeTagFilter = '';
      activeStarOnly = false;
      $('starFilterBtn').setAttribute('aria-pressed', 'false');
      $('playlistFilter').value = '';
      renderBooks();
    };
    list.append(cardBtn);
  });

  const book = playlists.find(b => b.id === shownBook);
  $('bookDetail').hidden = !book;
  $('bookDetailEmpty').hidden = Boolean(book);
  if (!book) return;

  const isPriority = book.id === priority;
  $('bookTitle').textContent = book.name;
  $('detailWordCount').textContent = book.count.toLocaleString('zh-CN') + ' 词';
  $('bookInfo').textContent = '正在读取词条…';
  $('bookWords').replaceChildren();
  playlistCards = [];

  $('learnPlaylist').textContent = isPriority ? '继续学习这本书' : '去学习这本书';
  $('learnPlaylist').onclick = async () => {
    try {
      if (model.study.priority !== book.id) {
        await post('priority', { book: book.id });
        await refresh();
      }
      location.hash = 'today';
    } catch (e) {
      toast(e.message);
    }
  };

  $('togglePriority').textContent = isPriority ? '取消优先' : '设为优先';
  $('togglePriority').className = isPriority ? 'is-priority' : '';
  $('togglePriority').onclick = async () => {
    try {
      await post('priority', { book: isPriority ? 0 : book.id });
      toast(isPriority ? '已取消歌单优先' : '已将「' + book.name + '」设为优先学习');
      await refresh();
    } catch (e) {
      toast(e.message);
    }
  };

  $('deletePlaylist').onclick = () => askDeletePlaylist(book);

  const langs = book.langs || [];
  $('skipJaWrap').hidden = !langs.includes('ja');
  $('skipEnWrap').hidden = !langs.includes('en');
  $('skipJa').value = String(skipBelow.ja);
  $('skipEn').value = String(skipBelow.en);
  updateSkipHint(book.count, book.count);

  loadBookWords(book.id, key);
}

function passesDifficulty(card) {
  if (!card.level_rank) return true;
  const threshold = Number(skipBelow[card.lang] || 0);
  return card.level_rank > threshold;
}

function updateSkipHint(afterFilter, total) {
  const skipped = Math.max(0, total - afterFilter);
  const parts = [];
  if (!$('skipJaWrap').hidden && skipBelow.ja > 0) {
    parts.push('日语跳过 N' + (6 - skipBelow.ja) + ' 及以下');
  }
  if (!$('skipEnWrap').hidden && skipBelow.en > 0) {
    const map = { 1: '基础', 2: '中级及以下', 3: '进阶及以下' };
    parts.push('英语跳过' + map[skipBelow.en]);
  }
  $('skipHint').textContent = parts.length
    ? parts.join('，') + ' · 已跳过 ' + skipped + ' 词（未分级词保留，学习队列同步生效）'
    : '当前未跳过任何难度等级，修改后网页和桌面词卡同步生效。';
}

async function loadBookWords(id, key) {
  try {
    const book = await post('playlist-detail', { book: id });
    if (key !== bookRenderKey) return;
    $('bookInfo').textContent = book.missing.length
      ? '缺少歌词 · ' + book.missing.join('、')
      : '按出现歌曲数和出现次数排序';
    playlistCards = book.cards;
    playlistPage = 0;
    renderPlaylistWords();
  } catch (e) {
    if (key === bookRenderKey) $('bookInfo').textContent = e.message;
  }
}

const TAG_ORDER = ['N5', 'N4', 'N3', 'N2', 'N1', 'CET-4', 'CET-6', '考研', '专四', '雅思', '托福', '专八', 'GRE', '未分级'];

function renderTagSummary(cards) {
  const counts = new Map();
  cards.forEach(c => {
    const tags = cardExamTags(c);
    if (!tags.length) counts.set('未分级', (counts.get('未分级') || 0) + 1);
    else tags.forEach(t => counts.set(t, (counts.get(t) || 0) + 1));
  });
  const ordered = TAG_ORDER.filter(t => counts.has(t));
  const summary = $('tagSummary');
  summary.replaceChildren();
  summary.hidden = !ordered.length;
  ordered.forEach(label => {
    const btn = element('button', '', 'tag-stat ' + (label === '未分级' ? 'tag-ungraded' : (TAG_STYLE_MAP[label] || 'tag')));
    btn.type = 'button';
    btn.setAttribute('aria-pressed', String(activeTagFilter === label));
    btn.title = activeTagFilter === label ? '点击取消筛选' : '只看「' + label + '」词条';
    btn.append(document.createTextNode(label + ' '), element('em', String(counts.get(label))));
    btn.onclick = () => {
      activeTagFilter = activeTagFilter === label ? '' : label;
      playlistPage = 0;
      renderPlaylistWords();
    };
    summary.append(btn);
  });
}

function renderPlaylistWords() {
  const query = $('playlistFilter').value.trim().toLowerCase();
  const afterDiff = playlistCards.filter(passesDifficulty);
  renderTagSummary(afterDiff);
  const afterTag = activeTagFilter
    ? afterDiff.filter(c => {
        const tags = cardExamTags(c);
        return activeTagFilter === '未分级' ? !tags.length : tags.includes(activeTagFilter);
      })
    : afterDiff;
  const afterStar = activeStarOnly ? afterTag.filter(c => c.starred) : afterTag;
  const visible = query
    ? afterStar.filter(card =>
        [card.word, card.ipa, card.meaning, card.track].some(v => (v || '').toLowerCase().includes(query))
      )
    : afterStar;
  updateSkipHint(afterDiff.length, playlistCards.length);
  const pageSize = 50;
  const pageCount = Math.max(1, Math.ceil(visible.length / pageSize));
  playlistPage = Math.min(playlistPage, pageCount - 1);
  const start = playlistPage * pageSize;
  $('wordCount').textContent = '显示 ' + visible.length + ' / ' + playlistCards.length + ' 个词'
    + (activeTagFilter ? ' · 标签：' + activeTagFilter : '')
    + (activeStarOnly ? ' · 仅收藏' : '');
  $('wordPage').textContent = visible.length ? (playlistPage + 1) + ' / ' + pageCount : '没有符合条件的词';
  $('wordPrev').disabled = playlistPage === 0;
  $('wordNext').disabled = playlistPage + 1 >= pageCount;
  $('bookWords').replaceChildren(
    ...visible.slice(start, start + pageSize).map(card => {
      const item = element('li');
      const term = element('span', card.word, 'playlist-word');
      term.lang = card.lang;
      const star = element('button', card.starred ? '★' : '☆', 'word-star' + (card.starred ? ' starred' : ''));
      star.type = 'button';
      star.title = card.starred ? '取消收藏' : '收藏单词';
      star.setAttribute('aria-label', card.starred ? '取消收藏 ' + card.word : '收藏 ' + card.word);
      star.setAttribute('aria-pressed', String(Boolean(card.starred)));
      star.onclick = async e => {
        e.stopPropagation();
        try {
          await post('star', { word: card.id, starred: !card.starred });
          card.starred = !card.starred;
          renderPlaylistWords();
          await refresh();
        } catch (err) {
          toast(err.message);
        }
      };
      item.append(term, star);
      const tags = element('span', '', 'inline-tags');
      tags.append(...cardTagNodes(card, { max: 6, showFreq: true, showUngraded: true }));
      (Array.isArray(card.user_tags) ? card.user_tags : []).forEach(tag => {
        tags.append(element('span', tag, 'tag tag-user'));
      });
      item.append(tags, document.createTextNode('　' + card.meaning));
      item.append(element('small', card.songs + ' 首 · ' + card.occurrences + ' 次 · 《' + card.track + '》'));
      return item;
    })
  );
}

$('starFilterBtn').onclick = () => {
  activeStarOnly = !activeStarOnly;
  $('starFilterBtn').setAttribute('aria-pressed', String(activeStarOnly));
  playlistPage = 0;
  renderPlaylistWords();
};

$('playlistFilter').oninput = () => {
  playlistPage = 0;
  renderPlaylistWords();
};

async function saveSkipFilter() {
  try {
    const ja = Number($('skipJa').value);
    const en = Number($('skipEn').value);
    await post('priority-filter', { ja, en });
    playlistPage = 0;
    await refresh();
  } catch (e) {
    toast(e.message);
  }
}

$('skipJa').onchange = saveSkipFilter;
$('skipEn').onchange = saveSkipFilter;

$('wordPrev').onclick = () => {
  playlistPage = Math.max(0, playlistPage - 1);
  renderPlaylistWords();
};
$('wordNext').onclick = () => {
  playlistPage++;
  renderPlaylistWords();
};

const stream = new EventSource('/events');
stream.onopen = refresh;
stream.onmessage = refresh;
stream.onerror = () => connectivity(false);
refresh();
