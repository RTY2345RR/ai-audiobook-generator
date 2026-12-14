import json
import subprocess
import sys
from pathlib import Path

import pytest

from ai_audiobook_generator import ScriptError, chapter_lines, find_characters, load_book, load_cast, render_book
from ai_audiobook_generator.book import Chapter, select_chapters
from ai_audiobook_generator.media import ffmpeg_exe, probe_duration

from .conftest import FEMALE, MALE, REF_TEXT

ROOT = Path(__file__).resolve().parent.parent
EPUB = ROOT / "examples" / "lighthouse-demo" / "the-lighthouse-keeper.epub"
CAST = {
    "Narrator": {"voice": FEMALE, "reference_text": REF_TEXT},
    "Marcus": {"voice": MALE, "reference_text": REF_TEXT, "aliases": ["Mr. Hale"]},
    "Anna": {"voice": FEMALE, "reference_text": REF_TEXT},
}


def test_epub_chapters_and_metadata():
    b = load_book(EPUB)
    assert b.title == "The Lighthouse Keeper" and b.author == "Demo Author"
    assert [c.title for c in b.chapters] == ["Chapter 1: The Last Boat", "Chapter 2: The Lamp"]
    assert "You could have gone" in b.chapters[0].text and "Chapter 1" not in b.chapters[0].text


def test_text_file_chapters(tmp_path):
    p = tmp_path / "story.txt"
    p.write_text("# My Story\n\nChapter 1\nHello there.\n\nChapter 2: Two\nBye now.\n", encoding="utf-8")
    b = load_book(p)
    assert b.title == "My Story" and [c.title for c in b.chapters] == ["Chapter 1", "Chapter 2: Two"]
    with pytest.raises(ScriptError):
        load_book(tmp_path / "x.pdf")


def test_find_characters():
    assert dict(find_characters(load_book(EPUB), 1)) == {"Marcus": 2, "Anna": 2}


def test_dialogue_attribution_and_emotion():
    speakers, aliases = load_cast(CAST)
    ch = load_book(EPUB).chapters[0]
    lines = chapter_lines(ch, speakers, aliases=aliases)
    got = [(ln.speaker, ln.text) for ln in lines]
    assert got[0] == ("Narrator", "Chapter 1: The Last Boat.")
    assert ("Marcus", "You could have gone with them,") in got
    anna = next(ln for ln in lines if ln.speaker == "Anna")
    assert anna.tags == ["whispers"]
    assert not any(ln.speaker == "Narrator" and ln.text.startswith("“") for ln in lines)


def test_unknown_character_stays_with_narrator_and_alternation():
    ch = Chapter(1, "T", '"Hi," said Marcus.\n"Hello," said Anna.\n"How are you?"\n"Fine."\n"Stranger," said Zed.')
    speakers, aliases = load_cast(CAST)
    lines = chapter_lines(ch, speakers, aliases=aliases, announce_title=False)
    spoken = [(ln.speaker, ln.text) for ln in lines if ln.text[0] not in "sS" or ln.speaker != "Narrator"]
    assert ("Marcus", "Hi,") in spoken and ("Anna", "Hello,") in spoken
    assert ("Marcus", "How are you?") in spoken and ("Anna", "Fine.") in spoken
    assert any(s == "Narrator" and t.startswith("“Stranger,”") for s, t in spoken)  # Zed has no voice


def test_alias_and_long_narration_split():
    speakers, aliases = load_cast(CAST)
    ch = Chapter(1, "T", '"Move," said Mr. Hale.\n' + ("A long sentence goes here. " * 80))
    lines = chapter_lines(ch, speakers, aliases=aliases, announce_title=False)
    assert lines[0].speaker == "Narrator" or lines[0].speaker == "Marcus"
    assert all(len(ln.text) <= 720 for ln in lines)


def test_select_chapters():
    b = load_book(EPUB)
    assert [c.index for c in select_chapters(b, "2")] == [2]
    with pytest.raises(ScriptError):
        select_chapters(b, "9")


def test_cast_needs_narrator():
    with pytest.raises(ScriptError):
        load_cast({"Anna": {"voice": FEMALE, "reference_text": REF_TEXT}})


def test_render_book_end_to_end(engine, tmp_path):
    speakers, aliases = load_cast(CAST)
    res = render_book(load_book(EPUB), speakers, tmp_path / "out", aliases=aliases, name="lighthouse", **engine.render_kwargs)
    assert len(res.chapters) == 2 and res.m4b and res.m4b.exists()
    assert res.chapters[1].start == pytest.approx(res.chapters[0].duration, abs=0.01)
    assert (tmp_path / "out" / "chapters" / "01-chapter-1-the-last-boat.srt").read_text().count("Narrator:") >= 1
    data = json.loads(res.chapters_json.read_text())
    assert [c["title"] for c in data["chapters"]][0].startswith("Chapter 1")
    # M4B really has chapter markers and the full duration
    out = subprocess.run([ffmpeg_exe(), "-i", str(res.m4b)], capture_output=True, text=True).stderr
    assert out.count("Chapter #") == 2
    assert probe_duration(res.m4b) == pytest.approx(res.duration, abs=1.0)
    n = len(engine.created)
    render_book(load_book(EPUB), speakers, tmp_path / "out", aliases=aliases, name="lighthouse", **engine.render_kwargs)
    assert len(engine.created) == n  # resumed: nothing re-voiced


def test_cli_plan_and_example(tmp_path, capsys):
    from ai_audiobook_generator.cli import main
    cast = tmp_path / "cast.json"
    cast.write_text(json.dumps(CAST))
    assert main(["plan", str(EPUB), "--cast", str(cast)]) == 0
    out = capsys.readouterr().out
    assert "Marcus 1" in out and "minutes of audio" in out
    assert main(["example"]) == 0 and "Narrator" in capsys.readouterr().out
    assert main(["plan", str(EPUB)]) == 2
    assert main(["characters", str(EPUB), "--min", "1"]) == 0


def test_public_text_has_no_banned_words():
    banned = ["quips.cn", "pricing", "billing"]
    text = (ROOT / "src" / "ai_audiobook_generator" / "cli.py").read_text().lower()
    assert not any(w in text for w in banned)
