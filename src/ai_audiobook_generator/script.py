"""Dialogue scripts: `Name: line` text (with [emotion] and [pause] tags) or JSON, plus speaker voices.

Text script
-----------
    ---                                             (optional voices block)
    Maya: https://example.com/maya.wav | Exact words spoken in the clip.
    Leo: actor=12345
    ---
    # comments start with '#'
    Maya: Did you hear that? [laughs]
    Leo [whispering]: Keep your voice down.
    [pause 1.5s]
    Maya: (excited) It worked! [pause] Every single line.

* `Name: text`, `[Name]: text`, `**Name:** text` and `- Name: text` all work.
* `Name [emotion]: text`, a leading `(emotion)` and any `[emotion]` inside the line
  become delivery tags for that line (`tags.py` maps English words to engine labels).
* `[pause]`, `[pause 2s]`, `[beat]` on its own line adds silence after the previous line;
  inside a line it splits the line in two with that silence between.
* A line without a `Name:` prefix continues the previous speaker's line.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional, Union
from urllib.parse import urlsplit

from .tags import EXPRESSIVE, PAUSE_WORDS, STANDARD

MAX_LINE_CHARS = 4000
MAX_LINES = 3000
MAX_PAUSE = 10.0
DEFAULT_PAUSE = 0.8
BLOCKED_REF_HOSTS = ("huggingface.co", "hf.co")

SPEAKER_RE = re.compile(
    r"^\s*(?:[-*]\s+)?(?:\*\*|__)?\[?(?P<name>[^\[\]():*_\n#|]{1,40}?)\]?(?:\*\*|__)?"
    r"\s*(?:[\[(](?P<mood>[^\])\n]{1,40})[\])])?\s*(?:\*\*|__)?\s*:\s*(?:\*\*|__)?\s*(?P<text>.*)$"
)
PAUSE_RE = re.compile(
    r"\[\s*(?P<word>pause|beat|silence|long pause|short pause)\s*[:=]?\s*(?P<num>\d+(?:\.\d+)?)?\s*(?P<unit>ms|s|sec|seconds?)?\s*\]",
    re.I,
)
BRACKET_RE = re.compile(r"\[(?P<tag>[^\[\]\n]{1,40})\]")
PAREN_RE = re.compile(r"\((?P<tag>[^()\n]{1,40})\)")
LEADING_PAREN_RE = re.compile(r"^\s*\((?P<tag>[^()\n]{1,40})\)\s*")
_KNOWN = set(EXPRESSIVE) | set(STANDARD)


class ScriptError(ValueError):
    """The script or the speaker voices are invalid. The message says how to fix it."""


@dataclass
class Speaker:
    """One voice: a clip to clone (reference_audio_url + reference_text) or a saved voice (actor_id)."""

    name: str
    reference_audio_url: Optional[str] = None
    reference_text: Optional[str] = None
    actor_id: Optional[str] = None
    model: Optional[str] = None
    speed: Optional[float] = None
    language: Optional[str] = None
    tags: list[str] = field(default_factory=list)

    def validate(self) -> "Speaker":
        name = (self.name or "").strip()
        if not name or len(name) > 40 or any(c in name for c in ":[]()|#"):
            raise ScriptError(f"Speaker name {name!r} must be 1-40 characters without : [ ] ( ) | #.")
        self.name = name
        url = (self.reference_audio_url or "").strip() or None
        actor = str(self.actor_id).strip() if self.actor_id not in (None, "") else None
        if bool(url) == bool(actor):
            raise ScriptError(
                f"Speaker {name}: give exactly one voice, reference_audio_url (a clip to clone, plus "
                "reference_text) or actor_id (a saved voice; list them with `ai-audiobook-generator voices`)."
            )
        if url:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                raise ScriptError(f"Speaker {name}: reference_audio_url must be a public http(s) URL of a WAV/MP3 clip.")
            host = parts.netloc.lower().split(":")[0]
            if any(host == h or host.endswith("." + h) for h in BLOCKED_REF_HOSTS):
                raise ScriptError(
                    f"Speaker {name}: the voice engine cannot download Hugging Face URLs. Host the clip elsewhere "
                    "(your site, S3, GitHub raw, any public file host)."
                )
        self.reference_audio_url, self.actor_id = url, actor
        self.reference_text = (self.reference_text or "").strip() or None
        if self.model is not None and self.model not in ("expressive", "standard"):
            raise ScriptError(f"Speaker {name}: model must be 'expressive' or 'standard'.")
        if self.speed is not None:
            try:
                self.speed = float(self.speed)
            except (TypeError, ValueError):
                raise ScriptError(f"Speaker {name}: speed must be a number between 0.25 and 4.") from None
            if not 0.25 <= self.speed <= 4.0:
                raise ScriptError(f"Speaker {name}: speed must be between 0.25 and 4.")
        self.tags = [str(t) for t in (self.tags or [])][:5]
        return self

    @classmethod
    def from_dict(cls, name: str, raw: Any) -> "Speaker":
        if isinstance(raw, Speaker):
            raw.name = name
            return raw.validate()
        if isinstance(raw, str):
            raw = {"voice": raw}
        if not isinstance(raw, dict):
            raise ScriptError(f"Speaker {name}: voice must be a URL, an actor id or an object.")
        data = dict(raw)
        voice = data.pop("voice", None)
        if voice:
            voice = str(voice).strip()
            if voice.startswith(("http://", "https://")):
                data.setdefault("reference_audio_url", voice)
            else:
                data.setdefault("actor_id", voice.removeprefix("actor=").removeprefix("actor:"))
        data.setdefault("reference_audio_url", data.pop("url", None) or data.pop("reference_audio", None))
        data.setdefault("reference_text", data.pop("text", None) or data.pop("transcript", None))
        emo = data.pop("emotion", None)
        if emo and not data.get("tags"):
            data["tags"] = [emo] if isinstance(emo, str) else list(emo)
        allowed = {"reference_audio_url", "reference_text", "actor_id", "model", "speed", "language", "tags"}
        extra = sorted(set(data) - allowed - {"name"})
        if extra:
            raise ScriptError(f"Speaker {name}: unknown field(s) {', '.join(extra)}. Allowed: {', '.join(sorted(allowed))}.")
        data.pop("name", None)
        return cls(name=name, **{k: v for k, v in data.items() if v is not None}).validate()

    def to_dict(self) -> dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v not in (None, [], "")}


@dataclass
class Line:
    speaker: str
    text: str
    tags: list[str] = field(default_factory=list)
    pause_after: Optional[float] = None  # explicit silence after this line, seconds
    source_line: Optional[int] = None
    pause_before: Optional[float] = None  # only used on the first line (a leading [pause])

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"speaker": self.speaker, "text": self.text}
        if self.tags:
            d["tags"] = list(self.tags)
        if self.pause_after is not None:
            d["pause_after"] = self.pause_after
        if self.pause_before:
            d["pause_before"] = self.pause_before
        return d


# ------------------------------------------------------------------ helpers
def _pause_seconds(m: re.Match) -> float:
    num, unit, word = m.group("num"), (m.group("unit") or "s").lower(), m.group("word").lower()
    if num is None:
        return {"long pause": 2.0, "short pause": 0.4, "beat": 0.6}.get(word, DEFAULT_PAUSE)
    value = float(num) / (1000.0 if unit == "ms" else 1.0)
    return max(0.0, min(MAX_PAUSE, value))


def _pull_tags(text: str) -> tuple[str, list[str]]:
    """Remove [tags] anywhere and known (tags) anywhere / any leading (tag); return clean text and tags."""
    tags: list[str] = []
    m = LEADING_PAREN_RE.match(text)
    if m:
        tags.append(m.group("tag").strip())
        text = text[m.end():]

    def bracket(mm: re.Match) -> str:
        tags.append(mm.group("tag").strip())
        return " "

    def paren(mm: re.Match) -> str:
        tag = mm.group("tag").strip()
        if tag.lower() in _KNOWN:
            tags.append(tag)
            return " "
        return mm.group(0)

    text = BRACKET_RE.sub(bracket, text)
    text = PAREN_RE.sub(paren, text)
    text = re.sub(r"\s+([,.!?;:…])", r"\1", re.sub(r"\s{2,}", " ", text)).strip()
    return text, tags


def _split_pauses(speaker: str, text: str, base_tags: list[str], n: int) -> list[Line]:
    """Split a line at inline [pause] markers. Trailing pause becomes pause_after."""
    parts: list[Line] = []
    pos = 0
    for m in PAUSE_RE.finditer(text):
        chunk = text[pos:m.start()]
        seconds = _pause_seconds(m)
        clean, tags = _pull_tags(chunk)
        if clean:
            parts.append(Line(speaker, clean, _merge(base_tags, tags), seconds, n))
        elif parts:
            parts[-1].pause_after = (parts[-1].pause_after or 0.0) + seconds
        else:
            parts.append(Line(speaker, "", [], seconds, n))  # leading pause marker, resolved by caller
        pos = m.end()
    clean, tags = _pull_tags(text[pos:])
    if clean:
        parts.append(Line(speaker, clean, _merge(base_tags, tags), None, n))
    return parts


def _merge(a: Iterable[str], b: Iterable[str]) -> list[str]:
    out: list[str] = []
    for t in list(a) + list(b):
        if t and t not in out:
            out.append(t)
    return out[:5]


def _match_name(name: str, speakers: Optional[dict[str, Speaker]]) -> Optional[str]:
    if speakers is None:
        return name.strip()
    key = name.strip().lower()
    for s in speakers:
        if s.lower() == key:
            return s
    return None


def parse_voice_spec(name: str, spec: str) -> Speaker:
    """`URL | reference text | speed=1.1 | model=standard` or `actor=ID`."""
    fields = [f.strip() for f in spec.split("|")]
    data: dict[str, Any] = {}
    positional: list[str] = []
    for f in fields:
        if not f:
            continue
        kv = re.match(r"^(actor|actor_id|model|speed|language|emotion|tags|text|reference_text|url)\s*[=:]\s*(.+)$", f, re.I)
        if kv and not f.lower().startswith(("http://", "https://")):
            key, val = kv.group(1).lower(), kv.group(2).strip()
            key = {"actor": "actor_id", "text": "reference_text", "url": "reference_audio_url"}.get(key, key)
            if key in ("emotion", "tags"):
                data["tags"] = [t.strip() for t in val.split(",") if t.strip()]
            else:
                data[key] = val
        else:
            positional.append(f)
    if positional:
        first = positional[0]
        if first.startswith(("http://", "https://")):
            data.setdefault("reference_audio_url", first)
        else:
            data.setdefault("actor_id", first)
    if len(positional) > 1:
        data.setdefault("reference_text", " | ".join(positional[1:]))
    return Speaker.from_dict(name, data)


def split_front_matter(text: str) -> tuple[dict[str, Speaker], str]:
    lines = text.splitlines()
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    if i >= len(lines) or lines[i].strip() != "---":
        return {}, text
    speakers: dict[str, Speaker] = {}
    for j in range(i + 1, len(lines)):
        raw = lines[j].strip()
        if raw == "---":
            return speakers, "\n" * (j + 1) + "\n".join(lines[j + 1:])
        if not raw or raw.startswith("#"):
            continue
        name, sep, spec = raw.partition(":")
        if not sep:
            raise ScriptError(f"Voices block line {j + 1}: write `Name: https://clip.wav | reference text` or `Name: actor=ID`.")
        sp = parse_voice_spec(name.strip(), spec.strip())
        speakers[sp.name] = sp
    raise ScriptError("The voices block that starts with `---` has no closing `---` line.")


# ------------------------------------------------------------------ parsers
def parse_text(text: str, speakers: Optional[dict[str, Speaker]] = None) -> list[Line]:
    """Parse a `Name: line` script. With `speakers`, names must match them (case-insensitive)."""
    lines: list[Line] = []
    lead_pause = 0.0
    known = ", ".join(speakers) if speakers else ""
    for n, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("//"):
            continue
        pm = PAUSE_RE.fullmatch(stripped)
        if pm:
            if lines:
                lines[-1].pause_after = (lines[-1].pause_after or 0.0) + _pause_seconds(pm)
            else:
                lead_pause += _pause_seconds(pm)
            continue
        m = SPEAKER_RE.match(raw)
        name = _match_name(m.group("name"), speakers) if m else None
        if m and name is None:
            cand = m.group("name").strip()
            if not lines or (cand[:1].isupper() and len(cand.split()) <= 3):
                raise ScriptError(f"Script line {n}: unknown speaker {cand!r}. Speakers: {known or 'none defined'}.")
        if m is None or name is None:
            if not lines:
                raise ScriptError(f"Script line {n} has no speaker. Write it as `Name: text`.")
            # continuation of the previous line
            extra = _split_pauses(lines[-1].speaker, stripped, [], n)
            if extra and extra[0].text and lines[-1].pause_after is None:
                lines[-1].text = (lines[-1].text + " " + extra[0].text).strip()
                lines[-1].tags = _merge(lines[-1].tags, extra[0].tags)
                lines[-1].pause_after = extra[0].pause_after
                extra = extra[1:]
            lines.extend(e for e in extra if e.text)
            continue
        mood = [t.strip() for t in (m.group("mood") or "").split(",") if t.strip()]
        parts = _split_pauses(name, m.group("text"), mood, n)
        if parts and not parts[0].text:  # `Name: [pause 1s] text`
            if lines:
                lines[-1].pause_after = (lines[-1].pause_after or 0.0) + (parts[0].pause_after or 0.0)
            else:
                lead_pause += parts[0].pause_after or 0.0
            parts = parts[1:]
        if not parts:
            raise ScriptError(f"Script line {n} ({name}) has no text to speak.")
        lines.extend(parts)
    _check(lines)
    if lead_pause and lines:
        lines[0].pause_before = min(MAX_PAUSE, lead_pause)
    return lines


def parse_items(items: list[Any], speakers: Optional[dict[str, Speaker]] = None) -> list[Line]:
    """JSON lines: [{"speaker": "Maya", "text": "...", "emotion": "excited", "pause_after": 0.5}, {"pause": 1}]."""
    lines: list[Line] = []
    lead = 0.0
    known = ", ".join(speakers) if speakers else ""
    for n, item in enumerate(items, 1):
        if isinstance(item, str):
            lines.extend(parse_text(item, speakers))
            continue
        if not isinstance(item, dict):
            raise ScriptError(f"Line {n} must be an object like {{\"speaker\": \"Maya\", \"text\": \"Hi\"}}.")
        if "pause" in item and not item.get("text"):
            try:
                seconds = max(0.0, min(MAX_PAUSE, float(item["pause"])))
            except (TypeError, ValueError):
                raise ScriptError(f"Line {n}: pause must be seconds.") from None
            if lines:
                lines[-1].pause_after = (lines[-1].pause_after or 0.0) + seconds
            else:
                lead += seconds
            continue
        raw_name = str(item.get("speaker") or item.get("name") or item.get("voice") or "")
        name = _match_name(raw_name, speakers)
        if not name:
            raise ScriptError(f"Line {n}: unknown speaker {raw_name!r}. Speakers: {known or 'none defined'}.")
        emo = item.get("emotion") or item.get("tags") or []
        emo = [emo] if isinstance(emo, str) else [str(t) for t in emo]
        parts = _split_pauses(name, str(item.get("text") or ""), emo, n)
        parts = [p for p in parts if p.text]
        if not parts:
            raise ScriptError(f"Line {n} ({name}) has no text to speak.")
        if item.get("pause_after") is not None:
            try:
                parts[-1].pause_after = max(0.0, min(MAX_PAUSE, float(item["pause_after"])))
            except (TypeError, ValueError):
                raise ScriptError(f"Line {n}: pause_after must be seconds.") from None
        lines.extend(parts)
    _check(lines)
    if lead:
        lines[0].pause_before = min(MAX_PAUSE, lead)
    return lines


def _check(lines: list[Line]) -> None:
    if not lines:
        raise ScriptError("The script has no lines. Write one line per turn as `Name: text`.")
    if len(lines) > MAX_LINES:
        raise ScriptError(f"The script has {len(lines)} lines; the limit is {MAX_LINES}. Split it into parts.")
    for i, ln in enumerate(lines, 1):
        if len(ln.text) > MAX_LINE_CHARS:
            raise ScriptError(f"Line {i} ({ln.speaker}) is {len(ln.text)} characters; split it under {MAX_LINE_CHARS}.")


def load_document(source: Union[str, Path, dict, list]) -> tuple[dict[str, Speaker], list[Line], dict[str, Any]]:
    """Load a text/Markdown script, a JSON document, or already-parsed data.

    Returns (speakers from the document, lines, options such as gap/model/title).
    """
    if isinstance(source, Path) or (isinstance(source, str) and "\n" not in source and len(source) < 1024
                                    and Path(source).suffix.lower() in (".txt", ".md", ".json", ".script", ".fountain")
                                    and Path(source).exists()):
        path = Path(source)
        text = path.read_text(encoding="utf-8-sig")
        if path.suffix.lower() == ".json":
            try:
                source = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ScriptError(f"{path.name} is not valid JSON: {exc}") from None
        else:
            source = text
    if isinstance(source, str):
        stripped = source.lstrip()
        if stripped.startswith(("{", "[")):
            try:
                source = json.loads(stripped)
            except json.JSONDecodeError:
                pass
    if isinstance(source, str):
        speakers, body = split_front_matter(source)
        return speakers, parse_text(body, speakers or None), {}
    if isinstance(source, list):
        return {}, parse_items(source), {}
    if isinstance(source, dict):
        speakers = parse_speakers(source.get("speakers") or source.get("voices") or {})
        lines_src = source.get("lines") or source.get("dialogue") or source.get("script")
        if lines_src is None:
            raise ScriptError('The JSON document needs a "lines" list (or a "script" string).')
        if isinstance(lines_src, str):
            front, body = split_front_matter(lines_src)
            speakers = {**front, **speakers}
            lines = parse_text(body, speakers or None)
        else:
            lines = parse_items(lines_src, speakers or None)
        opts = {k: source[k] for k in ("gap", "model", "title", "format", "language") if k in source}
        return speakers, lines, opts
    raise ScriptError("The script must be text, a JSON object/list, or a path to a .txt/.md/.json file.")


def parse_speakers(raw: Any) -> dict[str, Speaker]:
    """{"Maya": {...}} or [{"name": "Maya", ...}] or {"Maya": "https://clip.wav"}."""
    out: dict[str, Speaker] = {}
    if isinstance(raw, dict):
        for name, spec in raw.items():
            sp = parse_voice_spec(name, spec) if isinstance(spec, str) and "|" in spec else Speaker.from_dict(name, spec)
            out[sp.name] = sp
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, Speaker):
                out[item.name] = item.validate()
                continue
            if not isinstance(item, dict) or not item.get("name"):
                raise ScriptError('Each speaker in a list needs a "name".')
            sp = Speaker.from_dict(str(item["name"]), item)
            out[sp.name] = sp
    else:
        raise ScriptError("speakers must be an object keyed by name or a list of objects with a name.")
    return out


def pause_words() -> tuple[str, ...]:
    return PAUSE_WORDS
