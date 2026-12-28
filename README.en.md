# OraDeck ShortDrama

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="web/public/brand/oradeck-dark.png">
  <img src="web/public/brand/oradeck-light.png" width="280" alt="OraDeck">
</picture>

[Download ZIP](https://github.com/oraui/Oradeck-ShortDrama/archive/refs/heads/main.zip) · [简体中文](README.md) · [MIT License](LICENSE)

OraDeck brings script adaptation, character and scene design, storyboarding, AI image and video generation, and editing into a single workspace for short-drama creators.

## What you can do

- Import a novel or script and organize it into episodes. The importer supports TXT, Markdown, Word, PDF, and pasted text.
- Reuse character views, costumes, voices, locations, and props across scenes.
- Review blocking and shot direction on the storyboard or canvas, and generate reference images and video clips.
- Edit clips, voices, music, and captions on a multitrack timeline. Refinement, remakes, and localization depend on the configured providers.

The workspace provides shot direction and continuity controls, character and costume reference handling, dialogue timing, and diagnostics for some video submission and recovery cases. Available generation features vary by model and provider.

## Quick start

Install **uv (Python 3.12+)** and **Node.js 22.12+ with npm**. Install **FFmpeg** and make it available on `PATH` for frame extraction, editing, and export.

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

Open **Model Configuration** and connect your provider. Create a short-drama project by uploading a document or pasting text. Review episodes, characters, and locations before generating storyboard assets and clips.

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

If you downloaded the ZIP, extract the new version to a fresh directory and restore your backed-up data and configuration. This repository publishes source snapshots on `main` for Git and ZIP updates.

## Development

The backend uses FastAPI. The frontend in `web/` uses Vue 3, TypeScript, and Vite. Prompt and skill packages live in `prompts/`.

```bash
uv sync --frozen --dev
uv run pytest --no-cov test/test_api/test_diagnostics.py
npm --prefix web ci
npm --prefix web test
npm --prefix web run build
```

Include your operating system, launch method, commit, reproduction steps, and redacted logs when reporting an issue with OraDeck. [Open an issue](https://github.com/oraui/Oradeck-ShortDrama/issues/new)

## License

Licensed under the [MIT License](LICENSE). Copyright and third-party notices are in [NOTICE.md](NOTICE.md). Use stories, likenesses, recordings, music, and video that you are authorized to process and distribute.
