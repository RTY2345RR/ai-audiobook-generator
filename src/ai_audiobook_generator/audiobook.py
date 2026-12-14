"""Render a whole book: one cloned voice per character, chapter MP3s + SRT, and a chaptered M4B."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional, Union

from . import exports
from .book import NARRATOR, Book, Chapter, chapter_lines, estimate, select_chapters
from .dialogue import Dialogue, RenderResult
from .media import MediaError, ffmpeg_exe, probe_duration, run_ffmpeg, ffmetadata
from .script import ScriptError, Speaker, parse_speakers


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (s or "chapter")[:40]


def load_cast(source: Union[str, Path, dict]) -> tuple[dict[str, Speaker], dict[str, str]]:
    """Cast file: {"Narrator": {...voice...}, "Anna": {..., "aliases": ["Ms. Reed"]}} -> (speakers, alias->name)."""
    data: Any = source
    if isinstance(source, (str, Path)):
        path = Path(source)
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            raise ScriptError(f"Cast file {path} not found. Run `ai-audiobook-generator example > cast.json`.") from None
        except json.JSONDecodeError as exc:
            raise ScriptError(f"Cast file {path} is not valid JSON: {exc}") from None
    if isinstance(data, dict) and "cast" in data:
        data = data["cast"]
    if not isinstance(data, dict):
        raise ScriptError("The cast must be a JSON object mapping character names to voices.")
    aliases: dict[str, str] = {}
    clean: dict[str, Any] = {}
    for name, spec in data.items():
        if isinstance(spec, dict):
            spec = dict(spec)
            for a in spec.pop("aliases", []) or []:
                aliases[str(a)] = name
        clean[name] = spec
    speakers = parse_speakers(clean)
    if NARRATOR not in speakers:
        raise ScriptError(f"The cast needs a {NARRATOR!r} voice for the narration.")
    return speakers, aliases


@dataclass
class ChapterOutput:
    index: int
    title: str
    audio: Path
    srt: Path
    duration: float
    start: float = 0.0


@dataclass
class BookResult:
    out_dir: Path
    chapters: list[ChapterOutput]
    m4b: Optional[Path]
    chapters_json: Path
    duration: float
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "m4b": str(self.m4b) if self.m4b else None, "chapters_json": str(self.chapters_json),
            "duration_seconds": round(self.duration, 3), "duration": exports.clock(self.duration),
            "chapters": [{"index": c.index, "title": c.title, "audio": str(c.audio), "srt": str(c.srt),
                          "start": round(c.start, 3), "duration": round(c.duration, 3)} for c in self.chapters],
            "warnings": self.warnings,
        }


def plan_book(book: Book, speakers: dict[str, Speaker], aliases: dict[str, str], chapters: str | None = None,
              announce_titles: bool = True) -> list[dict[str, Any]]:
    out = []
    for ch in select_chapters(book, chapters):
        lines = chapter_lines(ch, speakers, aliases=aliases, announce_title=announce_titles)
        out.append({"index": ch.index, "title": ch.title, "words": ch.words, **estimate(lines)})
    return out


def build_m4b(chapters: list[ChapterOutput], dest: Path, *, title: str, author: Optional[str]) -> Path:
    """Concatenate chapter MP3s into one AAC M4B with chapter markers."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    listing = dest.with_suffix(".concat.txt")
    meta = dest.with_suffix(".ffmeta")
    listing.write_text("".join(f"file '{c.audio.resolve().as_posix()}'\n" for c in chapters), encoding="utf-8")
    lines = [";FFMETADATA1", f"title={title}", "genre=Audiobook"]
    if author:
        lines += [f"artist={author}", f"album_artist={author}"]
    for c in chapters:
        t = c.title.replace("=", "\\=").replace(";", "\\;").replace("#", "\\#").replace("\\", "\\\\")
        lines += ["[CHAPTER]", "TIMEBASE=1/1000", f"START={int(c.start * 1000)}",
                  f"END={int((c.start + c.duration) * 1000)}", f"title={c.title}"]
    meta.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(listing), "-i", str(meta), "-map_metadata", "1",
                    "-map_chapters", "1", "-map", "0:a", "-c:a", "aac", "-b:a", "96k", "-ac", "1",
                    "-movflags", "+faststart", "-f", "mp4", str(dest)])
    finally:
        listing.unlink(missing_ok=True)
        meta.unlink(missing_ok=True)
    return dest


def render_book(
    book: Book,
    speakers: dict[str, Speaker],
    out_dir: Union[str, Path] = "audiobook-out",
    *,
    aliases: Optional[dict[str, str]] = None,
    chapters: Optional[str] = None,
    announce_titles: bool = True,
    emotions: bool = True,
    m4b: bool = True,
    name: Optional[str] = None,
    progress: Optional[Callable[[str], None]] = None,
    **render_kwargs: Any,
) -> BookResult:
    """Voice the selected chapters. Re-running resumes: finished lines are reused per chapter."""
    out = Path(out_dir).expanduser()
    base = name or _slug(book.title)
    outputs: list[ChapterOutput] = []
    warnings: list[str] = []
    selected = select_chapters(book, chapters)
    for ch in selected:
        lines = chapter_lines(ch, speakers, aliases=aliases, announce_title=announce_titles, emotions=emotions)
        if not lines:
            continue
        if progress:
            progress(f"chapter {ch.index}/{book.chapters[-1].index}: {ch.title} ({len(lines)} lines)")
        d = Dialogue(speakers=dict(speakers), lines=lines, title=f"{book.title}: {ch.title}", gap=0.25)
        sub = out / "chapters"
        fname = f"{ch.index:02d}-{_slug(ch.title)}"
        res: RenderResult = d.render(sub, name=fname, progress=progress, **render_kwargs)
        warnings += [f"chapter {ch.index}: {w}" for w in res.warnings]
        outputs.append(ChapterOutput(ch.index, ch.title, res.audio, res.srt, res.duration))
    if not outputs:
        raise ScriptError("Nothing to voice: the selected chapters have no text.")
    t = 0.0
    for c in outputs:
        c.start = t
        t += c.duration
    result_m4b = None
    if m4b:
        try:
            result_m4b = build_m4b(outputs, out / f"{base}.m4b", title=book.title, author=book.author)
        except MediaError as exc:
            warnings.append(f"m4b not built: {exc}")
    cj = out / f"{base}.chapters.json"
    cj.write_text(json.dumps({
        "title": book.title, "author": book.author, "duration_seconds": round(t, 3),
        "chapters": [{"index": c.index, "title": c.title, "start": round(c.start, 3),
                      "duration": round(c.duration, 3), "audio": c.audio.name, "srt": c.srt.name} for c in outputs],
    }, indent=2, ensure_ascii=False), encoding="utf-8")
    return BookResult(out, outputs, result_m4b, cj, t, warnings)
