"""Encrypted backups of the database and the upgrade jobs' files.

A backup is a gzipped tar of the database and the runs folder (reports and
configuration backups), encrypted with a key derived from APP_SECRET_KEY.
The key is never part of a backup: keep it somewhere else, such as a
password manager. Without it, a backup can't be opened, and saved device
passwords can't be decrypted.

Command line, with the app's environment (inside the container):

    python -m app.backup create
    python -m app.backup list
    python -m app.backup restore <file>    # with the app stopped
"""

import os
import re
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .config import Settings, load_settings
from .crypto import derive_key

DB_NAME = "panos-upgrade-web.db"
SUFFIX = ".backup"
MAGIC = b"PUWBACKUP1\n"
CHUNK = 1024 * 1024
_NAME = re.compile(r"^panos-upgrade-web-(\d{8}-\d{6})" + re.escape(SUFFIX) + "$")


class BackupError(Exception):
    pass


@dataclass
class BackupInfo:
    path: Path
    created: datetime
    size: int

    @property
    def name(self) -> str:
        return self.path.name


# ---- encryption -----------------------------------------------------------
#
# File layout: MAGIC, an 8-byte random nonce prefix, then chunks. Each chunk
# is a 4-byte length and AES-GCM ciphertext; its nonce is the prefix plus the
# chunk number, and the chunk number and a last-chunk flag are authenticated,
# so a reordered or cut-off file fails to decrypt.

def _aad(index: int, last: bool) -> bytes:
    return index.to_bytes(4, "big") + (b"\x01" if last else b"\x00")


def encrypt_stream(src, dst, secret: str) -> None:
    aes = AESGCM(derive_key(secret, "backups"))
    prefix = os.urandom(8)
    dst.write(MAGIC + prefix)
    index, chunk = 0, src.read(CHUNK)
    while True:
        following = src.read(CHUNK)
        last = not following
        sealed = aes.encrypt(prefix + index.to_bytes(4, "big"), chunk, _aad(index, last))
        dst.write(len(sealed).to_bytes(4, "big") + sealed)
        if last:
            return
        index, chunk = index + 1, following


def decrypt_stream(src, dst, secret: str) -> None:
    if src.read(len(MAGIC)) != MAGIC:
        raise BackupError("This isn't a panos-upgrade-web backup file.")
    aes = AESGCM(derive_key(secret, "backups"))
    prefix = src.read(8)
    index = 0
    while True:
        header = src.read(4)
        if len(header) < 4:
            raise BackupError("The backup file is incomplete.")
        sealed = src.read(int.from_bytes(header, "big"))
        nonce = prefix + index.to_bytes(4, "big")
        for last in (False, True):
            try:
                dst.write(aes.decrypt(nonce, sealed, _aad(index, last)))
                break
            except InvalidTag:
                continue
        else:
            raise BackupError("The backup can't be decrypted: APP_SECRET_KEY doesn't match the one "
                              "it was made with, or the file is damaged.")
        if last:
            if src.read(1):
                raise BackupError("The backup file has unexpected data at the end.")
            return
        index += 1


# ---- create, list, prune --------------------------------------------------

def _snapshot_db(db_path: Path, dest: Path) -> None:
    """Copy the live database consistently, even while jobs write to it."""
    source = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    target = sqlite3.connect(dest)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def create_backup(settings: Settings, now: datetime | None = None) -> BackupInfo:
    now = now or datetime.now(timezone.utc)
    out_dir = settings.backups_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"panos-upgrade-web-{now:%Y%m%d-%H%M%S}{SUFFIX}"
    final = out_dir / name
    if final.exists():
        raise BackupError(f"{name} already exists.")

    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".tmp-") as tmp:
        tmp_dir = Path(tmp)
        db_path = settings.data_dir / DB_NAME
        archive = tmp_dir / "backup.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            if db_path.exists():
                _snapshot_db(db_path, tmp_dir / DB_NAME)
                tar.add(tmp_dir / DB_NAME, arcname=DB_NAME)
            if settings.runs_dir.exists():
                tar.add(settings.runs_dir, arcname="runs")
        partial = tmp_dir / name
        with open(archive, "rb") as src, open(partial, "wb") as dst:
            encrypt_stream(src, dst, settings.secret_key)
        os.replace(partial, final)
    prune_backups(settings)
    return BackupInfo(final, now, final.stat().st_size)


