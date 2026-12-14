"""Backups and exports for every app (AMY-63).

Two things, both under the app's own API key (the hub has it; people and service accounts
don't reach these):

* ``GET /api/backup``: everything needed to bring the app back, as one ``.tar.gz``: its data
  directory with each SQLite database copied consistently (SQLite's backup API, so it's safe
  while the app runs), files, and its secrets. Big re-downloadable things (models, engines,
  caches) are left out by the app's ``exclude`` list.
* ``POST /api/backup/restore`` (the archive as the body): checked, unpacked next to the data as
  ``.restore-pending``, and swapped in when the app next starts (``apply_pending_restore``,
  called before the databases open). The previous data is kept in ``.restore-previous``. The
  caller restarts the app (the hub does).
* ``GET /api/export``: the app's content in open, readable formats (Markdown, CSV, JSON, docx,
  xlsx...) as a ``.zip``, from the app's ``exporter``. Never keys or secrets: this is what goes
  to a GitHub backup (AMY-64) or to another tool.

Use::

    from amy_common.backup import apply_pending_restore, backup_router

    apply_pending_restore(settings.data_dir)          # first thing at startup
    app.include_router(backup_router(settings.data_dir, "tasks", __version__,
                                     exporter=my_export, exclude=["cache"]))
"""

from __future__ import annotations

import hmac
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
import time
import zipfile
from collections.abc import Callable, Iterable
from pathlib import Path, PurePosixPath

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

PENDING = ".restore-pending"
PREVIOUS = ".restore-previous"
MANIFEST = "amy-backup.json"
SQLITE_HEADER = b"SQLite format 3\x00"
SKIP_SUFFIXES = ("-wal", "-shm", "-journal")
MAX_RESTORE = 20 << 30  # 20 GB

# (relative path inside the zip, bytes or text)
ExportFile = tuple[str, bytes | str]
Exporter = Callable[[], Iterable[ExportFile]]


class BackupError(ValueError):
    """Shown to the caller (HTTP 400)."""


def _is_sqlite(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return f.read(16) == SQLITE_HEADER
    except OSError:
        return False


def _excluded(rel: PurePosixPath, exclude: Iterable[str]) -> bool:
    if rel.parts and rel.parts[0] in (PENDING, PREVIOUS):
        return True
    text = rel.as_posix()
    return any(text == e or text.startswith(e.rstrip("/") + "/") for e in exclude)


def snapshot(data_dir: Path, app: str, version: str, exclude: Iterable[str] = ()) -> Path:
    """Write a backup of ``data_dir`` to a temporary ``.tar.gz`` and return its path."""
    data_dir = Path(data_dir)
    exclude = [e.strip("/") for e in exclude]
    fd, name = tempfile.mkstemp(prefix=f"{app}-backup-", suffix=".tar.gz")
    os.close(fd)
    out = Path(name)
    files = 0
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(out, "w:gz") as tar:
        for path in sorted(data_dir.rglob("*")):
            rel = PurePosixPath(path.relative_to(data_dir).as_posix())
            if _excluded(rel, exclude) or path.is_symlink() or not path.is_file():
                continue
            if path.name.endswith(SKIP_SUFFIXES):
                continue
            source = path
            if _is_sqlite(path):
                # A consistent copy, even while the app writes (WAL included).
                source = Path(tmp) / f"db-{files}"
                src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
                dst = sqlite3.connect(source)
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
            tar.add(source, arcname=f"data/{rel}", recursive=False)
            files += 1
        meta = json.dumps(
            {
                "app": app,
                "version": version,
                "created_at": time.time(),
                "files": files,
                "excluded": exclude,
            },  # fmt: skip
            indent=2,
        ).encode()
        info = tarfile.TarInfo(MANIFEST)
        info.size = len(meta)
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(meta))
    return out


