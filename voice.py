"""Stable online+cached pronunciation via Edge neural voices (no local LLM required)."""
from __future__ import annotations

import asyncio
import ctypes
import hashlib
import threading
from pathlib import Path

VOICES = {
    'ja': 'ja-JP-NanamiNeural',
    'en': 'en-US-JennyNeural',
}

_play_lock = threading.Lock()
_alias_seq = 0


def play_mp3_file(path: Path) -> bool:
    """Play a local MP3 file on Windows using built-in winmm MCI (no extra deps)."""
    if not path.is_file():
        return False
    try:
        mci = ctypes.windll.winmm.mciSendStringW
    except AttributeError:
        return False
    with _play_lock:
        global _alias_seq
        _alias_seq += 1
        alias = f'wp_tts_{_alias_seq}'
        escaped = str(path.resolve()).replace('"', '')
        buf = ctypes.create_unicode_buffer(128)
        rc = mci(f'open "{escaped}" type mpegvideo alias {alias}', buf, 128, 0)
        if rc != 0:
            return False
        try:
            rc = mci(f'play {alias} wait', buf, 128, 0)
            return rc == 0
        finally:
            mci(f'close {alias}', buf, 128, 0)


class StableVoice:
    """Synthesize and disk-cache crisp Japanese/English MP3 pronunciation."""

    def __init__(self, data):
        self.data = Path(data)
        self.cache = self.data / 'tts-cache'
        self.lock = threading.Lock()
        self.closed = threading.Event()

    def stop(self):
        self.closed.set()

    def cache_path(self, text: str, lang: str = 'ja') -> tuple[Path, str]:
        voice = VOICES.get(lang, VOICES['en'])
        cleaned = (text or '').strip()
        if not cleaned:
            raise ValueError('发音内容为空')
        digest = hashlib.sha256(f'{voice}\0v1\0{cleaned}'.encode('utf-8')).hexdigest()
        return self.cache / f'{digest}.mp3', voice

    def mp3_file(self, text: str, lang: str = 'ja') -> Path:
        if self.closed.is_set():
            raise RuntimeError('发音服务正在关闭')
        target, voice = self.cache_path(text, lang)
        if target.is_file() and target.stat().st_size > 0:
            return target
        with self.lock:
            if target.is_file() and target.stat().st_size > 0:
                return target
            try:
                import edge_tts
            except ImportError as exc:
                raise RuntimeError('缺少发音组件，请使用系统语音') from exc
            self.cache.mkdir(parents=True, exist_ok=True)
            temp = target.with_suffix('.tmp')
            try:
                async def _synthesize():
                    comm = edge_tts.Communicate(text.strip(), voice)
                    await asyncio.wait_for(comm.save(str(temp)), timeout=15)

                asyncio.run(_synthesize())
                if not temp.is_file() or temp.stat().st_size < 128:
                    raise RuntimeError('发音生成失败，请稍后重试')
                temp.replace(target)
                return target
            except (OSError, asyncio.TimeoutError, Exception) as exc:
                temp.unlink(missing_ok=True)
                if isinstance(exc, RuntimeError):
                    raise
                raise RuntimeError('在线发音暂时不可用，请检查网络或稍后重试') from exc

    def mp3(self, text: str, lang: str = 'ja') -> bytes:
        return self.mp3_file(text, lang).read_bytes()
