"""Emotion / delivery tags: plain English words in the script, engine labels on the wire.

The voice engine expects its own tag labels (listed live by `GET /capabilities`).
Scripts use readable English such as `[laughs]` or `(whispering)`; this table maps
them for each voice model. A tag that is already an engine label passes through.
"""

from __future__ import annotations

import re
from typing import Iterable, Optional

# English -> label for the "expressive" model (the default; used with cloned voices).
EXPRESSIVE: dict[str, str] = {
    "emphasis": "强调", "emphasize": "强调", "emphatic": "强调", "stress": "强调",
    "laughs": "大笑", "laugh": "大笑", "laughing": "笑着说", "laughs while talking": "笑着说",
    "smiling": "笑着说", "chuckles": "轻笑", "chuckle": "轻笑", "chuckling": "轻笑",
    "giggles": "咯咯笑", "giggle": "咯咯笑", "giggling": "咯咯笑",
    "inhales": "吸气", "breath": "吸气", "breathes in": "吸气", "exhales": "呼气", "breathes out": "呼气",
    "panting": "喘气", "out of breath": "喘气", "sighs": "叹气", "sigh": "叹气", "sighing": "叹气",
    "lip smack": "咂嘴", "clears throat": "清嗓子", "clears her throat": "清嗓子", "clears his throat": "清嗓子",
    "singing": "唱歌", "sings": "唱歌",
    "excited": "兴奋", "excitedly": "兴奋的语气", "enthusiastic": "兴奋的语气",
    "happy": "欣喜", "joyful": "欣喜", "delighted": "欣喜", "cheerful": "欣喜",
    "surprised": "惊讶", "surprise": "惊讶", "shocked": "震惊", "amazed": "震惊",
    "angry": "生气", "annoyed": "生气", "sad": "悲伤", "sadly": "悲伤", "upset": "悲伤",
    "groans": "呻吟", "moans": "呻吟", "interrupting": "打断", "interrupts": "打断", "cuts in": "打断",
    "whispers": "耳语", "whispering": "耳语", "whisper": "耳语",
    "low voice": "低沉声音", "deep voice": "低沉声音", "quietly": "小音量", "softly": "小音量", "quiet": "小音量",
    "fading": "音量减小", "trailing off": "音量减小", "louder": "音量提高", "loud": "大声", "loudly": "大声",
    "shouting": "高声喊", "shouts": "高声喊", "yelling": "高声喊", "screams": "尖叫", "screaming": "尖叫",
    "echo": "回声", "audience laughter": "观众笑声", "studio laughter": "观众笑声", "strong accent": "带浓重口音",
}

# English -> label for the "standard" model (saved voices / closest likeness).
STANDARD: dict[str, str] = {
    "aggrieved": "委屈", "hurt": "委屈", "happy": "开心", "cheerful": "开心", "joyful": "开心", "excited": "开心",
    "gentle": "温柔", "tender": "温柔", "warm": "温柔", "softly": "温柔",
    "sad": "悲伤", "sadly": "悲伤", "angry": "愤怒", "furious": "愤怒", "annoyed": "愤怒",
    "scared": "害怕", "afraid": "害怕", "fearful": "害怕", "nervous": "害怕",
    "surprised": "惊讶", "shocked": "惊讶", "disgusted": "厌恶", "down": "低落", "depressed": "低落", "tired": "低落",
    "calm": "平静", "neutral": "平静", "nostalgic": "怀念", "wistful": "怀念",
}

MODEL_TABLES = {"expressive": EXPRESSIVE, "standard": STANDARD}
PAUSE_WORDS = ("pause", "beat", "silence", "long pause", "short pause")
_NON_ASCII = re.compile(r"[^\x00-\x7f]")


def normalize(tag: str) -> str:
    return re.sub(r"\s+", " ", tag.strip().strip("[]()").strip().lower())


def to_engine(tags: Iterable[str], model: Optional[str] = None) -> tuple[list[str], list[str]]:
    """Map script tags to engine labels for `model`. Returns (labels, unknown_tags)."""
    table = MODEL_TABLES.get(model or "expressive", EXPRESSIVE)
    native = set(table.values())
    labels: list[str] = []
    unknown: list[str] = []
    for raw in tags:
        tag = normalize(raw)
        if not tag:
            continue
        label = table.get(tag)
        if label is None and raw.strip() in native:
            label = raw.strip()
        if label is None and _NON_ASCII.search(raw):
            label = raw.strip()  # assume a native label from capabilities; the engine validates it
        if label is None:
            unknown.append(raw.strip())
        elif label not in labels:
            labels.append(label)
    return labels[:5], unknown


def known_tags(model: str = "expressive") -> list[str]:
    return sorted(MODEL_TABLES.get(model, EXPRESSIVE))