def stage_restore(data_dir: Path, archive: Path, app: str) -> dict:
    """Check a backup and unpack it as ``.restore-pending``; returns its manifest."""
    data_dir = Path(data_dir)
    pending = data_dir / PENDING
    staging = data_dir / f"{PENDING}.tmp"
    shutil.rmtree(staging, ignore_errors=True)
    try:
        with tarfile.open(archive, "r:gz") as tar:
            members = tar.getmembers()
            meta_member = next((m for m in members if m.name == MANIFEST), None)
            if meta_member is None:
                raise BackupError("That isn't an Amy-WorkspAIce backup (no amy-backup.json).")
            meta = json.load(tar.extractfile(meta_member))
            if meta.get("app") != app:
                raise BackupError(f"That's a backup of {meta.get('app')!r}, not {app}.")
            total = 0
            for m in members:
                if m.name == MANIFEST:
                    continue
                p = PurePosixPath(m.name)
                if (
                    not m.isfile()
                    or p.is_absolute()
                    or ".." in p.parts
                    or p.parts[:1] != ("data",)
                    or len(p.parts) < 2
                ):
                    raise BackupError(f"Unexpected entry in the backup: {m.name}")
                total += m.size
                if total > MAX_RESTORE:
                    raise BackupError("That backup is too big to restore.")
            staging.mkdir(parents=True)
            for m in members:
                if m.name == MANIFEST:
                    continue
                target = staging / Path(*PurePosixPath(m.name).parts[1:])
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(m) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
            (staging / MANIFEST).write_bytes(json.dumps(meta).encode())
    except (tarfile.TarError, OSError, ValueError, EOFError) as exc:
        shutil.rmtree(staging, ignore_errors=True)
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"Couldn't read that backup: {exc}") from exc
    shutil.rmtree(pending, ignore_errors=True)
    staging.rename(pending)
    return meta


def apply_pending_restore(data_dir: Path, exclude: Iterable[str] = ()) -> dict | None:
    """At startup, before anything opens the data: swap in a staged restore. Everything the
    backup covers moves to ``.restore-previous`` (replacing an older one); excluded paths
    (models, caches) stay. Returns the restored backup's manifest, or None."""
    data_dir = Path(data_dir)
    pending = data_dir / PENDING
    if not (pending / MANIFEST).is_file():
        return None
    exclude = [e.strip("/") for e in exclude]
    meta = json.loads((pending / MANIFEST).read_text())
    previous = data_dir / PREVIOUS
    shutil.rmtree(previous, ignore_errors=True)
    previous.mkdir()
    for entry in list(data_dir.iterdir()):
        rel = PurePosixPath(entry.name)
        if entry.name in (PENDING, PREVIOUS) or _excluded(rel, exclude):
            continue
        shutil.move(str(entry), previous / entry.name)
    (pending / MANIFEST).unlink()
    for entry in list(pending.iterdir()):
        target = data_dir / entry.name
        if target.exists() and entry.is_dir():  # an excluded directory the backup also has
            shutil.copytree(entry, target, dirs_exist_ok=True)
            shutil.rmtree(entry)
        elif target.exists():
            shutil.copy2(entry, target)
            entry.unlink()
        else:
            shutil.move(str(entry), target)
    shutil.rmtree(pending, ignore_errors=True)
    return meta


def export_zip(exporter: Exporter) -> Path:
    """The exporter's files as a temporary ``.zip``."""
    fd, name = tempfile.mkstemp(prefix="export-", suffix=".zip")
    os.close(fd)
    seen: set[str] = set()
    with zipfile.ZipFile(name, "w", zipfile.ZIP_DEFLATED) as z:
        for path, content in exporter():
            clean = PurePosixPath(str(path).replace("\\", "/"))
            if clean.is_absolute() or ".." in clean.parts or not clean.parts:
                continue
            arc = clean.as_posix()
            stem, dot, ext = arc.rpartition(".") if "." in clean.name else (arc, "", "")
            n = 2
            while arc in seen:
                arc = f"{stem} ({n}){dot}{ext}" if dot else f"{stem} ({n})"
                n += 1
            seen.add(arc)
            z.writestr(arc, content.encode() if isinstance(content, str) else content)
    return Path(name)


SECRET_NAMES = {"secret", "password", "token", "salt", "auth", "p256dh", "endpoint", "api_key"}
SECRET_ENDINGS = ("_hash", "_secret", "_token", "_password", "_api_key", "_salt")


