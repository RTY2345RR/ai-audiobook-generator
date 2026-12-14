"""Fake voice engine on httpx.MockTransport: no network, no API key, real ffmpeg."""

from __future__ import annotations

import io
import json
import math
import struct
import wave
from typing import Any

import httpx
import pytest

API_KEY = "sk-test-SECRET-0000"
FEMALE = "http://festvox.org/cmu_arctic/cmu_arctic/cmu_us_slt_arctic/wav/arctic_a0003.wav"
MALE = "http://festvox.org/cmu_arctic/cmu_arctic/cmu_us_bdl_arctic/wav/arctic_a0003.wav"
REF_TEXT = "For the twentieth time that evening the two men shook hands."


def tone_wav(seconds: float, freq: float = 220.0, rate: int = 24000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"".join(
            struct.pack("<h", int(8000 * math.sin(2 * math.pi * freq * n / rate))) for n in range(int(seconds * rate))
        ))
    return buf.getvalue()


class FakeEngine:
    def __init__(self) -> None:
        self.created: list[dict[str, Any]] = []
        self.keys: list[str] = []
        self.tasks: dict[str, dict[str, Any]] = {}
        self.clip_seconds = 1.0
        self.fail_text: str | None = None
        self.hold = False

    def release(self) -> None:
        for tid, task in self.tasks.items():
            if task["status"] == "running":
                task.update(status="succeeded", result={"audio_url": f"https://cdn.test/{tid}.wav"})

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "cdn.test":
            assert "authorization" not in request.headers  # the key never goes to the CDN
            return httpx.Response(200, content=tone_wav(self.clip_seconds))
        assert request.headers.get("authorization") == f"Bearer {API_KEY}"
        assert "Mozilla/5.0" in request.headers.get("user-agent", "")
        if path.endswith("/actors"):
            return httpx.Response(200, json={"actors": [{"actor_id": "42", "name": "Narrator"}], "has_more": False})
        if path.endswith("/audio/generations"):
            body = json.loads(request.content)
            self.created.append(body)
            self.keys.append(request.headers["idempotency-key"])
            tid = f"t{len(self.created)}"
            failed = bool(self.fail_text and self.fail_text in body["text"])
            self.tasks[tid] = {
                "task_id": tid,
                "status": "failed" if failed else ("running" if self.hold else "succeeded"),
                "result": None if (failed or self.hold) else {"audio_url": f"https://cdn.test/{tid}.wav"},
                "error": {"code": "synthesis_failed", "message": "boom"} if failed else None,
            }
            return httpx.Response(202, json={"task_id": tid, "status": "queued"})
        if "/tasks/" in path:
            return httpx.Response(200, json=self.tasks[path.rsplit("/", 1)[1]])
        return httpx.Response(404, json={"error": {"code": "not_found", "message": path}})


async def _no_sleep(_):
    return None


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.setenv("MIRAGEA_API_KEY", API_KEY)
    monkeypatch.setenv("MIRAGEA_WAIT_TIMEOUT", "5")
    fake = FakeEngine()
    fake.render_kwargs = {"transport": httpx.MockTransport(fake.handler), "sleep": _no_sleep}
    return fake


SCRIPT = f"""---
Maya: {FEMALE} | {REF_TEXT}
Leo: {MALE} | {REF_TEXT} | speed=1.05
---
# a comment
Leo: Two people, two cloned voices.
[pause 1.2s]
Maya [excited]: And subtitles with our names!
Maya: Still me. [laughs]
Leo (whispering): Keep it down. [pause 0.5] Okay, done.
"""
