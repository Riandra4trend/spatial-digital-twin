"""Resumable, checksum-verified downloads of the sample data and model files in :mod:`app.samples.catalog`.

* Samples are cached in ``<samples_dir>/<sample id>/<file>`` (``SDT_SAMPLES_DIR``, default ``data_dir/samples``);
  models go to ``data_dir/models/<file>``, where the detectors and depth model auto-discover them.
* A download is written to ``<file>.part`` and resumed with an HTTP ``Range`` request after an interruption (if the
  server ignores the range, it starts over). Only after the size and sha256 match the catalog is it renamed into
  place, so a file under its final name is complete; ``.verified.json`` records the digest so status checks never
  re-hash large files. Mirrors are tried in order, transient errors are retried with back-off.
* ``SDT_SAMPLES_LOCAL_TUM`` (an extracted ``rgbd_dataset_freiburg1_room`` folder, its .tgz, or a folder holding
  them and the TUM movies) stands in for the TUM downloads, so a dev box does not fetch 782 MB again.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..config import get_settings
from .catalog import TUM_TGZ, RemoteFile, get_model, get_sample, sample_files

log = logging.getLogger("sdt.samples")

FetchProgress = Callable[[int, "int | None"], None]   # (bytes done, bytes total)
USER_AGENT = "spatial-digital-twin-samples/1"
RECORD = ".verified.json"
_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


class FetchError(RuntimeError):
    """A file could not be downloaded or failed verification."""


class _Retryable(Exception):
    pass


def samples_root() -> Path:
    s = get_settings()
    return s.samples_dir or s.data_dir / "samples"


def sample_dir(sample_id: str) -> Path:
    return samples_root() / get_sample(sample_id).id


def models_dir() -> Path:
    return get_settings().data_dir / "models"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(4 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _lock(path: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(str(path), threading.Lock())


def _read_record(folder: Path) -> dict[str, Any]:
    try:
        return json.loads((folder / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_record(dest: Path, digest: str) -> None:
    rec = _read_record(dest.parent)
    st = dest.stat()
    rec[dest.name] = {"size": st.st_size, "sha256": digest, "mtime_ns": st.st_mtime_ns}
    tmp = dest.parent / (RECORD + ".tmp")
    tmp.write_text(json.dumps(rec, indent=1), encoding="utf-8")
    os.replace(tmp, dest.parent / RECORD)


def is_complete(f: RemoteFile, dest: Path) -> bool:
    """Cheap check: the file is in place with the catalog size (files only get their final name once verified)."""
    try:
        return dest.is_file() and dest.stat().st_size == f.size
    except OSError:
        return False


def verify(f: RemoteFile, dest: Path) -> bool:
    """Full check: size and sha256 (from the record when the file is unchanged since it was verified)."""
    if not is_complete(f, dest):
        return False
    if f.sha256 is None:
        return True
    st = dest.stat()
    rec = _read_record(dest.parent).get(dest.name) or {}
    if rec.get("size") == st.st_size and rec.get("mtime_ns") == st.st_mtime_ns and rec.get("sha256"):
        return rec["sha256"] == f.sha256
    digest = sha256_file(dest)
    if digest == f.sha256:
        _write_record(dest, digest)
        return True
    return False


def _stream_to(url: str, part: Path, total: int | None, progress: FetchProgress | None, timeout: float) -> None:
    """Append the rest of ``url`` to ``part`` (Range resume), restarting if the server ignores the range."""
    import httpx

    offset = part.stat().st_size if part.exists() else 0
    if total is not None and offset > total:
        part.unlink()
        offset = 0
    if total is not None and offset == total:
        return
    headers = {"User-Agent": USER_AGENT, "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    with httpx.stream("GET", url, headers=headers, follow_redirects=True,
                      timeout=httpx.Timeout(timeout, connect=min(timeout, 20.0))) as r:
        if r.status_code == 416:  # nothing left to send for that offset: the .part is complete or bogus
            part.unlink(missing_ok=True)
            raise _Retryable("server rejected the resume offset")
        if r.status_code == 206:
            start = r.headers.get("Content-Range", "").removeprefix("bytes ").split("-")[0]
            if not start.isdigit() or int(start) != offset:
                part.unlink(missing_ok=True)
                raise _Retryable(f"server resumed at the wrong offset ({r.headers.get('Content-Range')})")
            mode = "ab"
        elif r.status_code == 200:
            offset, mode = 0, "wb"  # full body (no Range sent, or the server ignored it)
        elif r.status_code in (408, 425, 429) or r.status_code >= 500:
            raise _Retryable(f"HTTP {r.status_code}")
        else:
            raise FetchError(f"HTTP {r.status_code} from {url}")
        done = offset
        with open(part, mode, buffering=1 << 20) as fh:
            # no chunk_size: write whatever arrived, so an interrupted transfer keeps it for the resume
            for chunk in r.iter_bytes():
                fh.write(chunk)
                done += len(chunk)
                if progress is not None:
                    progress(done, total)
                if total is not None and done > total:
                    raise FetchError(f"{url} is larger than the expected {total} bytes")


def download(f: RemoteFile, dest: Path, *, progress: FetchProgress | None = None, timeout: float = 60.0,
             retries: int = 3, backoff_s: float = 2.0) -> Path:
    """Download ``f`` to ``dest`` (resuming ``dest.part``), verify size and sha256, and return ``dest``.

    Already verified files are returned at once. A checksum mismatch after a resumed download is retried once from
    scratch; otherwise it raises :class:`FetchError` and deletes the partial file. Exceptions raised by
    ``progress`` (e.g. job cancellation) propagate and leave the ``.part`` for a later resume."""
    import httpx

    transient = (_Retryable, httpx.TransportError, httpx.StreamError)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _lock(dest):
        if verify(f, dest):
            return dest
        part = dest.with_name(dest.name + ".part")
        errors: list[str] = []
        fresh_retry_done = False
        for url in f.urls:
            attempt = 0
            while attempt < retries:
                resumed = part.exists() and part.stat().st_size > 0
                try:
                    _stream_to(url, part, f.size, progress, timeout)
                except FetchError as e:
                    errors.append(str(e))
                    break  # permanent for this mirror
                except transient as e:
                    attempt += 1
                    errors.append(f"{url}: {type(e).__name__}: {e}")
                    log.warning("download of %s interrupted (%s), attempt %d/%d", f.name, e, attempt, retries)
                    time.sleep(backoff_s * attempt)
                    continue
                size = part.stat().st_size if part.exists() else 0
                if size != f.size:
                    errors.append(f"{url}: got {size} of {f.size} bytes")
                    attempt += 1
                    continue
                digest = sha256_file(part)
                if f.sha256 and digest != f.sha256:
                    part.unlink(missing_ok=True)
                    if resumed and not fresh_retry_done:
                        fresh_retry_done = True
                        log.warning("checksum mismatch after resuming %s: downloading it again", f.name)
                        continue
                    raise FetchError(f"{f.name}: checksum mismatch (expected {f.sha256[:12]}..., got {digest[:12]}...)")
                os.replace(part, dest)
                _write_record(dest, digest)
                log.info("downloaded %s (%.1f MB)", dest, f.size / 1e6)
                return dest
        raise FetchError(f"could not download {f.name}: " + "; ".join(errors[-4:]))


# ------------------------------------------------------------------------------------------------- local TUM copy
def local_tum_root() -> Path | None:
    """The ``SDT_SAMPLES_LOCAL_TUM`` path, if set and present."""
    p = get_settings().samples_local_tum
    return p if p is not None and p.exists() else None


def local_tum_file(f: RemoteFile) -> Path | None:
    """A local stand-in for a TUM download: for the archive, the extracted sequence folder (preferred: no
    decompression) or the .tgz; for the movies / ground truth, a same-named file of the right size next to it."""
    root = local_tum_root()
    if root is None:
        return None
    if f.name == TUM_TGZ.name:
        from .tum import ConversionError, resolve_sequence

        try:
            return resolve_sequence(root)
        except ConversionError:
            return None
    folders = [root, root.parent] if root.is_dir() else [root.parent, root.parent.parent]
    for d in folders:
        cand = d / f.name
        if is_complete(f, cand):
            return cand
    return None


# ------------------------------------------------------------------------------------------------- samples, models
def fetch_sample(sample_id: str, *, progress: FetchProgress | None = None) -> dict[str, Path]:
    """Make every file of a sample available locally (downloading what is missing) and return ``{file name: path}``.

    Derived samples include the files of the samples they use. For the TUM archive the path may be the extracted
    sequence folder when ``SDT_SAMPLES_LOCAL_TUM`` points at one (:func:`app.samples.tum.convert_tum_rgbd` takes
    either)."""
    pairs = sample_files(sample_id)
    total = sum(f.size for _, f in pairs)
    out: dict[str, Path] = {}
    base = 0
    for owner, f in pairs:
        local = local_tum_file(f) if get_sample(owner).local_override else None
        if local is not None:
            out[f.name] = local
        else:
            def file_progress(done: int, _total: int | None, base: int = base) -> None:
                if progress is not None:
                    progress(base + done, total)

            out[f.name] = download(f, sample_dir(owner) / f.name, progress=file_progress)
        base += f.size
        if progress is not None:
            progress(base, total)
    return out


def sample_status(sample_id: str) -> dict[str, Any]:
    """Which files of a sample are present (cheap: no hashing). ``fetched`` means everything needed is local."""
    files = []
    for owner, f in sample_files(sample_id):
        local = local_tum_file(f) if get_sample(owner).local_override else None
        path = local or sample_dir(owner) / f.name
        present = local is not None or is_complete(f, path)
        files.append({"name": f.name, "size": f.size, "present": present, "local_copy": local is not None,
                      "path": str(path)})
    return {"id": sample_id, "fetched": all(x["present"] for x in files), "files": files,
            "missing_bytes": sum(x["size"] for x in files if not x["present"])}


def model_path(model_id: str, folder: Path | None = None) -> Path | None:
    """Where an installed model file is (an explicit ``SDT_*`` setting wins, then ``data_dir/models``)."""
    m = get_model(model_id)
    if m.setting:
        explicit = getattr(get_settings(), m.setting, None)
        if explicit and Path(explicit).is_file() and Path(explicit).name == m.file.name:
            return Path(explicit)
    p = (folder or models_dir()) / m.file.name
    return p if is_complete(m.file, p) else None


def fetch_model(model_id: str, *, folder: Path | None = None, progress: FetchProgress | None = None) -> Path:
    """Download a model file into ``folder`` (default ``data_dir/models``) unless it is already there."""
    m = get_model(model_id)
    return download(m.file, (folder or models_dir()) / m.file.name, progress=progress)
