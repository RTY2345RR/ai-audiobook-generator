"""Read an ebook (EPUB, TXT, Markdown) and split it into chapters, narration and character dialogue."""

from __future__ import annotations

import posixpath
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable, Optional
from xml.etree import ElementTree as ET

from .script import Line, ScriptError

NARRATOR = "Narrator"
MAX_NARRATION_CHARS = 700

# Speech verb -> English emotion tag understood by tags.py
VERB_TAGS = {
    "whispered": "whispers", "whispers": "whispers", "murmured": "quietly", "muttered": "quietly",
    "shouted": "shouting", "yelled": "shouting", "cried": "shouting", "screamed": "screams",
    "laughed": "laughs", "chuckled": "chuckles", "giggled": "giggles", "sighed": "sighs",
    "exclaimed": "excited", "snapped": "angry", "growled": "angry", "sobbed": "sad",
}
SPEECH_VERBS = sorted(
    set(VERB_TAGS) | {"said", "says", "asked", "asks", "replied", "answered", "called", "added", "continued",
                      "told", "declared", "demanded", "suggested", "insisted", "wondered", "remarked", "began",
                      "agreed", "warned", "offered", "stammered", "pleaded", "begged"},
    key=len, reverse=True,
)
_VERBS = "|".join(SPEECH_VERBS)
_NAME = r"([A-Z][a-z]+(?:\s[A-Z][a-z]+)?)"
_AFTER = re.compile(rf"^[\s,.]*(?:{_NAME}\s+(?:{_VERBS})\b|(?:{_VERBS})\s+{_NAME})")
_BEFORE = re.compile(rf"{_NAME}\s+(?:{_VERBS})[\s,:]*$")
_QUOTE = re.compile(r"[“\"]([^”\"]{1,1500})[”\"]")
_CHAPTER_RE = re.compile(r"^\s*(?:#{1,2}\s+(.+?)|((?:chapter|part|book)\s+[0-9ivxlcIVXLC]+\b.*?))\s*$", re.I)
_STOP = {"The", "And", "But", "She", "He", "They", "Then", "Said", "Chapter", "Mr", "Mrs", "Ms", "Dr"}


@dataclass
class Chapter:
    index: int
    title: str
    text: str

    @property
    def words(self) -> int:
        return len(self.text.split())


@dataclass
class Book:
    title: str
    author: Optional[str]
    chapters: list[Chapter] = field(default_factory=list)


# ------------------------------------------------------------------ loading
class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "section", "tr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.heading: Optional[str] = None
        self._in_heading = False
        self._head_buf: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("script", "style", "head"):
            self._skip += 1
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3") and self.heading is None:
            self._in_heading = True
            self._head_buf = []

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style", "head") and self._skip:
            self._skip -= 1
        if tag in self.BLOCK:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3") and self._in_heading:
            self._in_heading = False
            self.heading = " ".join("".join(self._head_buf).split()) or None

    def handle_data(self, data: str) -> None:
        if self._skip:
            return
        self.parts.append(data)
        if self._in_heading:
            self._head_buf.append(data)


