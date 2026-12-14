"""`Dialogue`: speakers + lines -> one stitched MP3/WAV, per-line files, SRT, VTT and a JSON timeline.

Every line is one voice-engine job. Jobs are saved in `<out>/.ai-audiobook-generator/state.json`
as soon as they are submitted, so re-running the same render resumes: finished lines are
reused, running ones are polled, nothing is submitted twice. Editing one line re-voices
only that line (each job is keyed by a fingerprint of its request).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional, Union

import httpx

from . import exports, media
from .client import MirageaClient, MirageaError, new_idempotency_key
from .config import load_settings
from .script import Line, ScriptError, Speaker, parse_items, parse_speakers, parse_text
from .tags import to_engine

DEFAULT_GAP = 0.35  # seconds of silence between two speakers
SAME_SPEAKER_FACTOR = 0.6  # a speaker continuing after their own line pauses less
INTERRUPT_GAP = 0.05
STATE_DIR = ".ai-audiobook-generator"
WORDS_PER_SECOND = 2.6

ProgressFn = Callable[[str], Any]


class RenderIncomplete(Exception):
    """Some lines are not voiced yet (still rendering or failed). Re-run the same render to resume."""

    def __init__(self, message: str, errors: list[dict[str, Any]], voiced: int, total: int) -> None:
        super().__init__(message)
        self.errors = errors
        self.voiced = voiced
        self.total = total


@dataclass
class RenderResult:
    audio: Path
    srt: Path
    vtt: Path
    timeline: Path
    transcript: Path
    lines: list[Path]
    duration: float
    segments: list[dict[str, Any]]
    warnings: list[str] = field(default_factory=list)
    reused_lines: int = 0
    new_lines: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "audio": str(self.audio), "srt": str(self.srt), "vtt": str(self.vtt), "timeline": str(self.timeline),
            "transcript": str(self.transcript), "lines": [str(p) for p in self.lines],
            "duration_seconds": round(self.duration, 3), "duration": exports.clock(self.duration),
            "segments": len(self.segments), "reused_lines": self.reused_lines, "new_lines": self.new_lines,
            "warnings": self.warnings,
        }


def fingerprint(payload: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:24] or "speaker"


def _atomic_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


class Dialogue:
    """A multi-speaker dialogue to render with cloned or saved voices.

    >>> from ai_audiobook_generator import Dialogue
    >>> d = Dialogue()
    >>> d.speaker("Maya", "https://example.com/maya.wav", reference_text="Exact words in the clip.")  # doctest: +SKIP
    >>> d.speaker("Leo", actor_id="12345")  # doctest: +SKIP
    >>> d.say("Maya", "Did it work?").say("Leo", "Every line.", emotion="excited")  # doctest: +SKIP
    >>> d.render("out/")  # doctest: +SKIP
    """

    def __init__(
        self,
        speakers: Union[dict[str, Any], list[Any], None] = None,
        lines: Optional[list[Union[Line, dict[str, Any]]]] = None,
        *,
        model: Optional[str] = None,
        gap: float = DEFAULT_GAP,
        title: Optional[str] = None,
    ) -> None:
        self.speakers: dict[str, Speaker] = parse_speakers(speakers) if speakers else {}
        self.lines: list[Line] = []
        if model is not None and model not in ("expressive", "standard"):
            raise ScriptError("model must be 'expressive' or 'standard'.")
        self.model = model
        self.gap = self._check_gap(gap)
        self.title = title
        for ln in lines or []:
            if isinstance(ln, Line):
                self.lines.append(ln)
            else:
                self.lines.extend(parse_items([ln], self.speakers or None))

    @staticmethod
    def _check_gap(gap: float) -> float:
        try:
            gap = float(gap)
        except (TypeError, ValueError):
            raise ScriptError("gap must be seconds (0-3).") from None
        if not 0 <= gap <= 3:
            raise ScriptError("gap must be between 0 and 3 seconds.")
        return gap

    # ------------------------------------------------------------ building
    @classmethod
    def from_script(
        cls,
        script: Union[str, Path, dict, list],
        speakers: Union[dict[str, Any], list[Any], None] = None,
        **kwargs: Any,
    ) -> "Dialogue":
        """Build from a `Name: line` script (text or file path) or a JSON document/list.

        `speakers` adds or overrides voices from the script's own voices block.
        """
        extra = parse_speakers(speakers) if speakers else {}
        doc_speakers, lines, opts = _reparse(script, extra)
        merged = {**doc_speakers, **extra}
        for k, v in opts.items():
            if k in ("gap", "model", "title") and k not in kwargs:
                kwargs[k] = v
        d = cls(**kwargs)
        d.speakers = merged
        d.lines = lines
        return d

    @classmethod
    def from_json(cls, source: Union[str, Path, dict], **kwargs: Any) -> "Dialogue":
        if isinstance(source, (str, Path)) and not str(source).lstrip().startswith("{"):
            source = json.loads(Path(source).read_text(encoding="utf-8-sig"))
        elif isinstance(source, str):
            source = json.loads(source)
        return cls.from_script(source, **kwargs)

    def speaker(
        self,
        name: str,
        voice: Optional[str] = None,
        *,
        reference_audio_url: Optional[str] = None,
        reference_text: Optional[str] = None,
        actor_id: Optional[str] = None,
        model: Optional[str] = None,
        speed: Optional[float] = None,
        language: Optional[str] = None,
        emotion: Union[str, list[str], None] = None,
    ) -> "Dialogue":
        """Add or replace a speaker. `voice` may be a clip URL (cloned) or a saved-voice actor id."""
        data: dict[str, Any] = {
            "voice": voice, "reference_audio_url": reference_audio_url, "reference_text": reference_text,
            "actor_id": actor_id, "model": model, "speed": speed, "language": language,
        }
        if emotion:
            data["tags"] = [emotion] if isinstance(emotion, str) else list(emotion)
        sp = Speaker.from_dict(name, {k: v for k, v in data.items() if v is not None})
        self.speakers[sp.name] = sp
        return self

    def say(
        self, speaker: str, text: str, *, emotion: Union[str, list[str], None] = None, pause_after: Optional[float] = None
    ) -> "Dialogue":
        item: dict[str, Any] = {"speaker": speaker, "text": text}
        if emotion:
            item["emotion"] = emotion
        if pause_after is not None:
            item["pause_after"] = pause_after
        self.lines.extend(parse_items([item], self.speakers or None))
        return self

    def add_script(self, text: str) -> "Dialogue":
        self.lines.extend(parse_text(text, self.speakers or None))
        return self

    def pause(self, seconds: float = 0.8) -> "Dialogue":
        if not self.lines:
            raise ScriptError("Add a line before a pause.")
        self.lines[-1].pause_after = (self.lines[-1].pause_after or 0.0) + max(0.0, min(10.0, float(seconds)))
        return self

    # ------------------------------------------------------------ planning
    def _require_voices(self) -> None:
        missing = sorted({ln.speaker for ln in self.lines} - set(self.speakers))
        if missing:
            raise ScriptError(
                f"No voice for speaker(s): {', '.join(missing)}. Map each one to a clip URL "
                "(--voice 'Name=https://clip.wav' plus --ref-text) or a saved voice (--actor 'Name=ID')."
            )

    def payload(self, line: Line) -> tuple[dict[str, Any], list[str]]:
        sp = self.speakers[line.speaker]
        model = sp.model or self.model
        payload: dict[str, Any] = {"text": line.text, "format": "wav"}
        if sp.actor_id:
            payload["actor_id"] = sp.actor_id
        else:
            payload["reference_audio_url"] = sp.reference_audio_url
            if sp.reference_text:
                payload["reference_text"] = sp.reference_text
        if model:
            payload["model"] = model
        if sp.speed:
            payload["speed"] = sp.speed
        if sp.language:
            payload["language"] = sp.language
        labels, unknown = to_engine(line.tags or sp.tags, model)
        if labels:
            payload["tags"] = labels
        return payload, unknown

    def gaps(self) -> list[float]:
        """Silence before each line: natural turn-taking gaps, explicit [pause] values win."""
        out: list[float] = []
        for i, ln in enumerate(self.lines):
            if i == 0:
                out.append(ln.pause_before or 0.0)
                continue
            prev = self.lines[i - 1]
            if prev.pause_after is not None:
                out.append(prev.pause_after)
                continue
            tags = {t.lower() for t in ln.tags}
            if tags & {"interrupting", "interrupts", "cuts in", "打断"}:
                out.append(INTERRUPT_GAP)
                continue
            base = self.gap * (SAME_SPEAKER_FACTOR if prev.speaker == ln.speaker else 1.0)
            # small deterministic variation so turns don't sound metronomic (+-12%)
            h = int(hashlib.md5(f"{i}:{ln.text}".encode()).hexdigest()[:4], 16) / 0xFFFF
            out.append(round(base * (0.88 + 0.24 * h), 3))
        return out

    def plan(self) -> dict[str, Any]:
        """Dry run: what would be sent, estimated duration, warnings. No API calls."""
        self._require_voices()
        warnings: list[str] = []
        items = []
        seen: set[str] = set()
        gaps = self.gaps()
        est = 0.0
        for i, ln in enumerate(self.lines):
            payload, unknown = self.payload(ln)
            for u in unknown:
                warnings.append(f"Line {i + 1} ({ln.speaker}): tag [{u}] is not a known emotion and was skipped.")
            fp = fingerprint(payload)
            speed = self.speakers[ln.speaker].speed or 1.0
            secs = (len(ln.text.split()) or max(1, len(ln.text) // 3)) / WORDS_PER_SECOND / speed
            est += secs + gaps[i]
            items.append({"index": i + 1, "speaker": ln.speaker, "text": ln.text, "tags": ln.tags or self.speakers[ln.speaker].tags,
                          "engine_tags": payload.get("tags", []), "gap_before": gaps[i], "estimated_seconds": round(secs, 2), "duplicate": fp in seen})
            seen.add(fp)
        for name, sp in self.speakers.items():
            if sp.reference_audio_url and not sp.reference_text:
                warnings.append(f"Speaker {name}: no reference_text; the engine transcribes the clip itself. "
                                "Give the exact words for the most faithful clone.")
        return {"speakers": {n: s.to_dict() for n, s in self.speakers.items()}, "lines": items,
                "jobs": len(seen), "estimated_seconds": round(est, 1), "warnings": warnings}

    # ------------------------------------------------------------ rendering
    def render(self, out_dir: Union[str, Path] = "dialogue-out", **kwargs: Any) -> RenderResult:
        """Synchronous wrapper around :meth:`arender`."""
        return asyncio.run(self.arender(out_dir, **kwargs))

    async def arender(
        self,
        out_dir: Union[str, Path] = "dialogue-out",
        *,
        name: str = "dialogue",
        format: str = "mp3",
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        concurrency: Optional[int] = None,
        loudness: Optional[float] = -16.0,
        speaker_labels: bool = True,
        progress: Optional[ProgressFn] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        sleep: Optional[Callable[[float], Awaitable[None]]] = None,
    ) -> RenderResult:
        fmt = format.lower().lstrip(".")
        if fmt not in ("mp3", "wav"):
            raise ScriptError("format must be mp3 or wav.")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", name):
            raise ScriptError("name must be a plain file name (letters, digits, . _ -).")
        if not self.lines:
            raise ScriptError("The dialogue has no lines.")
        self._require_voices()
        out = Path(out_dir).expanduser()
        state_dir = out / STATE_DIR
        cache = state_dir / "cache"
        state_path = state_dir / "state.json"
        state: dict[str, Any] = {}
        if state_path.exists():
            try:
                state = json.loads(state_path.read_text(encoding="utf-8")).get("jobs", {})
            except (ValueError, AttributeError):
                state = {}
        settings = load_settings().with_overrides(api_key, base_url)
        limit = max(1, min(16, concurrency or settings.concurrency))
        lock = asyncio.Lock()
        errors: list[dict[str, Any]] = []
        warnings: list[str] = []
        counters = {"reused": 0, "new": 0}

        payloads: list[tuple[dict[str, Any], str]] = []
        for i, ln in enumerate(self.lines):
            payload, unknown = self.payload(ln)
            for u in unknown:
                warnings.append(f"Line {i + 1} ({ln.speaker}): tag [{u}] is not a known emotion and was skipped.")
            payloads.append((payload, fingerprint(payload)))
        unique: dict[str, tuple[int, dict[str, Any]]] = {}
        for i, (payload, fp) in enumerate(payloads):
            unique.setdefault(fp, (i, payload))

        async def save() -> None:
            async with lock:
                _atomic_json(state_path, {"version": 1, "jobs": state})

        async def say(msg: str) -> None:
            if progress:
                res = progress(msg)
                if asyncio.iscoroutine(res):
                    await res

        todo = [fp for fp in unique if not (state.get(fp, {}).get("status") == "succeeded"
                                             and (cache / f"{fp}.wav").exists())]
        counters["reused"] = len(unique) - len(todo)

        async def one(fp: str, client: MirageaClient, sem: asyncio.Semaphore) -> None:
            index, payload = unique[fp]
            ln = self.lines[index]
            job = state.get(fp) or {}
            if job.get("status") in ("failed", "succeeded") or not job.get("idempotency_key"):
                job = {"idempotency_key": new_idempotency_key(), "status": "pending"}
                state[fp] = job
            async with sem:
                try:
                    if not job.get("task_id"):
                        await say(f"Voicing line {index + 1} ({ln.speaker})")
                        task = await client.create_audio(payload, job["idempotency_key"])
                        job["task_id"] = task.get("task_id")
                        job["status"] = task.get("status", "queued")
                        await save()
                        if not job["task_id"]:
                            raise MirageaError("invalid_response", "The voice engine returned no task_id.")
                    else:
                        await say(f"Resuming line {index + 1} ({ln.speaker}), task {job['task_id']}")
                    task = await client.wait_for_task(job["task_id"])
                    if task.get("status") != "succeeded":
                        err = task.get("error") or {}
                        job["status"] = "failed"
                        job["error"] = {"code": err.get("code", "failed"), "message": err.get("message", "synthesis failed")}
                        errors.append({"line": index + 1, "speaker": ln.speaker, "task_id": job["task_id"], **job["error"]})
                        await save()
                        return
                    url = ((task.get("result") or {}).get("audio_url")) or task.get("audio_url")
                    if not url:
                        raise MirageaError("invalid_result", "The finished task has no audio_url.")
                    target = cache / f"{fp}.wav"
                    target.unlink(missing_ok=True)
                    tmp = await client.download(url, cache / f".{fp}.part.wav")
                    os.replace(tmp, target)
                    job["status"] = "succeeded"
                    job.pop("error", None)
                    counters["new"] += 1
                    await save()
                    await say(f"Line {index + 1} ({ln.speaker}) done")
                except MirageaError as exc:
                    if exc.code == "wait_timeout":
                        job["status"] = "running"
                        errors.append({"line": index + 1, "speaker": ln.speaker, "code": exc.code,
                                       "task_id": job.get("task_id"),
                                       "message": "still rendering; run the same render again to resume"})
                    else:
                        if not exc.retryable:
                            job["status"] = "failed"
                        job["error"] = {"code": exc.code, "message": exc.message}
                        errors.append({"line": index + 1, "speaker": ln.speaker, "code": exc.code,
                                       "message": exc.message, "task_id": job.get("task_id")})
                    await save()

        if todo:
            client_kwargs: dict[str, Any] = {"transport": transport}
            if sleep is not None:
                client_kwargs["sleep"] = sleep
            sem = asyncio.Semaphore(limit)
            async with MirageaClient(settings, **client_kwargs) as client:
                await asyncio.gather(*(one(fp, client, sem) for fp in todo))
            await save()

        voiced = sum(1 for fp in unique if state.get(fp, {}).get("status") == "succeeded"
                     and (cache / f"{fp}.wav").exists())
        if voiced < len(unique):
            raise RenderIncomplete(
                f"{len(unique) - voiced} of {len(unique)} line(s) are not voiced yet. "
                "Run the same render again: finished lines are kept and running jobs are resumed.",
                errors, voiced, len(unique),
            )
        return self._stitch(out, name, fmt, payloads, cache, loudness, speaker_labels, warnings, counters)

    def _stitch(self, out: Path, name: str, fmt: str, payloads: list[tuple[dict[str, Any], str]], cache: Path,
                loudness: Optional[float], speaker_labels: bool, warnings: list[str],
                counters: dict[str, int]) -> RenderResult:
        lines_dir = out / "lines"
        if lines_dir.exists():
            for old in lines_dir.glob("*.wav"):
                old.unlink()
        lines_dir.mkdir(parents=True, exist_ok=True)
        stitch = out / STATE_DIR / f"{name}.stitch.wav"
        writer = media.WavWriter(stitch)
        gaps = self.gaps()
        segments: list[dict[str, Any]] = []
        line_files: list[Path] = []
        decoded: dict[str, bytes] = {}
        try:
            for i, (ln, (payload, fp)) in enumerate(zip(self.lines, payloads)):
                writer.silence(gaps[i])
                pcm = decoded.get(fp)
                if pcm is None:
                    pcm = media.decode_line(cache / f"{fp}.wav")
                    decoded = {fp: pcm}  # keep only the last one in memory
                start = writer.seconds
                writer.pcm(pcm)
                lf = lines_dir / f"{i + 1:03d}-{_slug(ln.speaker)}.wav"
                media.write_pcm_wav(pcm, lf)
                line_files.append(lf)
                segments.append({
                    "index": i + 1, "speaker": ln.speaker, "text": ln.text, "tags": ln.tags,
                    "engine_tags": payload.get("tags", []), "start": round(start, 3), "end": round(writer.seconds, 3),
                    "gap_before": gaps[i], "file": f"lines/{lf.name}",
                })
            writer.silence(0.3)
        finally:
            writer.close()
        total = writer.seconds
        audio = out / f"{name}.{fmt}"
        meta = out / STATE_DIR / f"{name}.ffmeta"
        meta.write_text(media.ffmetadata({
            "title": self.title or "Multi-speaker dialogue",
            "artist": ", ".join(dict.fromkeys(ln.speaker for ln in self.lines)),
            "comment": "Made with ai-audiobook-generator (https://github.com/RTY2345RR/ai-audiobook-generator)",
        }), encoding="utf-8")
        try:
            media.encode_mix(stitch, audio, fmt=fmt, metadata_file=meta if fmt == "mp3" else None, loudness=loudness)
        finally:
            stitch.unlink(missing_ok=True)
            meta.unlink(missing_ok=True)
        tl = [{"speaker": s["speaker"], "text": s["text"], "start": s["start"], "end": s["end"]} for s in segments]
        srt = out / f"{name}.srt"
        srt.write_text(exports.build_srt(tl, speaker_labels=speaker_labels), encoding="utf-8")
        vtt = out / f"{name}.vtt"
        vtt.write_text(exports.build_vtt(tl, speaker_labels=speaker_labels), encoding="utf-8")
        transcript = out / f"{name}.txt"
        transcript.write_text(exports.build_transcript(tl), encoding="utf-8")
        timeline = out / f"{name}.timeline.json"
        speakers = {}
        for n, sp in self.speakers.items():
            if any(ln.speaker == n for ln in self.lines):
                speakers[n] = {"voice": "saved" if sp.actor_id else "cloned", **({"model": sp.model} if sp.model else {})}
        _atomic_json(timeline, {
            "version": 1,
            "generator": "ai-audiobook-generator",
            "title": self.title,
            "audio": audio.name,
            "format": fmt,
            "sample_rate": media.SAMPLE_RATE,
            "duration": round(total, 3),
            "speakers": speakers,
            "segments": segments,
        })
        return RenderResult(audio=audio, srt=srt, vtt=vtt, timeline=timeline, transcript=transcript, lines=line_files,
                            duration=total, segments=segments, warnings=warnings,
                            reused_lines=counters["reused"], new_lines=counters["new"])


def _reparse(script: Any, speakers: dict[str, Speaker]):
    """Parse again with the merged speaker set (names validated, case-insensitively matched)."""
    from .script import split_front_matter

    src = script
    if isinstance(src, Path) or (isinstance(src, str) and "\n" not in src and Path(src).suffix and Path(src).exists()):
        path = Path(src)
        text = path.read_text(encoding="utf-8-sig")
        src = json.loads(text) if path.suffix.lower() == ".json" else text
    if isinstance(src, str) and src.lstrip().startswith(("{", "[")):
        try:
            src = json.loads(src)
        except json.JSONDecodeError:
            pass
    if isinstance(src, str):
        front, body = split_front_matter(src)
        return front, parse_text(body, {**front, **speakers} or None), {}
    if isinstance(src, list):
        return {}, parse_items(src, speakers or None), {}
    if not isinstance(src, dict):
        raise ScriptError("The script must be text, a JSON object/list, or a path to a .txt/.md/.json file.")
    doc_speakers = parse_speakers(src.get("speakers") or src.get("voices") or {})
    opts = {k: src[k] for k in ("gap", "model", "title") if k in src}
    merged = {**doc_speakers, **speakers}
    lines_src = src.get("lines") or src.get("dialogue") or src.get("script")
    if lines_src is None:
        raise ScriptError('The JSON document needs a "lines" list (or a "script" string).')
    if isinstance(lines_src, str):
        front, body = split_front_matter(lines_src)
        merged = {**front, **merged}
        return {**doc_speakers, **front}, parse_text(body, merged or None), opts
    return doc_speakers, parse_items(lines_src, merged or None), opts