def list_backups(settings: Settings) -> list[BackupInfo]:
    """Backups in the backup folder, newest first."""
    out_dir = settings.backups_dir
    if not out_dir.is_dir():
        return []
    found = []
    for path in out_dir.iterdir():
        match = _NAME.match(path.name)
        if match and path.is_file():
            created = datetime.strptime(match.group(1), "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc)
            found.append(BackupInfo(path, created, path.stat().st_size))
    return sorted(found, key=lambda b: b.created, reverse=True)


def find_backup(settings: Settings, name: str) -> BackupInfo | None:
    return next((b for b in list_backups(settings) if b.name == name), None)


def prune_backups(settings: Settings) -> list[Path]:
    if settings.backup_keep <= 0:
        return []
    removed = []
    for old in list_backups(settings)[settings.backup_keep:]:
        old.path.unlink(missing_ok=True)
        removed.append(old.path)
    return removed


# ---- restore --------------------------------------------------------------

def restore_backup(settings: Settings, backup: Path, now: datetime | None = None) -> Path | None:
    """Replace the database and runs folder with a backup's.

    Run it with the app stopped. The current database and runs folder are
    moved aside to <data_dir>/pre-restore-<time>, whose path is returned
    (None if there was nothing to move).
    """
    now = now or datetime.now(timezone.utc)
    data_dir = settings.data_dir
    with tempfile.TemporaryDirectory(dir=data_dir, prefix=".restore-") as tmp:
        tmp_dir = Path(tmp)
        archive = tmp_dir / "backup.tar.gz"
        with open(backup, "rb") as src, open(archive, "wb") as dst:
            decrypt_stream(src, dst, settings.secret_key)
        extracted = tmp_dir / "extracted"
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar.getmembers():
                if member.name != DB_NAME and member.name != "runs" and not member.name.startswith("runs/"):
                    raise BackupError(f"Unexpected file in backup: {member.name}")
            tar.extractall(extracted, filter="data")
        if not (extracted / DB_NAME).exists():
            raise BackupError("The backup has no database.")

        current = [data_dir / DB_NAME, data_dir / f"{DB_NAME}-wal", data_dir / f"{DB_NAME}-shm",
                   settings.runs_dir]
        aside = None
        if any(p.exists() for p in current):
            aside = data_dir / f"pre-restore-{now:%Y%m%d-%H%M%S}"
            aside.mkdir()
            for path in current:
                if path.exists():
                    shutil.move(str(path), aside / path.name)
        shutil.move(str(extracted / DB_NAME), data_dir / DB_NAME)
        if (extracted / "runs").exists():
            shutil.move(str(extracted / "runs"), settings.runs_dir)
    return aside


# ---- schedule -------------------------------------------------------------

class BackupScheduler:
    """Makes a backup every backup_interval_hours, in a background thread.

    The first one is made at startup if the newest backup is older than
    the interval, so restarts don't delay or skip backups.
    """

    def __init__(self, settings: Settings, log=print):
        self.settings = settings
        self.log = log
        self.last_error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.settings.backup_interval_hours > 0

    def start(self) -> None:
        if self.enabled and self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="backups", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def run_now(self) -> BackupInfo:
        with self._lock:
            try:
                info = create_backup(self.settings)
            except Exception as exc:
                self.last_error = f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC: {exc}"
                raise
            self.last_error = None
            return info

    def seconds_until_due(self) -> float:
        interval = self.settings.backup_interval_hours * 3600
        newest = next(iter(list_backups(self.settings)), None)
        if newest is None:
            return 0
        age = (datetime.now(timezone.utc) - newest.created).total_seconds()
        return max(0.0, interval - age)

    def _loop(self) -> None:
        while not self._stop.is_set():
            wait = self.seconds_until_due()
            if wait > 0:
                self._stop.wait(min(wait, 3600))
                continue
            try:
                info = self.run_now()
                self.log(f"Backup saved: {info.path}")
            except Exception as exc:  # noqa: BLE001 - keep the schedule going
                self.log(f"Backup failed: {exc}")
                self._stop.wait(3600)


# ---- command line ---------------------------------------------------------

def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in ("create", "list", "restore") or (argv[0] == "restore") != (len(argv) == 2):
        print(__doc__.split("Command line", 1)[1].split("\n", 2)[2].rstrip())
        return 2
    settings = load_settings()
    try:
        if argv[0] == "create":
            info = create_backup(settings)
            print(f"Backup saved: {info.path} ({_size(info.size)})")
        elif argv[0] == "list":
            for b in list_backups(settings):
                print(f"{b.name}  {_size(b.size)}")
        else:
            path = Path(argv[1])
            if not path.exists():
                path = settings.backups_dir / argv[1]
            aside = restore_backup(settings, path)
            print(f"Restored {path.name}.")
            if aside:
                print(f"The previous database and runs folder were moved to {aside}.")
    except BackupError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
