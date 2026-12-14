# AI Audiobook Generator: EPUB to multi-voice M4B audiobook

[![CI](https://github.com/RTY2345RR/ai-audiobook-generator/actions/workflows/ci.yml/badge.svg)](https://github.com/RTY2345RR/ai-audiobook-generator/actions/workflows/ci.yml) ![License: MIT](https://img.shields.io/badge/license-MIT-blue) ![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)

AI Audiobook Generator is an open-source Python command-line tool that turns an EPUB, TXT or Markdown ebook into a chaptered M4B audiobook with one narrator and a separate voice for each character. It detects who is speaking, voices every line through the Miragea voice API, needs no GPU, and resumes after interruptions.

![AI audiobook generator terminal demo: plan and render an EPUB into an M4B audiobook](docs/images/ai-audiobook-generator-epub-to-m4b-terminal-demo.png)

## Key features

- **Input:** EPUB, TXT or Markdown. Chapters come from the EPUB spine or from headings.
- **Output:** one chaptered **M4B** audiobook, one **MP3** per chapter, **SRT** and **WebVTT** subtitles, a per-line timeline JSON and a chapters JSON.
- **Character voices:** the narrator and every speaking character map to a saved voice in a `cast.json` file. `characters` lists who speaks ("said Anna").
- **Speech verbs to emotion:** "whispered", "shouted" and similar verbs adjust the delivery. Turn it off with `--no-emotions`.
- **No GPU, no model downloads:** the voices are rendered by the Miragea voice API; ffmpeg is bundled through `imageio-ffmpeg`.
- **Resumable:** finished lines are kept. Run the same command again and only missing lines are voiced; no duplicate jobs on retry.
- **Plan first:** `plan` shows chapters, lines per voice and the length estimate without any API call.

## Quick start

```bash
# 1. Voice engine: install the Miragea voice skill/API setup and export your key
#    Install https://miragea.ai/skills/miragea-audio/install.md
export MIRAGEA_API_KEY=your_key

# 2. Run without installing anything
uvx --from git+https://github.com/RTY2345RR/ai-audiobook-generator ai-audiobook-generator voices
```

`voices` prints the saved voices of your account (id, name, language). Put their ids into a cast file (`ai-audiobook-generator example` prints a template):

```json
{
  "Narrator": {"actor_id": "VOICE_ID_1", "model": "expressive"},
  "Marcus":   {"actor_id": "VOICE_ID_2"},
  "Anna":     {"actor_id": "VOICE_ID_1"}
}
```

```bash
uvx --from git+https://github.com/RTY2345RR/ai-audiobook-generator ai-audiobook-generator plan   book.epub --cast cast.json
uvx --from git+https://github.com/RTY2345RR/ai-audiobook-generator ai-audiobook-generator render book.epub --cast cast.json -o out
```

Or install it: `pip install git+https://github.com/RTY2345RR/ai-audiobook-generator` then run `ai-audiobook-generator`.

## Demo: a two-chapter story with a male and a female voice

Real output from the bundled EPUB [`the-lighthouse-keeper.epub`](examples/lighthouse-demo/the-lighthouse-keeper.epub) (an original CC0 story). Marcus is a male voice, the narrator and Anna are a female voice. The run produced a 40-second, two-chapter M4B.

- [Chapter 1 MP3](examples/lighthouse-demo/output/01-chapter-1-the-last-boat.mp3) · [SRT](examples/lighthouse-demo/output/01-chapter-1-the-last-boat.srt)
- [Chapter 2 MP3](examples/lighthouse-demo/output/02-chapter-2-the-lamp.mp3) · [SRT](examples/lighthouse-demo/output/02-chapter-2-the-lamp.srt)
- [Full M4B](examples/lighthouse-demo/output/the-lighthouse-keeper.m4b) · [chapters.json](examples/lighthouse-demo/output/the-lighthouse-keeper.chapters.json)

Transcript excerpt (from the generated SRT):

```
Marcus: You could have gone with them,
Narrator: said Marcus.
Anna: Someone has to tell the lamp it is not alone,
Narrator: Anna whispered.
```

## How it works

![Ebook to audiobook workflow: read book, detect speakers, cast voices, voice lines, build M4B](docs/images/ebook-to-audiobook-multi-voice-workflow-diagram.png)

1. Reads the book and splits it into chapters and lines (quoted speech versus narration).
2. Attributes quotes to characters from speech tags such as "said Anna".
3. Looks each speaker up in `cast.json` (aliases supported) and falls back to the narrator.
4. Submits one voice job per line, with an idempotency key so retries never duplicate work, and downloads the audio.
5. Stitches lines per chapter, writes MP3 + SRT + VTT + timeline, then builds the M4B with chapter markers.

## Use cases

### Convert an EPUB to an audiobook with AI voices
`render book.epub --cast cast.json -o out` gives you `out/book.m4b` plus chapter files.

### Make a multi-voice audiobook with character voices
Add each character to `cast.json`. Run `characters book.epub` first to see who speaks.

### Voice only some chapters
`render book.epub --cast cast.json --chapters 1-3,5` renders a sample before you commit to the whole book.

### Audiobook with synced subtitles
Every chapter gets an SRT and WebVTT file with speaker labels, ready for players and video editors.

## Comparison with other open-source audiobook generators

| Tool | Voices | Needs GPU | Different voice per character | Output |
|---|---|---|---|---|
| **AI Audiobook Generator (this repo)** | Hosted voice API, saved voices | No | Yes, via `cast.json` and speaker detection | M4B, chapter MP3, SRT, VTT |
| ebook2audiobook | Local models (XTTS and others) | GPU recommended | Not documented as automatic | Audio files, M4B |
| audiblez | Local Kokoro model | Optional | No (single voice per run) | M4B, WAV |
| abogen | Local Kokoro model | Optional | Voice mixing, not per-character casting | Audio with synced subtitles |

Local tools run offline and cost no API calls; this one trades that for no GPU and no model downloads. Check each project's README for current features.

## FAQ

### How do I convert an EPUB to an audiobook with AI?
Run `ai-audiobook-generator render book.epub --cast cast.json -o out`. It voices every line and writes a chaptered M4B plus chapter MP3 and SRT files.

### Is there an open-source AI audiobook generator without a GPU?
Yes. This one renders voices through the Miragea voice API, so it runs on a laptop or in CI with Python 3.10+.

### Can an AI audiobook have different voices for each character?
Yes. Map each character name in `cast.json` to a saved voice. Quoted lines attributed to that character ("said Anna") use that voice; everything else uses the narrator.

### Which input formats are supported?
EPUB, TXT and Markdown. Output is M4B (chapters), MP3, SRT and WebVTT.

### How do I get the voice ids for cast.json?
Run `ai-audiobook-generator voices`. It lists the saved voices on your Miragea account.

### What if a run stops halfway?
Run the same command again. Finished lines are reused and running jobs are resumed.

### Can I render just one chapter first?
Yes: `--chapters 1` or `--chapters 1-3,5`.

### Does it work with Audiobookshelf, Apple Books or VLC?
The M4B has chapter markers, which these players read. Test with your own player.

### Which MCP or agent tools go with it?
See Related projects below for MCP servers and Agent Skills that use the same voice engine.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `MIRAGEA_API_KEY is not set` | Export the key (setup link in Quick start). |
| `download_failed` / HTTP 522 | Temporary; run the same command again, finished lines are kept. |
| A character gets the narrator voice | Add the name or an alias to `cast.json`; check `characters`. |
| No voices listed | Save a voice in your Miragea account first. |

## Configuration

| Variable | Meaning |
|---|---|
| `MIRAGEA_API_KEY` | API key for the voice engine (required) |
| `MIRAGEA_WAIT_TIMEOUT` | Seconds to wait per job before resuming later |
| `MIRAGEA_HTTP_TIMEOUT` | HTTP timeout in seconds |

## Related projects

- [multi-speaker-tts](https://github.com/RTY2345RR/multi-speaker-tts): multi speaker text to speech for dialogue scripts.
- [open-podcast-generator](https://github.com/RTY2345RR/open-podcast-generator): documents to a two-host AI podcast.
- [youtube-dubbing-mcp](https://github.com/RTY2345RR/youtube-dubbing-mcp): YouTube dubbing MCP server for AI agents.
- [miragea-voice-mcp](https://github.com/RTY2345RR/miragea-voice-mcp): voiceover MCP server (PyPI: tts-mcp-server).
- [miragea-agent-skills](https://github.com/RTY2345RR/miragea-agent-skills): voiceover Agent Skills for Claude Code.

## Credits and licence

MIT. Demo voices are built from CMU ARCTIC recordings; see [CREDITS.md](CREDITS.md). The demo story is original and CC0.
