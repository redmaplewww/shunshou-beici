"""Non-activating Windows owned popover. No browser or host modification required."""
from __future__ import annotations

import ctypes
import html
import re
import sqlite3
import sys
import threading
import time
import webbrowser
from pathlib import Path

import psutil
import win32api
import win32con as wc
import win32gui as gui
import win32process
from PySide6.QtCore import Qt, QTimer, QPoint, QVariantAnimation, QEasingCurve, Signal, QEvent
from PySide6.QtGui import QIcon, QPainter, QPolygon, QColor
from PySide6.QtWidgets import (QApplication, QFrame, QGraphicsDropShadowEffect, QHBoxLayout,
                               QLabel, QLineEdit, QMenu, QPushButton, QSystemTrayIcon, QVBoxLayout, QWidget)

from watchers import LABELS
from composer import Locator, Target, Probe, Pending, placement, resolve
from study import answer_correct, cloze_sentence, card_examples

EXE = {"antigravity.exe": "agy", "zcode.exe": "zcode"}
ICON = str(Path(__file__).with_name('mark.svg'))


def host_windows():
    windows = {}
    def visit(h, _):
        try:
            if (not gui.IsWindowVisible(h) or gui.GetClassName(h) != 'Chrome_WidgetWin_1'
                    or gui.GetWindow(h, wc.GW_OWNER)):
                return True
            pid = win32process.GetWindowThreadProcessId(h)[1]
            proc = psutil.Process(pid)
            key = EXE.get(proc.name().lower())
            if key:
                windows[h] = key, proc.create_time()
        except (psutil.Error, gui.error, OSError):
            pass
        return True
    try:
        gui.EnumWindows(visit, None)
    except gui.error:
        return {}
    return windows


def motion_allowed():
    enabled = ctypes.c_int(1)
    # SPI_GETCLIENTAREAANIMATION follows the Windows accessibility preference.
    ctypes.windll.user32.SystemParametersInfoW(0x1042,0,ctypes.byref(enabled),0)
    return bool(enabled.value)


def say(word, lang, report):
    import pythoncom
    pythoncom.CoInitialize()
    try:
        from win32com.client import Dispatch
        speaker = Dispatch("SAPI.SpVoice")
        voices = speaker.GetVoices("Language="+("411" if lang=="ja" else "409"))
        if not voices.Count:
            report.emit(lang, '缺少日语语音包' if lang=='ja' else '缺少英语语音包')
            return
        speaker.Voice = voices.Item(0)
        speaker.Speak(word)
    except Exception:
        report.emit(lang,'发音不可用')
    finally:
        pythoncom.CoUninitialize()


CSS = """
QFrame#paper { background:#ffffff; border:1px solid #d9e0ee; border-radius:18px; }
QLabel, QPushButton { color:#19254a; font-family:'Microsoft YaHei UI'; font-size:13px; background:transparent; }
QLabel#byline { color:#505bde; font-size:12px; font-weight:600; }
QLabel#term { font-family:Georgia; font-weight:bold; font-size:32px; }
QLabel#ipa { color:#677392; font-family:'Segoe UI'; font-size:16px; }
QLabel#sample { color:#455273; font-family:'Segoe UI'; font-size:15px; }
QLabel#translation {font-size:16px; font-weight:600; }
QPushButton { border:0; border-radius:9px; padding:7px 6px; font-weight:600; }
QPushButton:hover {background:#edf1ff;}
QPushButton#x { font:20px 'Segoe UI'; color:#737f9c; padding:0px; }
QPushButton#play {font-size:12px;color:#505bde; padding:4px 8px;background:#f1f3ff;}
QPushButton#reveal { background:#505bde; color:#fff; padding:8px; }
QPushButton#reveal:hover { background:#3c47c8; }
QPushButton#again { color:#ac435b; background:#ffedf1; }
QPushButton#hard { color:#926324; background:#fff4db; }
QPushButton#known { color:#14715c; background:#def6ee; }
QPushButton#again:hover { background:#ffdbe3; }
QPushButton#hard:hover { background:#ffe9b6; }
QPushButton#known:hover { background:#c2efdf; }
QPushButton#master { color:#434ec4; background:#eceeff; font-size:12px; padding:5px 10px; border-radius:8px; }
QPushButton#master:hover { background:#dfe3ff; }
QPushButton#star { font:22px 'Segoe UI'; color:#b68a2c; padding:0px; border-radius:8px; }
QPushButton#star:hover { background:#fff5d9; color:#d49400; }
QPushButton#mode { font-size:12px; color:#677392; padding:4px 10px; min-height:22px; border-radius:7px; }
QPushButton#mode:hover { background:#edf1ff; }
QPushButton#mode:checked { background:#eff1ff; color:#505bde; }
QPushButton#exBtn { font-size:14px; color:#505bde; background:#f1f3ff; padding:1px 7px; }
QPushButton#exBtn:hover { background:#dfe3ff; }
QPushButton#readEx { font-size:12px; color:#505bde; padding:2px 7px; background:#f1f3ff; }
QPushButton#check { background:#505bde; color:#fff; padding:5px 12px; }
QPushButton#check:hover { background:#3c47c8; }
QPushButton#reveal { background:#505bde; color:#fff; padding:8px; }
QLineEdit#answer { background:#f7f8fe; border:1px solid #d9e0ee; border-radius:8px; padding:5px 8px;
                   color:#19254a; font-family:'Segoe UI'; font-size:14px; }
QLineEdit#answer:focus { border-color:#505bde; }
QLabel#verdict { font-size:13px; font-weight:600; }
QLabel#translation { font-size:16px; font-weight:600; }
"""

