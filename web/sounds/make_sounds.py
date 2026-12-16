"""Генератор коротких звуков ходов (только стандартная библиотека).

Запуск: python web/sounds/make_sounds.py
Пересоздаёт move/capture/check/castle/promote/end.wav рядом с этим файлом:
44.1 кГц, 16 бит, моно, пик 0.7, fade in/out по 5 мс на границах файла и
плавные края у отдельных нот/кликов внутри файла, чтобы на стыках не было
щелчков от скачка амплитуды.

Формат WAV — модуль wave: https://docs.python.org/3/library/wave.html
16-битные сэмплы пакуем struct '<h' (знаковый PCM, little-endian).
"""

import math
import random
import struct
import wave
from pathlib import Path

SR = 44100
PEAK = 0.7
FADE_MS = 5
SEED = 20261216

rng = random.Random(SEED)
OUT_DIR = Path(__file__).resolve().parent


def _samples(ms):
    return int(round(ms * SR / 1000))


def _ensure(buf, n):
    if len(buf) < n:
        buf.extend([0.0] * (n - len(buf)))
    return buf


def add_tone(buf, freq, dur_ms, vol, tau_ms, offset_ms=0.0, fade_out_ms=8.0):
    """Синус с экспоненциальным затуханием; атака/хвост смягчены, чтобы
    стык с соседними нотами не давал щелчка."""
    n = _samples(dur_ms)
    start = _samples(offset_ms)
    _ensure(buf, start + n)
    attack = max(1, _samples(2.0))
    fade = max(0, min(n, _samples(fade_out_ms)))
    for i in range(n):
        t_ms = i * 1000.0 / SR
        env = vol * math.exp(-t_ms / tau_ms)
        if i < attack:
            env *= i / attack
        if fade and i >= n - fade:
            env *= (n - i) / fade
        buf[start + i] += env * math.sin(2.0 * math.pi * freq * i / SR)
    return buf


def add_noise(buf, dur_ms, vol, tau_ms, offset_ms=0.0, alpha=0.4):
    """Шум через однополюсный ФНЧ (alpha меньше — глуше). Короткая атака
    2 мс и затухание хвоста убирают щелчок в начале/конце всплеска."""
    n = _samples(dur_ms)
    start = _samples(offset_ms)
    _ensure(buf, start + n)
    attack = max(1, _samples(2.0))
    fade = max(0, min(n, _samples(5.0)))
    y = 0.0
    for i in range(n):
        t_ms = i * 1000.0 / SR
        y += alpha * (rng.uniform(-1.0, 1.0) - y)
        env = vol * math.exp(-t_ms / tau_ms)
        if i < attack:
            env *= i / attack
        if fade and i >= n - fade:
            env *= (n - i) / fade
        buf[start + i] += env * y
    return buf


def _click(buf, offset_ms, freq=1750.0):
    add_tone(buf, freq, 55, 0.85, tau_ms=18, offset_ms=offset_ms, fade_out_ms=6)
    add_noise(buf, 20, 0.5, tau_ms=7, offset_ms=offset_ms, alpha=0.45)
    return buf


def _finalize(buf):
    """Fade 5 мс на входе/выходе файла, затем нормализация пика к 0.7."""
    fade = _samples(FADE_MS)
    n = len(buf)
    for i in range(min(fade, n)):
        buf[i] *= i / fade
        buf[n - 1 - i] *= i / fade
    peak = max((abs(x) for x in buf), default=0.0)
    if peak > 0:
        gain = PEAK / peak
        buf = [x * gain for x in buf]
    return buf


def _write(name, buf):
    buf = _finalize(buf)
    frames = b"".join(
        struct.pack("<h", max(-32768, min(32767, int(round(x * 32767)))))
        for x in buf
    )
    path = OUT_DIR / f"{name}.wav"
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(frames)
    print(f"{path.name}: {len(buf) / SR * 1000:.0f} мс, {path.stat().st_size} байт")


def main():
    # move: мягкий клик — короткий синус ~1750 Гц + шумовой щелчок.
    buf = []
    _click(buf, 0)
    _write("move", buf)

    # capture: глухой удар — низкий синус 300/190 Гц + глухой шум.
    buf = []
    add_tone(buf, 300, 110, 0.9, tau_ms=38, fade_out_ms=10)
    add_tone(buf, 190, 110, 0.5, tau_ms=30, fade_out_ms=10)
    add_noise(buf, 80, 0.75, tau_ms=28, alpha=0.22)
    _write("capture", buf)

    # check: два тона 1200 и 1600 Гц по 60 мс подряд.
    buf = []
    add_tone(buf, 1200, 60, 0.85, tau_ms=120, fade_out_ms=6)
    add_tone(buf, 1600, 60, 0.85, tau_ms=120, offset_ms=60, fade_out_ms=6)
    _write("check", buf)

    # castle: два клика, второй начинается через 70 мс после первого.
    buf = []
    _click(buf, 0)
    _click(buf, 70)
    _write("castle", buf)

    # promote: восходящее арпеджио из трёх нот по 90 мс.
    buf = []
    for i, freq in enumerate((783.99, 1046.5, 1318.51)):
        add_tone(buf, freq, 90, 0.85, tau_ms=55, offset_ms=90 * i, fade_out_ms=10)
    _write("promote", buf)

    # end: низкий аккорд (все ноты в диапазоне 300-500 Гц) на 450 мс.
    buf = []
    for freq in (329.63, 392.0, 493.88):
        add_tone(buf, freq, 450, 0.55, tau_ms=240, fade_out_ms=70)
    _write("end", buf)


if __name__ == "__main__":
    main()
