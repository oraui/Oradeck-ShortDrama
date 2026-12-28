"""Backup and verify this Windows installation without moving its project data."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import time
import zipfile
import io
from contextlib import closing

ROOT = Path(__file__).resolve().parent
TABLES = ("novels", "chapters", "scenes", "videos", "assets", "ai_tasks")
EXCLUDED = {".git", ".venv", "node_modules", ".tools", "__pycache__",
            ".pytest_cache", ".mypy_cache", ".ruff_cache"}
ACTIVE_TASKS_EXIT_CODE = 3


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def database(path: Path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)


def check_storage():
    from config import settings
    if settings.DATABASE_URL != "sqlite://./data/novelvids.db":
        raise RuntimeError("This updater requires the local data/novelvids.db database.")
    for name, expected in (("MEDIA_PATH", "media"), ("CHAPTER_EXPORT_PATH", "data/chapter-exports"),
                           ("STUDIO_MEDIA_CACHE_PATH", "data/studio-media"),
                           ("CREATION_AGENT_CHECKPOINT_PATH", "data/creation_agent_checkpoints.db")):
        if Path(getattr(settings, name)).resolve() != (ROOT / expected).resolve():
            raise RuntimeError(f"Custom storage location requires a separate backup plan: {name}")


def records():
    with database(ROOT / "data/novelvids.db") as connection:
        return {table: [row[0] for row in connection.execute(f"SELECT id FROM {table} ORDER BY id")]
                for table in TABLES}


def active_generation():
    with closing(database(ROOT / "data/novelvids.db")) as connection:
        connection.execute("BEGIN")
        return connection.execute("""
            SELECT
                (SELECT count(*) FROM ai_tasks WHERE status IN (1, 2, 6)),
                (SELECT count(*) FROM videos WHERE status IN (1, 2, 6)),
                (SELECT id FROM videos WHERE status IN (1, 2, 6) ORDER BY id LIMIT 1),
                (SELECT stage FROM ai_tasks WHERE status IN (1, 2, 6) ORDER BY created_at LIMIT 1)
        """).fetchone()


def idle(wait_seconds=0, *, poll_seconds=5):
    check_storage()
    deadline = time.monotonic() + wait_seconds
    last_status = None
    next_notice = 0
    while True:
        status = active_generation()
        tasks, videos, video_id, stage = status
        if not (tasks or videos):
            print("后台任务已清空，可以更新。", flush=True)
            return 0

        now = time.monotonic()
        if now >= deadline:
            print("后台任务仍在运行，工作台继续提供服务。请在任务完成后再次启动更新。", flush=True)
        if status != last_status or now >= next_notice or now >= deadline:
            details = f"后台任务 {tasks} 项，视频 {videos} 项"
            if video_id is not None:
                details += f"，含视频 #{video_id}"
            if stage == "waiting_media":
                details += "，正在同步生成结果"
            remaining = max(0, int(deadline - now + 0.999))
            suffix = f"。任务完成后自动继续，剩余等待 {remaining} 秒。" if remaining else "。"
            print(details + suffix, flush=True)
            last_status, next_notice = status, now + 30
        if now >= deadline:
            return ACTIVE_TASKS_EXIT_CODE
        time.sleep(min(poll_seconds, deadline - now))


def backup():
    check_storage()
    destination = ROOT.parent / "NovelVids-backups" / datetime.now().strftime("%Y%m%d-%H%M%S-%f-before-update")
    files = []
    for base, directories, names in os.walk(ROOT):
        directories[:] = [name for name in directories if name not in EXCLUDED]
        files.extend(Path(base) / name for name in names)
    size = sum(path.stat().st_size for path in files)
    if shutil.disk_usage(ROOT.parent).free < size + 512 * 1024 * 1024:
        raise RuntimeError("Not enough disk space for a complete backup.")
    destination.mkdir(parents=True, exist_ok=False)
    manifest = []
    for source in files:
        relative = source.relative_to(ROOT)
        target = destination / "workspace" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        checksum = digest(source)
        if checksum != digest(target):
            raise RuntimeError(f"Backup verification failed: {relative}")
        manifest.append({"path": relative.as_posix(), "size": source.stat().st_size, "sha256": checksum})
    for path in (destination / "workspace/data").glob("*.db"):
        with database(path) as connection:
            if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError(f"Database backup failed its integrity check: {path.name}")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    payload = {"root": str(ROOT), "commit": commit, "files": manifest, "records": records()}
    (destination / "manifest.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    (ROOT / ".git/local-last-backup.txt").write_text(str(destination), encoding="utf-8")
    print(f"Verified backup: {destination} ({len(files)} files, {size} bytes)", flush=True)


def verify(after_start=False):
    destination = Path((ROOT / ".git/local-last-backup.txt").read_text(encoding="utf-8"))
    saved = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    for entry in saved["files"]:
        name = entry["path"]
        # SQLite readers update the shared-memory lock file; project content is in DB/WAL.
        if name.endswith(".db-shm"):
            continue
        protected = name == ".env" or name.startswith("media/") or (not after_start and name.startswith("data/"))
        if protected:
            path = ROOT / name
            if not path.is_file() or digest(path) != entry["sha256"]:
                raise RuntimeError(f"Protected file changed or missing: {name}. Backup: {destination}")
    if after_start:
        current = records()
        for table, ids in saved["records"].items():
            if not set(ids).issubset(current[table]):
                raise RuntimeError(f"Missing existing project records in {table}. Backup: {destination}")
        print("Existing project records, media and .env verified.")
    else:
        print("All data, media and .env files unchanged.")


def ensure_uv():
    """Install the standalone Windows uv executable from its hash-verified PyPI wheel."""
    target = ROOT / ".tools/uv/uv.exe"
    if not target.is_file():
        import httpx
        import platform
        tag = {"AMD64": "win_amd64", "ARM64": "win_arm64"}.get(platform.machine())
        if not tag:
            raise RuntimeError("Unsupported Windows architecture for the local updater.")
        with httpx.Client(timeout=120, follow_redirects=True) as client:
            response = client.get("https://pypi.org/pypi/uv/json")
            response.raise_for_status()
            wheel = next(item for item in response.json()["urls"] if item["filename"].endswith(f"-{tag}.whl"))
            response = client.get(wheel["url"])
            response.raise_for_status()
            content = response.content
        if hashlib.sha256(content).hexdigest() != wheel["digests"]["sha256"]:
            raise RuntimeError("uv download checksum mismatch.")
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            entry = next(name for name in archive.namelist() if name.endswith(".data/scripts/uv.exe"))
            executable = archive.read(entry)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(executable)
    print(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("idle", "backup", "verify", "verify-after-start", "ensure-uv"))
    parser.add_argument("--wait-seconds", type=int, default=0)
    args = parser.parse_args()
    if args.wait_seconds < 0:
        parser.error("--wait-seconds must be nonnegative")
    os.chdir(ROOT)
    if args.action == "idle":
        raise SystemExit(idle(args.wait_seconds))
    {"backup": backup, "verify": verify,
     "verify-after-start": lambda: verify(after_start=True), "ensure-uv": ensure_uv}[args.action]()