MODE_LABELS = dict(normal='看', spell='拼', dictation='听', cloze='填')
MODE_TITLES = dict(normal='看词', spell='拼写', dictation='听写', cloze='例句填空')


class Card(QWidget):
    voice_error = Signal(str,str)

    def __init__(self, controller):
        super().__init__(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus
                         | Qt.NoDropShadowWindowHint)
        self.ctrl = controller
        self.below = False
        self.mode = 'normal'
        self.checked = False
        self.revealed = False
        self.example_index = 0
        self.input_active = False
        self.examples = []
        self.stacked = False
        self.voice_error.connect(self.speech_hint)
        self.setWindowTitle('顺手背词')
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setStyleSheet(CSS)
        self.setFixedWidth(462)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(14,14,14,17)
        frame = QFrame(self)
        frame.setObjectName("paper")
        outer.addWidget(frame)
        shadow = QGraphicsDropShadowEffect(self)
        shadow.setBlurRadius(25)
        shadow.setOffset(0,4)
        from PySide6.QtGui import QColor
        shadow.setColor(QColor(17,28,70,55))
        frame.setGraphicsEffect(shadow)
        stack = QVBoxLayout(frame)
        stack.setContentsMargins(18,10,18,15)
        stack.setSpacing(6)

        def label(parent, name, wrap=False):
            item = QLabel()
            item.setObjectName(name)
            item.setWordWrap(wrap)
            item.setTextFormat(Qt.PlainText)
            parent.addWidget(item)
            return item

        def button(parent, name, text, handler):
            b = QPushButton(text)
            b.setObjectName(name)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(handler)
            parent.addWidget(b)
            return b

        top = QHBoxLayout()
        top.setSpacing(6)
        stack.addLayout(top)
        label(top,'logo').setPixmap(QIcon(ICON).pixmap(22,22))
        self.byline = label(top,'byline')
        top.addStretch()
        self.master_btn = button(top,'master','熟词',self.master)
        self.master_btn.setToolTip('太简单 / 已掌握，直接标记为熟词')
        self.master_btn.setAccessibleName("标记为熟词")
        self.star = button(top,'star','☆',self.toggle_star)
        self.star.setFixedSize(34,34)
        self.star.setToolTip('收藏 / 取消收藏')
        self.star.setAccessibleName("收藏单词")
        self.close_btn = button(top,'x','×',controller.dismiss)
        self.close_btn.setFixedSize(30,30)
        self.close_btn.setAccessibleName("收起词卡")

        modes = QHBoxLayout()
        modes.setSpacing(4)
        stack.addLayout(modes)
        self.mode_buttons = {}
        for key in ('normal', 'spell', 'dictation', 'cloze'):
            b = QPushButton(MODE_LABELS[key])
            b.setObjectName('mode')
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(MODE_TITLES[key])
            b.setAccessibleName(MODE_TITLES[key])
            b.clicked.connect(lambda _, m=key: self.set_mode(m, persist=True))
            modes.addWidget(b)
            self.mode_buttons[key] = b
        modes.addStretch()
        ipa = QHBoxLayout()
        stack.addLayout(ipa)
        self.term = label(ipa,'term')
        ipa.addSpacing(5)
        self.ipa = label(ipa,'ipa')
        ipa.addStretch()
        self.play = button(ipa,'play','听发音',self.pronounce)
        self.reading = label(stack,'ipa',True)
        self.tags_row = QWidget()
        self.tags_layout = QHBoxLayout(self.tags_row)
        self.tags_layout.setContentsMargins(0, 0, 0, 0)
        self.tags_layout.setSpacing(5)
        self.tags_layout.addStretch()
        stack.addWidget(self.tags_row)
        stack.addSpacing(3)
        self.sample = label(stack,'sample',True)
        self.sample.setTextFormat(Qt.RichText)
        self.example_bar = QWidget()
        exbar = QHBoxLayout(self.example_bar)
        exbar.setContentsMargins(0, 0, 0, 0)
        exbar.setSpacing(4)
        exbar.addStretch()
        self.ex_prev = QPushButton('‹')
        self.ex_prev.setObjectName('exBtn')
        self.ex_prev.setFocusPolicy(Qt.NoFocus)
        self.ex_prev.setCursor(Qt.PointingHandCursor)
        self.ex_prev.setToolTip('上一条例句')
        self.ex_prev.setAccessibleName('上一条例句')
        self.ex_prev.clicked.connect(lambda: self.step_example(-1))
        self.ex_count = QLabel()
        self.ex_count.setObjectName('ipa')
        self.ex_count.setTextFormat(Qt.PlainText)
        self.ex_next = QPushButton('›')
        self.ex_next.setObjectName('exBtn')
        self.ex_next.setFocusPolicy(Qt.NoFocus)
        self.ex_next.setCursor(Qt.PointingHandCursor)
        self.ex_next.setToolTip('下一条例句')
        self.ex_next.setAccessibleName('下一条例句')
        self.ex_next.clicked.connect(lambda: self.step_example(1))
        self.ex_read = QPushButton('读句')
        self.ex_read.setObjectName('readEx')
        self.ex_read.setFocusPolicy(Qt.NoFocus)
        self.ex_read.setCursor(Qt.PointingHandCursor)
        self.ex_read.setToolTip('朗读整句例句')
        self.ex_read.setAccessibleName('朗读例句')
        self.ex_read.clicked.connect(self.pronounce_example)
        exbar.addWidget(self.ex_prev)
        exbar.addWidget(self.ex_count)
        exbar.addWidget(self.ex_next)
        exbar.addWidget(self.ex_read)
        stack.addWidget(self.example_bar)
        self.ruby_box = QWidget()
        ruby_layout = QVBoxLayout(self.ruby_box)
        ruby_layout.setContentsMargins(0, 2, 0, 2)
        ruby_layout.setSpacing(0)
        self.ruby_rt = QLabel()
        self.ruby_rt.setTextFormat(Qt.PlainText)
        self.ruby_rt.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.ruby_rt.setStyleSheet("color:#505bde;font-family:'Yu Gothic UI';font-size:11px;font-weight:600;")
        self.ruby_base = QLabel()
        self.ruby_base.setTextFormat(Qt.PlainText)
        self.ruby_base.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.ruby_base.setStyleSheet("color:#19254a;font-family:'Yu Gothic UI';font-size:18px;font-weight:700;")
        ruby_layout.addWidget(self.ruby_rt)
        ruby_layout.addWidget(self.ruby_base)
        self.ruby_box.hide()
        stack.addWidget(self.ruby_box)
        self.translation = label(stack,'translation',True)
        self.gloss = label(stack,'gloss',True)
        self.gloss.setStyleSheet("color:#64708c; font-size:13px;")

        self.practice = QWidget()
        practice_layout = QVBoxLayout(self.practice)
        practice_layout.setContentsMargins(0, 4, 0, 0)
        practice_layout.setSpacing(6)
        answer_row = QHBoxLayout()
        answer_row.setSpacing(6)
        self.answer = QLineEdit()
        self.answer.setObjectName('answer')
        self.answer.setPlaceholderText('输入答案后按 Enter 检查')
        self.answer.setClearButtonEnabled(True)
        self.answer.setFocusPolicy(Qt.StrongFocus)
        self.answer.returnPressed.connect(self.check_answer)
        self.answer.installEventFilter(self)
        answer_row.addWidget(self.answer, 1)
        self.check_btn = QPushButton('检查')
        self.check_btn.setObjectName('check')
        self.check_btn.setFocusPolicy(Qt.NoFocus)
        self.check_btn.setCursor(Qt.PointingHandCursor)
        self.check_btn.clicked.connect(self.check_answer)
        answer_row.addWidget(self.check_btn)
        self.show_answer = QPushButton('查看答案')
        self.show_answer.setObjectName('readEx')
        self.show_answer.setFocusPolicy(Qt.NoFocus)
        self.show_answer.setCursor(Qt.PointingHandCursor)
        self.show_answer.clicked.connect(self.reveal_answer)
        answer_row.addWidget(self.show_answer)
        practice_layout.addLayout(answer_row)
        self.verdict = QLabel()
        self.verdict.setObjectName('verdict')
        self.verdict.setWordWrap(True)
        self.verdict.setTextFormat(Qt.PlainText)
        self.verdict.hide()
        practice_layout.addWidget(self.verdict)
        stack.addWidget(self.practice)
        stack.addSpacing(3)
        self.reveal = button(stack,'reveal','查看释义',self.flip)
        self.grades = QWidget()
        layout = QHBoxLayout(self.grades)
        layout.setSpacing(6)
        layout.setContentsMargins(0,0,0,0)
        self.buttons = []
        for grade in ('again','hard','known'):
            self.buttons.append(button(layout,grade,'',lambda _, g=grade:self.grade(g)))
        stack.addWidget(self.grades)

    def load(self, card, source, manual):
        self.card = card
        self.byline.setText(LABELS[source] + ('  ·  随手背' if manual else ' 正在工作') +
                            '   /   '+card['book']+('  ·  复习' if card['version'] else '  ·  新词'))
        ja = card['lang']=='ja'
        family = 'Yu Gothic UI' if ja else 'Georgia'
        self.play.setText('听发音')
        self.play.setToolTip('播放单词发音')
        self.term.setText(card['word'])
        for size in (32,28,25,22,19,16):
            self.term.setStyleSheet(f"font-family:'{family}';font-size:{size}px;font-weight:bold;")
            self.term.ensurePolished()
            if self.term.sizeHint().width()<=292:
                break
        reading = card.get('ipa') or ''
        if reading == card.get('word'):
            reading = ''
        self.ipa.setText(reading)
        self.reading.setText(reading)
        for label in (self.ipa,self.reading):
            label.setStyleSheet("font-family:'Yu Gothic UI';font-size:16px;" if ja else "")
        self.stacked = self.ipa.sizeHint().width()+self.term.sizeHint().width()>285
        while self.tags_layout.count():
            item = self.tags_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        tag_colors = {
            'N5': ('#e3f7f0', '#126d57'), 'CET-4': ('#e3f7f0', '#126d57'),
            'N4': ('#e5f1ff', '#215a96'), 'CET-6': ('#e5f1ff', '#215a96'),
            'N3': ('#eceeff', '#434ec4'), '考研': ('#eceeff', '#434ec4'),
            'N2': ('#fff3da', '#8c5a18'), '专四': ('#fff3da', '#8c5a18'),
            '雅思': ('#fff3da', '#8c5a18'), '托福': ('#fff3da', '#8c5a18'),
            'N1': ('#ffebf0', '#a33350'), '专八': ('#ffebf0', '#a33350'),
            'GRE': ('#ffebf0', '#a33350'),
            '高频': ('#f4ecff', '#6741a6'), '错题': ('#ffe6eb', '#a82d48'),
        }
        pills = [t for t in (card.get('level_tags') or []) if t != 'JLPT'][:4]
        if card.get('songs', 0) >= 3 or card.get('occurrences', 0) >= 5:
            pills.append('高频')
        if card.get('trouble'):
            pills.append('错题')
        for text_tag in pills:
            bg, fg = tag_colors.get(text_tag, ('#f0f2f8', '#5b6680'))
            chip = QLabel(text_tag)
            chip.setStyleSheet(
                f"background:{bg};color:{fg};border-radius:5px;padding:1px 6px;"
                "font-family:'Microsoft YaHei UI';font-size:11px;font-weight:600;"
            )
            self.tags_layout.addWidget(chip)
        user_tags = [t for t in (card.get('user_tags') or []) if isinstance(t, str) and t][:8]
        for text_tag in user_tags:
            chip = QLabel(text_tag)
            chip.setStyleSheet(
                "background:transparent;color:#4b5675;border:1px solid #c9d1e4;border-radius:5px;"
                "padding:0px 5px;font-family:'Microsoft YaHei UI';font-size:11px;font-weight:500;"
            )
            self.tags_layout.addWidget(chip)
        self.tags_layout.addStretch()
        self.tags_row.setVisible(bool(pills) or bool(user_tags))
        starred = bool(card.get('starred'))
        self.star.setText('★' if starred else '☆')
        self.star.setToolTip('取消收藏' if starred else '收藏单词')
        self.star.setAccessibleName('取消收藏' if starred else '收藏单词')
        self.examples = card_examples(card)
        if not self.examples:
            self.examples = [dict(text=card.get('example') or '',
                                  match=card.get('match'), track=card.get('track'))]
        self.example_index = 0
        self.checked = False
        self.revealed = False
        self.input_active = False
        self.answer.clear()
        self.verdict.clear()
        self.verdict.hide()
        self._apply_noactivate(True)
        self.sample.setStyleSheet("font-family:'Yu Gothic UI';font-size:16px;" if ja else "")
        self.translation.setText((card['pos']+'  '+card['meaning']).strip())
        if ja and reading:
            self.ruby_rt.setText(reading)
            self.ruby_base.setText(card['word'])
        else:
            self.ruby_rt.clear()
            self.ruby_base.clear()
        self.gloss.setText(card['gloss'])
        self.reveal.setText('查看释义')
        for btn,name,secs in zip(self.buttons,['再看','模糊','记住了'],card['intervals']):
            btn.setText(name + '\n' + (f'{secs//86400} 天后' if secs>=86400 else '10 分钟后'))
        try:
            preferred = self.ctrl.app.study.study_mode
        except AttributeError:
            preferred = 'normal'
        if preferred not in MODE_LABELS:
            preferred = 'normal'
        self.set_mode(preferred, persist=False, reset=False)
        self.adjustSize()
        if preferred == 'dictation':
            QTimer.singleShot(180, self.pronounce)

    # --- Mode logic shared by popover card ---
    def current_example(self):
        if not self.examples:
            return dict(text=self.card.get('example') or '',
                        match=self.card.get('match'), track=self.card.get('track'))
        self.example_index = max(0, min(self.example_index, len(self.examples) - 1))
        return self.examples[self.example_index]

    def cloze_for(self, example):
        temp = dict(self.card)
        temp['example'] = example.get('text') or ''
        temp['match'] = example.get('match')
        return cloze_sentence(temp, temp['example'], example.get('match'))

    def effective_mode(self):
        if self.mode == 'cloze':
            example = self.current_example()
            if not self.cloze_for(example):
                return 'spell'
        return self.mode

    def _sample_html(self, example):
        sample = example.get('text') or ''
        if not sample:
            return ''
        ja = self.card['lang'] == 'ja'
        term = html.escape((self.card.get('word') or '').strip('〜～'))
        text = html.escape(sample)
        match = example.get('match')
        if (isinstance(match, (list, tuple)) and len(match) == 2
                and all(type(v) is int for v in match)
                and 0 <= match[0] < match[1] <= len(sample)):
            first, last = match
            text = (html.escape(sample[:first]) + '<b style="color:#505bde">' +
                    html.escape(sample[first:last]) + '</b>' + html.escape(sample[last:]))
        elif term:
            pattern = re.escape(term) if ja else r'\b' + re.escape(term) + r'\b'
            text = re.sub(pattern, lambda m: '<b style="color:#505bde">' + m[0] + '</b>', text, flags=re.I)
        return text

    def render_sample(self):
        if not hasattr(self, 'card'):
            return
        example = self.current_example()
        eff = self.effective_mode()
        show_sentence = eff in ('normal', 'cloze')
        if show_sentence:
            if eff == 'cloze' and not self.checked:
                masked = self.cloze_for(example) or ''
                text = html.escape(masked).replace('______', '<b style="color:#505bde">______</b>')
            else:
                text = self._sample_html(example)
            self.sample.setToolTip(example.get('track') or self.card.get('track') or '')
            self.sample.setText(text)
            self.sample.setVisible(bool(text))
        else:
            self.sample.setVisible(False)
        show_bar = bool(self.examples) and show_sentence
        self.example_bar.setVisible(show_bar)
        if show_bar:
            multi = len(self.examples) > 1
            self.ex_prev.setVisible(multi)
            self.ex_next.setVisible(multi)
            self.ex_count.setVisible(multi)
            self.ex_count.setText(f'{self.example_index + 1} / {len(self.examples)}')
            sentence = (example.get('text') or '').strip()
            self.ex_read.setVisible(bool(sentence) and (eff != 'cloze' or self.checked))

    def step_example(self, delta):
        if len(self.examples) < 2:
            return
        self.example_index = (self.example_index + delta) % len(self.examples)
        self.ctrl.touch()
        self.render_sample()
        self.adjustSize()
        self.ctrl.position()

    def set_mode(self, mode, persist=False, reset=True):
        if mode not in MODE_LABELS:
            return
        if reset and mode != self.mode:
            self.checked = False
            self.revealed = False
            self.answer.clear()
            self.verdict.clear()
            self.verdict.hide()
            self.restore_noactivate()
        self.mode = mode
        for key, btn in self.mode_buttons.items():
            btn.setChecked(key == mode)
        if hasattr(self, 'card'):
            self.render_mode()
            self.adjustSize()
            try:
                self.ctrl.position()
            except (AttributeError, TypeError):
                pass
        if persist:
            try:
                self.ctrl.app.apply('/settings', {'study_mode': mode})
            except (AttributeError, ValueError, sqlite3.Error):
                pass
            if mode == 'dictation':
                QTimer.singleShot(140, self.pronounce)

    def render_mode(self):
        if not hasattr(self, 'card'):
            return
        eff = self.effective_mode()
        reading = self.card.get('ipa') or ''
        is_ja = self.card.get('lang') == 'ja'
        has_ruby = is_ja and bool(reading) and reading != self.card.get('word')
        normal = eff == 'normal'
        self.term.setVisible(normal or self.checked)
        # Never show Japanese kana by default on the front; display it above the word in the revealed meaning.
        show_reading = (not is_ja) and bool(reading) and (normal or eff == 'spell' or self.checked)
        self.ipa.setVisible(show_reading and not self.stacked)
        self.reading.setVisible(show_reading and self.stacked)
        self.play.setText('重听发音' if eff == 'dictation' and not self.checked else '听发音')
        self.play.show()
        self.render_sample()
        if normal:
            self.practice.hide()
            self.reveal.setText('查看释义')
            self.reveal.setVisible(not self.revealed)
            self.ruby_box.setVisible(self.revealed and has_ruby)
            self.translation.setVisible(self.revealed)
            self.gloss.setVisible(self.revealed and bool(self.card.get('gloss')))
            self.grades.setVisible(self.revealed)
            self.verdict.hide()
        else:
            self.reveal.hide()
            self.practice.show()
            self.answer.setVisible(not self.checked)
            self.check_btn.setVisible(not self.checked)
            self.show_answer.setVisible(not self.checked and eff == 'cloze')
            self.ruby_box.setVisible(self.checked and has_ruby)
            self.translation.setVisible(eff in ('spell', 'cloze') or self.checked)
            self.gloss.setVisible(self.checked and bool(self.card.get('gloss')))
            self.grades.setVisible(self.checked)
            if self.checked:
                self.verdict.show()

    def toggle_star(self):
        if not hasattr(self, 'card'):
            return
        self.ctrl.touch()
        target = not bool(self.card.get('starred'))
        try:
            self.ctrl.app.apply('/star', {'word': self.card['id'], 'starred': target})
        except (ValueError, sqlite3.Error):
            self.byline.setText('收藏失败，请稍后重试')
            return
        self.card['starred'] = target
        self.star.setText('★' if target else '☆')
        self.star.setToolTip('取消收藏' if target else '收藏单词')
        try:
            self.ctrl.app.log(self.ctrl.source, ('已收藏 · ' if target else '已取消收藏 · ') + self.card['word'])
        except (AttributeError, KeyError):
            pass

    def master(self):
        if not self.isVisible() or self.ctrl.owner is None:
            return
        try:
            self.ctrl.app.apply('/master', dict(word=self.card['id'], version=self.card['version']))
        except (ValueError, sqlite3.Error) as exc:
            self.verdict.setText(str(exc) if isinstance(exc, ValueError) else '写入失败，请检查磁盘空间')
            self.verdict.show()
            self.adjustSize()
            return
        self.ctrl.app.log(self.ctrl.source, '已标熟 · ' + self.card['word'])
        self.ctrl.dismiss()

    def check_answer(self):
        if not hasattr(self, 'card') or self.mode == 'normal' or not self.isVisible():
            return
        self.ctrl.touch()
        text = self.answer.text()
        if not text.strip():
            self.verdict.setText('请输入答案')
            self.verdict.setStyleSheet('color:#8c5a18;')
            self.verdict.show()
            self.adjustSize()
            self.ctrl.position()
            return
        ok = answer_correct(self.card, text)
        word = self.card['word']
        self.checked = True
        self.restore_noactivate()
        self.verdict.setText(('✓ 回答正确 · ' if ok else '✗ 正确答案：') + word)
        self.verdict.setStyleSheet('color:#14715c;' if ok else 'color:#a83c54;')
        self.verdict.show()
        self.render_mode()
        self.adjustSize()
        self.ctrl.position()

    def reveal_answer(self):
        if not hasattr(self, 'card') or self.effective_mode() != 'cloze' or self.checked:
            return
        if not self.isVisible():
            return
        self.ctrl.touch()
        self.checked = True
        self.restore_noactivate()
        self.verdict.setText('答案：' + self.card['word'])
        self.verdict.setStyleSheet('color:#434ec4;')
        self.verdict.show()
        self.render_mode()
        self.adjustSize()
        self.ctrl.position()

    def pronounce_example(self):
        if not hasattr(self, 'card'):
            return
        self.ctrl.touch()
        example = self.current_example()
        text = (example.get('text') or '').strip()
        if not text:
            return
        threading.Thread(target=self._speak, args=(text, self.card['lang']), daemon=True).start()

    def _card_hwnd(self):
        try:
            return int(getattr(self.ctrl, 'hwnd', None) or self.winId())
        except (TypeError, ValueError, RuntimeError):
            return 0

    def _apply_noactivate(self, enabled):
        if sys.platform != 'win32':
            return
        try:
            hwnd = self._card_hwnd()
            if not hwnd or not gui.IsWindow(hwnd):
                return
            style = gui.GetWindowLong(hwnd, wc.GWL_EXSTYLE)
            style = (style | wc.WS_EX_NOACTIVATE) if enabled else (style & ~wc.WS_EX_NOACTIVATE)
            gui.SetWindowLong(hwnd, wc.GWL_EXSTYLE, style)
        except (gui.error, OSError, AttributeError):
            pass

    def engage_input(self):
        if (not hasattr(self, 'card') or self.mode == 'normal' or self.checked
                or not self.isVisible()):
            return
        self.input_active = True
        self._apply_noactivate(False)
        self.activateWindow()
        self.raise_()
        self.answer.setFocus(Qt.MouseFocusReason)
        self.ctrl.touch()

    def restore_noactivate(self):
        self.input_active = False
        self._apply_noactivate(True)

    def eventFilter(self, obj, event):
        if obj is getattr(self, 'answer', None) and event.type() in (
                QEvent.MouseButtonPress, QEvent.FocusIn):
            if self.mode != 'normal' and self.isVisible():
                QTimer.singleShot(0, self.engage_input)
        return super().eventFilter(obj, event)

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.ActivationChange and self.input_active and not self.isActiveWindow():
            self.restore_noactivate()

    def hideEvent(self, event):
        self.restore_noactivate()
        super().hideEvent(event)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor('#ffffff'))
        x,y = self.width()//2, self.height()-17
        if self.below:
            painter.drawPolygon(QPolygon([QPoint(x-10,15),QPoint(x+10,15),QPoint(x,5)]))
        else:
            painter.drawPolygon(QPolygon([QPoint(x-10,y-1),QPoint(x+10,y-1),QPoint(x,y+9)]))
        painter.end()

    def pronounce(self):
        self.ctrl.touch()
        lang = self.card['lang']
        text = (self.card['ipa'] or self.card['word']).strip('〜～') if lang == 'ja' else self.card['word']
        threading.Thread(target=self._speak, args=(text, lang), daemon=True).start()

    def _speak(self, word, lang):
        from voice import play_mp3_file
        try:
            voice = self.ctrl.app.voice
            if voice:
                path = voice.mp3_file(word, lang)
                if play_mp3_file(path):
                    return
        except (OSError, RuntimeError, ValueError):
            pass
        say(word, lang, self.voice_error)

    def speech_hint(self, lang, message):
        if self.isVisible() and self.card['lang']==lang:
            self.play.setText(message)
            self.adjustSize()
            self.ctrl.position()

    def flip(self):
        if not hasattr(self, 'card') or self.mode != 'normal':
            return
        self.ctrl.touch()
        self.revealed = True
        self.render_mode()
        self.adjustSize()
        self.ctrl.position()

    def grade(self, grade):
        if not self.isVisible() or self.ctrl.owner is None:
            return
        try:
            self.ctrl.app.apply('/rate',dict(word=self.card['id'], version=self.card['version'],grade=grade))
        except (ValueError,sqlite3.Error) as exc:
            self.translation.setText(str(exc) if isinstance(exc,ValueError) else '写入失败，请检查磁盘空间')
            return
        self.ctrl.app.log(self.ctrl.source,'已评分 · '+self.card['word'])
        self.ctrl.dismiss()


