# ReadAloud

A local reader that reads PDFs, DOCX, TXT and Markdown out loud, with a patient
"teacher" that can explain the whole book instead of interrupting the text every
sentence.

## Run it

```bat
start.bat
```

Open <http://127.0.0.1:8765>. On first run the script creates a Python virtual
environment and installs the dependencies. It can also be started manually:

```bat
.venv\Scripts\python.exe -m uvicorn server.main:app --host 127.0.0.1 --port 8765
```

No build step: the frontend is plain `web/app.js`, `web/index.html` and
`web/styles.css`.

### From any terminal

Add this project's `bin/` folder to your PATH once. It contains two wrappers
with the same name, so the command works in both shells:

```powershell
read_aloud-start          # PowerShell (and cmd)
```

```bash
read_aloud-start          # Git Bash / WSL
```

Options: `--host ADDRESS`, `--port PORT`, `--reload`. Stop with Ctrl+C. The
wrappers locate the project relative to themselves, so the command keeps
working if the folder is moved. If the server is already running, the command
prints its URL and exits instead of starting a second copy.

## Modes

- **Silent** — text only, no audio.
- **Read-along** — reads the book and highlights the sentence being spoken.
- **Explain** — builds a study guide for the whole document, splits it into
  lecture-sized parts, and explains each part before you move to the next.
  Play/Pause controls the teacher's voice just like the book's voice.

The server provides:

- `GET /api/teacher/{doc_id}/outline` — the parts, titles and which are ready.
- `POST /api/teacher/lecture` — explain one part (`doc_id`, `part_index`, `force`).
- `GET /api/teacher/audio/{doc_id}/{key}` — the spoken explanation.

Lectures are cached in `data/`, so explaining the same part twice does not call
the model again. Cached parts survive model changes and are invalidated when the
prompt version changes.

## Settings

Open the ⚙ panel in the app to connect a speech provider (VoiceStudio or
ElevenLabs) and the teacher model (OpenRouter). Free OpenRouter models are
rate-limited per model; the teacher tries a short ladder of larger free models
and reports a clear error when all of them are busy. Small sub-3B models are
skipped because they reply with their own reasoning instead of an explanation.

## Layout

- `server/` — FastAPI server, extraction/chunking, playback modes, TTS providers,
  OpenRouter client and the study-guide logic.
- `web/` — the reader UI.
- `tests/` — small diagnostic and smoke scripts.
- `data/` — **not committed**: uploads, documents, audio cache, logs and
  `config.json` (which holds API keys).

Everything runs locally. Uploaded books and generated audio never leave the
machine, except for the text sent to the configured speech and teacher APIs.
