# ReadAloud

A local reader that reads PDFs, DOCX, TXT and Markdown out loud in your own
chosen voice. Everything runs on this machine: books, audio cache and settings
stay in `data/`.

> This branch is the plain reader. Teacher explanations and the whole-book
> study guide live on `feature/teacher-explanations` and
> `feature/reading-mode-redesign`.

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
- Two speech providers: a local VoiceStudio engine or ElevenLabs, with an
  engine picker and a voice picker.
- Generated audio is cached in `data/cache/`, so rereading does not regenerate it.
- Reading position is saved per document.

## Settings

Open the ⚙ panel to connect a speech provider and choose a voice/preset. No
key is required for the built-in engine; an ElevenLabs key can be added there.

## Layout

- `server/` — FastAPI server, extraction/chunking, playback modes and TTS.
- `web/` — the reader UI.
- `tests/` — small diagnostic and smoke scripts.
- `data/` — **not committed**: uploads, documents, audio cache, logs and
  `config.json` (which holds API keys).