def _secret_column(name: str) -> bool:
    n = name.lower()
    return n in SECRET_NAMES or n.endswith(SECRET_ENDINGS)


def sqlite_export(
    db_path: Path, folder: str = "database", skip_tables: Iterable[str] = ()
) -> Iterable[ExportFile]:
    """Every table of a SQLite database as ``<folder>/<table>.json`` (a list of rows), for a
    complete, tool-readable export. Columns that hold secrets (``secret``, ``password``, ``token``,
    ``api_key``, ``auth``, ``*_hash``, ``*_token``...) and the ``skip_tables`` are left out.
    JSON text columns stay text."""
    skip = set(skip_tables)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
            "AND name NOT LIKE '%_fts%' ORDER BY name")]  # fmt: skip
        for table in tables:
            if table in skip:
                continue
            cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
            keep = [c for c in cols if not _secret_column(c)]
            if not keep:
                continue
            quoted = ", ".join(f'"{c}"' for c in keep)
            rows = [
                {c: (v.hex() if isinstance(v, bytes) else v) for c, v in zip(keep, r, strict=True)}
                for r in conn.execute(f'SELECT {quoted} FROM "{table}"')  # noqa: S608 - names from the schema
            ]
            yield f"{folder}/{table}.json", json.dumps(rows, indent=1, ensure_ascii=False)
    finally:
        conn.close()


def safe_name(text: str, fallback: str = "untitled") -> str:
    """A file name from a title: no slashes or control characters, at most 80 characters."""
    keep = "".join(c if c.isalnum() or c in " -_.,()&'" else "-" for c in (text or ""))
    keep = " ".join(keep.split()).strip(" .-")[:80]
    return keep or fallback


def _main_key_only(request: Request) -> None:
    given = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
    expected = getattr(request.app.state, "api_key", "") or ""
    if not given or not expected or not hmac.compare_digest(given.encode(), expected.encode()):
        raise HTTPException(401, "Backups need this app's own API key (the hub has it).")


def backup_router(
    data_dir: Path,
    app: str,
    version: str,
    exporter: Exporter | None = None,
    exclude: Iterable[str] = (),
) -> APIRouter:
    """``/api/backup``, ``/api/backup/restore`` and ``/api/export`` for an app."""
    router = APIRouter(prefix="/api")
    exclude = list(exclude)

    def _remove(path: Path) -> BackgroundTask:
        return BackgroundTask(lambda: path.unlink(missing_ok=True))

    @router.get("/backup", include_in_schema=True)
    async def backup(request: Request) -> FileResponse:
        """Everything needed to restore this app, as a .tar.gz (its own API key only)."""
        _main_key_only(request)
        import anyio

        path = await anyio.to_thread.run_sync(snapshot, data_dir, app, version, exclude)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        name = f"{app}-{version}-{stamp}.tar.gz"
        return FileResponse(
            path, media_type="application/gzip", filename=name, background=_remove(path)
        )

    @router.post("/backup/restore")
    async def restore(request: Request) -> dict:
        """Stage a backup (the .tar.gz as the body); it's applied when the app restarts."""
        _main_key_only(request)
        import anyio

        fd, name = tempfile.mkstemp(suffix=".tar.gz")
        tmp = Path(name)
        try:
            size = 0
            with os.fdopen(fd, "wb") as f:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > MAX_RESTORE:
                        raise HTTPException(413, "That backup is too big.")
                    f.write(chunk)
            try:
                meta = await anyio.to_thread.run_sync(stage_restore, data_dir, tmp, app)
            except BackupError as exc:
                raise HTTPException(400, str(exc)) from None
        finally:
            tmp.unlink(missing_ok=True)
        return {"staged": True, "restart_needed": True, "backup": meta}

    @router.get("/export")
    async def export(request: Request) -> FileResponse:
        """This app's content in open formats, as a .zip (no keys or secrets)."""
        _main_key_only(request)
        if exporter is None:
            raise HTTPException(404, "This app has nothing to export.")
        import anyio

        path = await anyio.to_thread.run_sync(export_zip, exporter)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        name = f"{app}-export-{stamp}.zip"
        return FileResponse(
            path, media_type="application/zip", filename=name, background=_remove(path)
        )

    return router
