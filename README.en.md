# OraDeck ShortDrama

[简体中文](README.md) · [NovelVids upstream](https://github.com/Anning01/novelvids) · [MIT License](LICENSE)

OraDeck ShortDrama is an independently maintained version of NovelVids. It brings script adaptation, character and scene design, storyboarding, AI image and video generation, and editing into a single workspace.

![Short drama workspace](docs/images/screenshots/home.jpg)

## What you can do

- Import a novel or script and organize it into episodes. The importer supports TXT, Markdown, Word, PDF, and pasted text.
- Reuse character views, costumes, voices, locations, and props across scenes.
- Review blocking and shot direction on the storyboard or canvas, and generate reference images and video clips.
- Edit clips, voices, music, and captions on a multitrack timeline. Refinement, remakes, and localization depend on the configured providers.

This edition adds shot direction and continuity controls, character and costume reference handling, dialogue timing, and diagnostics for some video submission and recovery cases. Available generation features vary by model and provider.

## Quick start

Install **uv (Python 3.12+)** and **Node.js 20+ with npm**. Install **FFmpeg** and make it available on `PATH` for frame extraction, editing, and export.

```bash
git clone https://github.com/oraui/Oradeck-ShortDrama.git
cd Oradeck-ShortDrama
```

You can also download and extract the project from **Code → Download ZIP** on GitHub.

| Platform | Start the app |
| --- | --- |
| Windows | Double-click `start.bat` or run `.\start.bat` in PowerShell |
| macOS / Linux | Run `bash start.sh` |

The launcher creates `.env` from `.env.example` and installs dependencies. Open `http://localhost:3000`. The initial local administrator login is `admin` / `123456`. To choose your own credentials, set `SUPER_ADMIN_USERNAME` and `SUPER_ADMIN_PASSWORD` in `.env` before the first start.

Open **Model Configuration** and connect your provider or authorize CatAPI. Create a short-drama project by uploading a document or pasting text. Review episodes, characters, and locations before generating storyboard assets and clips.

## Docker self-hosting

Install Docker with the Compose plugin. Copy `.env.example` to `.env` and set your administrator username and a strong password before starting the stack.

```bash
cp .env.example .env
docker compose up -d --build
docker compose ps
```

Use `Copy-Item .env.example .env` in Windows PowerShell. Open `http://localhost:8080`. Use `docker compose logs -f backend` to inspect the backend and `docker compose down` to stop the stack. Configure HTTPS, access controls, and the appropriate host settings before making the service publicly reachable.

## Data and updates

Back up `data/` for the database and exports, `media/` for project assets, and `.env` for runtime settings. Update a Git checkout with `git pull --ff-only`. Restart with the regular launcher or rebuild with `docker compose up -d --build`. For a native installation, run `npm ci` in `web/` if the npm lockfile changed. When video export fails, check `ffmpeg -version` and `ffprobe -version`.

## Development

The backend uses FastAPI. The frontend in `web/` uses Vue 3, TypeScript, and Vite. Prompt and skill packages live in `prompts/`.

```bash
uv sync --frozen --dev
uv run pytest --no-cov test/test_services/test_storyboard_speech_timing.py
npm --prefix web ci
npm --prefix web test
npm --prefix web run build
```

Include your operating system, launch method, commit, reproduction steps, and redacted logs when reporting an issue with this edition. [Open an issue](https://github.com/oraui/Oradeck-ShortDrama/issues/new)

## Upstream and license

Based on [NovelVids](https://github.com/Anning01/novelvids) by Anning01 and the NovelVids contributors. This repository publishes tested source snapshots to `main`. See the [upstream README](https://github.com/Anning01/novelvids#readme) for original tutorials and demonstrations.

Licensed under the [MIT License](LICENSE). See [NOTICE.md](NOTICE.md) for third-party notices and terms. Use stories, likenesses, recordings, music, and video that you are authorized to process and distribute.
