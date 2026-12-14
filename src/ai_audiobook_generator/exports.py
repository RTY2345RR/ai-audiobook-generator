"""Subtitles and timeline: speaker-labelled SRT, WebVTT with <v Speaker> voice spans, JSON timeline, transcript."""

from __future__ import annotations

import re
from typing import Any

MAX_CUE_CHARS = 84


def ts(seconds: float, sep: str = ",") -> str:
    ms = int(round(max(0.0, seconds) * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}{sep}{ms:03d}"


def clock(seconds: float) -> str:
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _balanced_cut(part: str, target: int, max_chars: int, n: int) -> int:
    """Best cut index near `target`: a clause boundary close by, else the nearest space."""
    best = -1
    tolerance = max(20, target // 2)
    for m in re.finditer(r"[,;:]\s", part):
        fits = m.start() + 1 <= max_chars and len(part) - m.start() - 2 <= (n - 1) * max_chars
        if fits and abs(m.start() - target) <= tolerance and (best < 0 or abs(m.start() - target) < abs(best - target)):
            best = m.start() + 1
    if best > 0:
        return best
    left, right = part.rfind(" ", 0, target), part.find(" ", target)
    options = [i for i in (left, right) if i > 0]
    return min(options, key=lambda i: abs(i - target)) if options else target


def split_cues(text: str, max_chars: int = MAX_CUE_CHARS) -> list[str]:
    """Split a turn into subtitle-sized pieces of balanced length at sentence, clause or word boundaries."""
    pieces: list[str] = []
    for part in re.split(r"(?<=[.!?…])\s+", text.strip()):
        part = part.strip()
        while len(part) > max_chars:
            n = -(-len(part) // max_chars)  # pieces still needed
            cut = _balanced_cut(part, len(part) // n, max_chars, n)
            pieces.append(part[:cut].strip())
            part = part[cut:].strip()
        if part:
            pieces.append(part)
    merged: list[str] = []
    for p in pieces:  # glue very short sentences together
        if merged and len(merged[-1]) + 1 + len(p) <= max_chars and len(p) < 25:
            merged[-1] += " " + p
        else:
            merged.append(p)
    return merged


def _cues(timeline: list[dict[str, Any]]):
    """Yield (start, end, speaker, text, first_piece) for every subtitle cue. Turn time is shared by characters."""
    for item in timeline:
        pieces = split_cues(item["text"])
        total = sum(len(c) for c in pieces) or 1
        start, span = item["start"], max(0.01, item["end"] - item["start"])
        for i, cue in enumerate(pieces):
            end = start + span * len(cue) / total
            yield start, end, item["speaker"], cue, i == 0
            start = end


def build_srt(timeline: list[dict[str, Any]], *, speaker_labels: bool = True) -> str:
    """SRT with `Speaker: ` on the first cue of each line (set speaker_labels=False to omit)."""
    out: list[str] = []
    for n, (start, end, speaker, cue, first) in enumerate(_cues(timeline), 1):
        label = f"{speaker}: " if speaker_labels and first else ""
        out.append(f"{n}\n{ts(start)} --> {ts(end)}\n{label}{cue}\n")
    return "\n".join(out)


def _vtt_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def build_vtt(timeline: list[dict[str, Any]], *, speaker_labels: bool = True) -> str:
    """WebVTT using voice spans (`<v Maya>text`), which players and YouTube read as the speaker."""
    out = ["WEBVTT", ""]
    for n, (start, end, speaker, cue, _first) in enumerate(_cues(timeline), 1):
        body = f"<v {_vtt_escape(speaker)}>{_vtt_escape(cue)}" if speaker_labels else _vtt_escape(cue)
        out += [str(n), f"{ts(start, '.')} --> {ts(end, '.')}", body, ""]
    return "\n".join(out)


def build_transcript(timeline: list[dict[str, Any]]) -> str:
    return "\n".join(f"{t['speaker']}: {t['text']}" for t in timeline) + "\n"