class Desktop:
    def __init__(self, app):
        self.app = app
        self.locator = Locator()
        self.pending = {}
        self.target = self.anchor = None
        self.owner = self.source = None
        self.manual = False
        self.card = Card(self)
        self.hwnd = int(self.card.winId())
        self.geometry = None
        self.progress = 1.
        self.animation = QVariantAnimation()
        self.animation.setStartValue(0.)
        self.animation.setEndValue(1.)
        self.animation.setDuration(220)
        self.animation.setEasingCurve(QEasingCurve.OutCubic)
        self.animation.valueChanged.connect(self.animate)
        self.timer = QTimer()
        self.timer.setInterval(65)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.tray = QSystemTrayIcon(QIcon(ICON))
        self.tray.setToolTip("顺手背词 · 打开学习页")
        self.menu = QMenu()
        self.menu.addAction("打开顺手背词",self.open_page)
        self.toggle = self.menu.addAction("自动弹词")
        self.toggle.setCheckable(True)
        self.toggle.triggered.connect(lambda enabled:app.apply('/settings',{'auto':enabled}))
        self.menu.aboutToShow.connect(lambda:self.toggle.setChecked(app.study.settings['auto']))
        self.menu.addSeparator()
        self.menu.addAction("退出顺手背词",QApplication.quit)
        self.tray.setContextMenu(self.menu)
        self.tray.activated.connect(self.tray_click)
        self.tray.show()

    def tray_click(self, reason):
        if reason == QSystemTrayIcon.Trigger:
            self.open_page()

    def open_page(self):
        webbrowser.open(self.app.url)

    def animate(self, value):
        if not self.owner or not self.card.isVisible():
            return
        try:
            self.progress = value
            if not self.position():
                self.dismiss()
                return
            self.card.setWindowOpacity(value)
        except (gui.error,win32api.error,OSError):
            self.dismiss()

    def touch(self):
        if self.target in self.pending:
            self.pending[self.target].touched = True

    def dismiss(self):
        # Explicitly graded or closed. Never revive this turn.
        self.pending.pop(self.target,None)
        self.suspend()

    def suspend(self):
        entry = self.pending.get(self.target)
        if entry and not entry.keep:
            self.pending.pop(self.target,None)
        self.animation.stop()
        self.progress = 1.
        self.target = self.anchor = None
        self.card.restore_noactivate()
        if not self.pending:
            self.locator.select(None)
        if gui.IsWindow(self.hwnd):
            self.card.hide()
            self.card.setWindowOpacity(1.)
            gui.SetWindowLong(self.hwnd, wc.GWL_HWNDPARENT, 0)
        else:
            # Windows can destroy owned windows when the Agent exits.
            self.card = Card(self)
            self.hwnd = int(self.card.winId())
        self.owner = self.source = self.geometry = None
        with self.app.cond:
            self.app.popup = None
            self.app.notify()

    def position(self):
        if not self.owner or self.anchor is None:
            return False
        left,top = gui.ClientToScreen(self.owner,(0,0))
        _,_,w,h = gui.GetClientRect(self.owner)
        screen = win32api.GetMonitorInfo(win32api.MonitorFromWindow(self.owner,2))['Work']
        l,t,r,b = max(left,screen[0]),max(top,screen[1]),min(left+w,screen[2]),min(top+h,screen[3])
        dpi = self.card.devicePixelRatioF()
        width, height = round(self.card.width()*dpi),round(self.card.height()*dpi)
        if r-l < width or b-t < height:
            return False
        geom = placement((l,t,r,b), self.anchor, width, height, dpi)
        if not geom:
            return False
        x,y,width,height = geom
        below = y >= self.anchor[3]
        if below != self.card.below:
            self.card.below = below
            self.card.update()
        offset = round(10*dpi*(1-self.progress))
        geom = (x, y-offset if below else y+offset, width, height)
        if geom != self.geometry:
            gui.SetWindowPos(self.hwnd,wc.HWND_TOP,*geom,wc.SWP_NOACTIVATE | wc.SWP_NOOWNERZORDER)
            self.geometry = geom
        return True

    def show_card(self, source, owner, card, manual, resumed=False):
        self.owner, self.source, self.manual = owner, source, manual
        self.animation.stop()
        motion = not resumed and self.app.study.settings['motion'] and motion_allowed()
        self.progress = 0. if motion else 1.
        self.card.setWindowOpacity(self.progress)
        self.card.load(card,source,manual)
        self.card.restore_noactivate()
        if not self.position() or gui.GetForegroundWindow() != owner:
            self.suspend()
            return
        style = gui.GetWindowLong(self.hwnd,wc.GWL_EXSTYLE)
        gui.SetWindowLong(self.hwnd,wc.GWL_EXSTYLE,style | wc.WS_EX_NOACTIVATE | wc.WS_EX_TOOLWINDOW)
        gui.SetWindowLong(self.hwnd,wc.GWL_HWNDPARENT,owner)
        self.card.show()
        self.card.adjustSize()
        self.geometry = None
        self.position()
        if gui.GetWindow(self.hwnd,wc.GW_OWNER) != owner:
            gui.SetWindowLong(self.hwnd,wc.GWL_HWNDPARENT,owner)
        if motion:
            self.animation.start()
        with self.app.cond:
            if manual:
                self.app.request = None
            self.app.popup = source
            self.app.log(source,'已恢复当前会话的词卡' if resumed else
                         '新一轮对话 · 已在输入框旁弹词' if not manual else '已在输入框旁打开随手背')

    def tick(self):
        try:
            self.refresh()
        except (gui.error,win32api.error,OSError):
            self.dismiss()

    def refresh(self):
        if not gui.IsWindow(self.hwnd):
            self.dismiss()
            return
        fg = gui.GetForegroundWindow()
        if fg == self.hwnd:
            fg = self.owner
        now = time.monotonic()
        with self.app.cond:
            windows = self.app.windows.copy()
            source = windows.get(fg)
            if source != self.app.foreground:
                self.app.foreground = source
                self.app.notify()
            turns = self.app.turns.copy()
            unavailable = {s for s,info in self.app.sources.items() if info['state']=='unavailable'}
            manual = bool(source and self.app.request == source and now < self.app.request_until)
            offer, self.app.offer = self.app.offer, None
        prefs = self.app.study.settings

        def enabled(key):
            return prefs['auto'] and prefs.get(key,False)

        # Reap completed turns even when their original window is in the background.
        for job,entry in list(self.pending.items()):
            if job.event:
                finished = job.source not in unavailable and job.event.key not in turns.get(job.source,())
                expired = finished or not enabled(job.source) or windows.get(job.window)!=job.source
            else:
                expired = job.window!=fg or source!=job.source or (not entry.card and not manual)
            if entry.card:
                expired |= not self.app.study.still_valid(entry.card)
            elif now-job.created>4:
                expired = True
                self.app.log(job.source,'未确认当前对话的输入框，已跳过')
                if not job.event:
                    self.app.request = None
            if expired:
                del self.pending[job]

        if (offer and enabled(source) and fg == offer[0] and offer[1].source == source
                and offer[1].key in turns.get(source,()) and time.time()-offer[1].at < 10):
            event = offer[1]
            for old in list(self.pending):
                if old.source==source and (not old.event or old.event.session==event.session):
                    del self.pending[old]
            job = Target(fg,source,event,now)
            self.pending[job] = Pending(job)
        elif manual and not any(j.window==fg and not j.event for j in self.pending):
            job = Target(fg,source,None,now)
            self.pending[job] = Pending(job)

        # An unrelated foreground app, such as Edge opened from AGY, does not
        # invalidate the submitted session. Keep its untouched card visible
        # above the original owner while the Agent is still running. A real
        # Agent window in the foreground is different because it may show a
        # different session in the same host window.
        agent_focus = fg in windows
        visible = source and source not in unavailable and not gui.IsIconic(fg)
        if (self.target and (self.target not in self.pending
                or (agent_focus and (self.target.window != fg or source != self.target.source))
                or (self.owner and gui.IsIconic(self.owner)))):
            self.suspend()
        candidates = {j:e for j,e in self.pending.items() if visible and j.window==fg and j.source==source}
        if not candidates:
            self.locator.select(None)
            return

        probe = self.locator.select(Probe(fg,source,tuple(candidates)))
        result = self.locator.result
        if not result or result[0] is not probe:
            if self.target and any(not j.event or not e.last for j,e in candidates.items() if j!=self.target):
                self.suspend()
            return
        _, view, titles, captured = result
        if now-captured>.65:
            view = None
        job = resolve(candidates,view,titles)
        if self.target and self.target!=job:
            self.suspend()
        if not job:
            return
        entry = self.pending[job]
        if self.owner:
            self.anchor = view.box
            entry.last = view
            if not self.position():
                self.suspend()
            return
        # Never let an old observation reactivate the previous chat after switching tabs.
        if self.locator.job is not probe or fg != gui.GetForegroundWindow():
            return
        resumed = entry.card is not None
        if not resumed:
            reserved = {p.card['id'] for p in self.pending.values() if p.card}
            entry.card = self.app.study.snapshot(reserved=reserved)['next']
            if not entry.card:
                self.pending.pop(job,None)
                if not job.event:
                    self.app.request = None
                return
        self.target, self.anchor, entry.last = job, view.box, view
        self.show_card(source,fg,entry.card,job.event is None,resumed)


def run(app, open_page=False):
    qt = QApplication(sys.argv[:1])
    qt.setApplicationName('顺手背词')
    qt.setQuitOnLastWindowClosed(False)
    desktop = Desktop(app)
    if open_page:
        desktop.open_page()
    qt.exec()
    desktop.dismiss()
    desktop.tray.hide()