def html_to_text(html: str) -> tuple[Optional[str], str]:
    p = _Text()
    p.feed(html)
    lines = [" ".join(ln.split()) for ln in "".join(p.parts).split("\n")]
    text = "\n".join(ln for ln in lines if ln)
    return p.heading, text


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def load_epub(path: Path, min_chars: int = 200) -> Book:
    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise ScriptError(f"{path.name} is not a valid EPUB (not a zip file).") from None
    with z:
        try:
            container = ET.fromstring(z.read("META-INF/container.xml"))
            opf_path = next(e.get("full-path") for e in container.iter() if _local(e.tag) == "rootfile")
            opf = ET.fromstring(z.read(opf_path))
        except (KeyError, StopIteration, ET.ParseError):
            raise ScriptError(f"{path.name}: could not find the EPUB package file (content.opf).") from None
        base = posixpath.dirname(opf_path)
        title, author = path.stem, None
        manifest: dict[str, tuple[str, str]] = {}
        spine: list[str] = []
        for e in opf.iter():
            name = _local(e.tag)
            if name == "title" and e.text and title == path.stem:
                title = e.text.strip()
            elif name == "creator" and e.text and author is None:
                author = e.text.strip()
            elif name == "item":
                manifest[e.get("id", "")] = (e.get("href", ""), e.get("properties", "") or "")
            elif name == "itemref":
                spine.append(e.get("idref", ""))
        chapters: list[Chapter] = []
        for idref in spine:
            href, props = manifest.get(idref, ("", ""))
            if not href or "nav" in props.split():
                continue
            member = posixpath.normpath(posixpath.join(base, href.split("#")[0]))
            try:
                raw = z.read(member).decode("utf-8", "replace")
            except KeyError:
                continue
            heading, text = html_to_text(raw)
            if len(text) < min_chars:
                continue
            body = text
            if heading and body.startswith(heading):
                body = body[len(heading):].lstrip("\n")
            chapters.append(Chapter(len(chapters) + 1, heading or f"Chapter {len(chapters) + 1}", body))
    if not chapters:
        raise ScriptError(f"{path.name}: no readable chapters found in the EPUB spine.")
    return Book(title, author, chapters)


def load_text(path: Path) -> Book:
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    title, author = path.stem.replace("-", " ").replace("_", " ").strip().title(), None
    chapters: list[Chapter] = []
    cur_title: Optional[str] = None
    buf: list[str] = []

    def flush() -> None:
        body = "\n".join(buf).strip()
        if body:
            chapters.append(Chapter(len(chapters) + 1, cur_title or f"Chapter {len(chapters) + 1}", body))

    for line in raw.splitlines():
        m = _CHAPTER_RE.match(line)
        if m and len(line) < 120:
            if line.lstrip().startswith("# ") and not chapters and not buf and cur_title is None:
                title = (m.group(1) or "").strip() or title
                cur_title = None
                continue
            flush()
            buf = []
            cur_title = (m.group(1) or m.group(2)).strip()
        else:
            buf.append(line.strip())
    flush()
    if not chapters:
        raise ScriptError(f"{path.name} is empty.")
    return Book(title, author, chapters)


def load_book(path: str | Path) -> Book:
    p = Path(path).expanduser()
    if not p.exists():
        raise ScriptError(f"Book file {p} not found.")
    ext = p.suffix.lower()
    if ext == ".epub":
        return load_epub(p)
    if ext in (".txt", ".md", ".markdown", ".text"):
        return load_text(p)
    raise ScriptError(f"Unsupported book format {ext!r}. Use .epub, .txt or .md (convert PDF/MOBI with Calibre first).")


def select_chapters(book: Book, spec: Optional[str]) -> list[Chapter]:
    """'1-3,5' -> chapters 1,2,3,5 (1-based). None means all."""
    if not spec:
        return list(book.chapters)
    wanted: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                a, b = part.split("-", 1)
                wanted.update(range(int(a), int(b) + 1))
            else:
                wanted.add(int(part))
        except ValueError:
            raise ScriptError(f"--chapters expects numbers like 1-3,5; got {spec!r}.") from None
    out = [c for c in book.chapters if c.index in wanted]
    if not out:
        raise ScriptError(f"No chapter matches {spec!r}; the book has {len(book.chapters)} chapters.")
    return out


# ------------------------------------------------------------------ characters
def find_characters(book: Book, min_count: int = 2) -> list[tuple[str, int]]:
    """Names that sit next to a speech verb ("said Anna", "Marcus replied"), most frequent first."""
    counts: Counter[str] = Counter()
    for ch in book.chapters:
        for para in ch.text.split("\n"):
            for m in _QUOTE.finditer(para):
                tail = para[m.end(): m.end() + 80]
                head = para[max(0, m.start() - 60): m.start()]
                hit = _AFTER.match(tail) or _BEFORE.search(head)
                if hit:
                    name = next((g for g in hit.groups() if g), None)
                    if name and name.split()[0] not in _STOP:
                        counts[name] += 1
    return [(n, c) for n, c in counts.most_common() if c >= min_count]


