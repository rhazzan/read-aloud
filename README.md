# ReadAloud

A local reader that reads PDFs, DOCX, TXT and Markdown out loud, with a
"teacher" that explains the sentence you are on. This branch adds per-sentence
spoken explanations to the reader; the whole-book study guide is on
`feature/reading-mode-redesign`.

## Run it

```bat
start.bat
```

Open <http://127.0.0.1:8765>. On first run the script creates a Python virtual
environment and installs the dependencies. It can also be started manually:

```bat
.venv\Scripts\python.exe -m uvicorn server.main:app --host 127.0.0.1 --port 8765
```

There is no build step: the frontend is plain `web/app.js`, `web/index.html`
and `web/styles.css`.

## What it does

- Upload a book or paste text, then read along with sentence highlighting.
- Play/Pause, previous/next unit, repeat sentence or section, speed control,
  bookmarks and a table of contents.
- **Teacher:** press Explain (or `E`) on a sentence to get a spoken aside from
  a free OpenRouter model. Styles include simpler, example and steps.
- Explanations are cached in `data/documents/*.explanations.json`, so asking
  again for the same sentence does not call the model again.
- Two speech providers: a local VoiceStudio engine or ElevenLabs, with an
  engine picker and a voice picker.

## Settings

Open the ⚙ panel to connect a speech provider and choose a voice. In the
Teacher section, add an OpenRouter key and pick a free model; a larger free
model explains better than a tiny one. Free models are rate-limited, so a
request can occasionally need a retry.

## Layout

- `server/` — FastAPI server, extraction/chunking, playback modes, TTS
  providers, the OpenRouter client and the teacher logic.
- `web/` — the reader UI.
- `tests/` — small diagnostic and smoke scripts.
- `data/` — **not committed**: uploads, documents, explanation cache, audio
  cache, logs and `config.json` (which holds API keys).
