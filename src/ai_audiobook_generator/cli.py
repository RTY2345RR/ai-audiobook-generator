"""Command line: `ai-audiobook-generator render book.epub --cast cast.json -o out/`."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Optional

from . import __version__
from .audiobook import load_cast, plan_book, render_book
from .book import NARRATOR, find_characters, load_book
from .client import MirageaClient, MirageaError
from .config import ConfigError, INSTALL_GUIDE, load_settings
from .dialogue import RenderIncomplete
from .media import MediaError
from .script import ScriptError, parse_voice_spec

COMMANDS = ("render", "plan", "chapters", "characters", "voices", "example")
CLIP = "http://festvox.org/cmu_arctic/cmu_arctic/cmu_us_{}_arctic/wav/arctic_a0003.wav"
EXAMPLE_CAST = {
    "Narrator": {"actor_id": "REPLACE_WITH_ID_FROM_voices_COMMAND", "model": "expressive"},
    "Marcus": {"actor_id": "REPLACE_WITH_ID_FROM_voices_COMMAND", "aliases": ["Mr. Hale"]},
    "Anna": {"actor_id": "REPLACE_WITH_ID_FROM_voices_COMMAND"},
}


def _cast(args: argparse.Namespace):
    speakers, aliases = ({}, {})
    if args.cast:
        speakers, aliases = load_cast(args.cast)
    for raw in args.voice or []:
        name, sep, value = raw.partition("=")
        if not sep:
            raise ScriptError(f"--voice expects NAME=URL (optionally 'NAME=URL | exact words'), got {raw!r}.")
        sp = parse_voice_spec(name.strip(), value.strip())
        speakers[sp.name] = sp
    if NARRATOR not in speakers:
        raise ScriptError("Give the narrator a voice: --cast cast.json (see `example`) or --voice 'Narrator=URL | words'.")
    return speakers, aliases


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="ai-audiobook-generator",
        description="AI audiobook generator: EPUB/TXT/Markdown -> chapter MP3s, SRT and a chaptered M4B, "
        "with a narrator and a cloned voice for each character.",
    )
    p.add_argument("--version", action="version", version=f"ai-audiobook-generator {__version__}")
    sub = p.add_subparsers(dest="command")

    def book_args(s: argparse.ArgumentParser, cast: bool = True) -> None:
        s.add_argument("book", help="book file: .epub, .txt or .md")
        if cast:
            s.add_argument("--cast", metavar="FILE", help="cast JSON: Narrator + characters -> voices")
            s.add_argument("--voice", action="append", metavar="NAME=URL",
                           help="add or override a voice: clip URL to clone ('NAME=URL | exact words') or 'NAME=actor=ID'")
            s.add_argument("--chapters", metavar="RANGE", help="only these chapters, e.g. 1-3,5")
            s.add_argument("--no-chapter-titles", action="store_true", help="do not read chapter titles aloud")

    r = sub.add_parser("render", help="voice the book chapter by chapter and build the M4B")
    book_args(r)
    r.add_argument("-o", "--out", default="audiobook-out", help="output folder (default ./audiobook-out)")
    r.add_argument("--name", help="base file name of the M4B (default: book title)")
    r.add_argument("--no-m4b", action="store_true", help="only write chapter MP3 + SRT files")
    r.add_argument("--no-emotions", action="store_true", help="ignore speech verbs such as whispered/shouted")
    r.add_argument("--concurrency", type=int, help="lines voiced in parallel (default 4)")
    r.add_argument("--json", action="store_true", help="print the result as JSON")

    pl = sub.add_parser("plan", help="show chapters, lines per voice and the length estimate (no API calls)")
    book_args(pl)
    c = sub.add_parser("chapters", help="list the chapters found in the book")
    book_args(c, cast=False)
    ch = sub.add_parser("characters", help="detect speaking characters ('said Anna') to put in the cast")
    ch.add_argument("book")
    ch.add_argument("--min", type=int, default=2, help="minimum number of attributed lines (default 2)")
    v = sub.add_parser("voices", help="list saved voices (actor ids) on your voice-engine account")
    v.add_argument("--limit", type=int, default=50)
    v.add_argument("--offset", type=int, default=0)
    sub.add_parser("example", help="print an example cast.json")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in COMMANDS and not argv[0].startswith("-"):
        argv.insert(0, "render")
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    try:
        if args.command == "example":
            print(json.dumps(EXAMPLE_CAST, indent=2))
            return 0
        if args.command == "voices":
            return asyncio.run(_voices(args.limit, args.offset))
        book = load_book(args.book)
        if args.command == "chapters":
            print(f"{book.title}" + (f" by {book.author}" if book.author else ""))
            for c in book.chapters:
                print(f"{c.index:>3}. {c.title}  ({c.words} words)")
            return 0
        if args.command == "characters":
            found = find_characters(book, args.min)
            if not found:
                print("No attributed dialogue found; the whole book will be read by the narrator.")
            for name, n in found:
                print(f"{name}\t{n} attributed lines")
            return 0
        speakers, aliases = _cast(args)
        if args.command == "plan":
            total = 0.0
            for row in plan_book(book, speakers, aliases, args.chapters, not args.no_chapter_titles):
                total += row["minutes"]
                who = ", ".join(f"{k} {v}" for k, v in row["per_speaker"].items())
                print(f"{row['index']:>3}. {row['title']}: {row['lines']} lines, ~{row['minutes']} min ({who})")
            print(f"\n~{round(total, 1)} minutes of audio.")
            return 0

        def progress(msg: str) -> None:
            print(msg, file=sys.stderr, flush=True)

        kwargs: dict[str, Any] = {}
        if args.concurrency:
            kwargs["concurrency"] = args.concurrency
        result = render_book(
            book, speakers, args.out, aliases=aliases, chapters=args.chapters, m4b=not args.no_m4b, name=args.name,
            announce_titles=not args.no_chapter_titles, emotions=not args.no_emotions, progress=progress, **kwargs,
        )
        if args.json:
            print(json.dumps(result.to_dict(), indent=2, ensure_ascii=False))
        else:
            info = result.to_dict()
            print(f"Audiobook: {info['m4b'] or 'chapter MP3s only'} ({info['duration']}, {len(info['chapters'])} chapters)")
            print(f"Chapter files: {Path(info['chapters'][0]['audio']).parent}   Chapters: {info['chapters_json']}")
            for w in info["warnings"]:
                print("warning:", w, file=sys.stderr)
        return 0
    except RenderIncomplete as exc:
        print(f"error: {exc}", file=sys.stderr)
        for e in exc.errors[:20]:
            print(f"  line {e.get('line')} ({e.get('speaker')}): [{e.get('code')}] {e.get('message')}", file=sys.stderr)
        print("Run the same command again to resume; finished lines are reused.", file=sys.stderr)
        return 3
    except (ScriptError, ConfigError, MediaError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except MirageaError as exc:
        print(f"error: {exc}", file=sys.stderr)
        if exc.code == "missing_api_key":
            print(f"Setup guide: {INSTALL_GUIDE}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ninterrupted: run the same command again to resume", file=sys.stderr)
        return 130


async def _voices(limit: int, offset: int) -> int:
    async with MirageaClient(load_settings()) as client:
        data = await client.list_actors(limit=max(1, min(100, limit)), offset=max(0, offset))
    actors = data.get("items") or data.get("actors") or data.get("data") or []
    if not actors:
        print("No saved voices on this account. Create or save a voice in your Miragea account first (see the setup link in the README), then run this again.")
    for a in actors:
        print(f"{a.get('actor_id') or a.get('id')}\t{a.get('name', '')}\t{a.get('language', '')}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