def _split_long(text: str, limit: int = MAX_NARRATION_CHARS) -> list[str]:
    text = text.strip()
    if len(text) <= limit:
        return [text] if text else []
    sentences = re.split(r"(?<=[.!?…])\s+", text)
    out, cur = [], ""
    for s in sentences:
        while len(s) > limit:  # a monster sentence: cut at a comma/space
            cut = max(s.rfind(", ", 0, limit), s.rfind(" ", 0, limit))
            cut = cut if cut > 0 else limit
            if cur:
                out.append(cur)
                cur = ""
            out.append(s[:cut + 1].strip())
            s = s[cut + 1:].strip()
        if cur and len(cur) + 1 + len(s) > limit:
            out.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}".strip()
    if cur:
        out.append(cur)
    return [o for o in out if o]


def chapter_lines(
    chapter: Chapter,
    characters: Iterable[str] = (),
    *,
    aliases: Optional[dict[str, str]] = None,
    narrator: str = NARRATOR,
    announce_title: bool = True,
    emotions: bool = True,
) -> list[Line]:
    """Turn chapter text into narrator lines and one line per quoted utterance by a known character."""
    names = {n for n in characters if n != narrator}
    alias_map = {c.lower(): c for c in names}
    for c in names:
        if " " in c:
            alias_map.setdefault(c.split()[0].lower(), c)
    for alias, cast_name in (aliases or {}).items():
        alias_map[alias.lower()] = cast_name

    def resolve(raw: Optional[str]) -> Optional[str]:
        if not raw:
            return None
        if raw.lower() in alias_map:
            return alias_map[raw.lower()]
        first = raw.split()[0].lower()
        return alias_map.get(first)

    lines: list[Line] = []
    if announce_title and chapter.title:
        lines.append(Line(narrator, chapter.title.rstrip(".") + ".", pause_after=1.0))
    recent: list[str] = []  # last speakers of quotes, for unattributed replies
    for para in chapter.text.split("\n"):
        para = para.strip()
        if not para:
            continue
        first_new = len(lines)
        pos = 0
        for m in _QUOTE.finditer(para):
            if m.start() > pos:
                for chunk in _split_long(para[pos:m.start()]):
                    lines.append(Line(narrator, chunk))
            tail = para[m.end(): m.end() + 80]
            head = para[max(0, m.start() - 60): m.start()]
            hit = _AFTER.match(tail) or _BEFORE.search(head)
            raw_name = next((g for g in hit.groups() if g), None) if hit else None
            speaker = resolve(raw_name)
            verb = None
            if hit:
                span = tail[:hit.end()] if _AFTER.match(tail) else head[hit.start():]
                v = re.search(rf"\b({_VERBS})\b", span)
                verb = v.group(1) if v else None
            if speaker is None and raw_name is None and len(set(recent[-2:])) == 2:
                speaker = recent[-2]  # unattributed reply alternates between the last two speakers
            text = m.group(1).strip()
            if speaker and names:
                tags = [VERB_TAGS[verb]] if (emotions and verb in VERB_TAGS) else []
                for chunk in _split_long(text):
                    lines.append(Line(speaker, chunk, tags=list(tags)))
                recent.append(speaker)
            else:
                for chunk in _split_long(f"“{text}”"):
                    lines.append(Line(narrator, chunk))
            pos = m.end()
        if pos < len(para):
            for chunk in _split_long(para[pos:]):
                lines.append(Line(narrator, chunk))
        # merge adjacent narrator lines of one paragraph, then pause at paragraph end
        if len(lines) > first_new:
            merged: list[Line] = []
            for ln in lines[first_new:]:
                if merged and merged[-1].speaker == ln.speaker == narrator and not ln.tags \
                        and len(merged[-1].text) + len(ln.text) < MAX_NARRATION_CHARS:
                    merged[-1].text += " " + ln.text
                else:
                    merged.append(ln)
            lines[first_new:] = merged
            lines[-1].pause_after = 0.6
    return lines


def estimate(lines: list[Line]) -> dict[str, Any]:
    chars = sum(len(ln.text) for ln in lines)
    per: Counter[str] = Counter(ln.speaker for ln in lines)
    return {"lines": len(lines), "characters": chars, "minutes": round(chars / 15 / 60, 1), "per_speaker": dict(per)}
