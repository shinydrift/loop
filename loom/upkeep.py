"""Keeps Loom's data quick and backed up, in a container of its own next to the running Looms.

python /upkeep.py                          # once a day, for as long as it runs
python /upkeep.py now                      # once, right away
python /upkeep.py list
python /upkeep.py restore <part> [<copy>]  # with that Loom stopped; without a copy, the newest

Loom writes a few files for each change and never alters one. Which of them count is in catalog.db.
So a backup is a copy of catalog.db, a list of the files at that time, and those of them that are
not in the backup yet. Loom can go on meanwhile, and one more day costs little space.

Only the tidying here deletes files, and never while a backup is being made.
"""

import os
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import closing, suppress
from datetime import UTC, datetime, timedelta
from pathlib import Path

# The folder with the data, and the ontology that describes it. The names are those in compose.yaml.
PARTS = {
    "loom": (Path("/loom/examples/retail/.warehouse"), "/loom/examples/retail/ontology"),
    "knowledge": (Path("/data"), "/knowledge/ontology"),
}
BACKUPS = Path("/backups")
# In UTC. It is night in America then. Loom only gives up on tidying if changes keep coming.
HOUR = 10
# What Loom's tables looked like before is only there to look back. More of it makes changes slow.
# Who changed what is in a log that stays whole.
HISTORY = "3d"
# A backup must not take the last space on a disk that others need too.
ROOM = 1024**3
CATALOG = "catalog.db"
NAME = "%Y-%m-%dT%H-%M-%S"


def tidy(ontology: str) -> bool:
    command = [sys.executable, "-m", "loom.cli", "compact", ontology, "--yes"]
    command += ["--expire", HISTORY, "--delete-unused"]
    # The result is said twice, and this is the half for programs.
    return subprocess.run(command, stdout=subprocess.DEVNULL).returncode == 0


def back_up(data: Path, folder: Path, days: int, now: datetime) -> Path:
    files = folder / "files"
    files.mkdir(parents=True, exist_ok=True)
    new, done = folder / "new", folder / f"{now:{NAME}}.db"
    new.unlink(missing_ok=True)
    # First, so that every file it names is there already when the files are copied.
    with (
        closing(sqlite3.connect(f"file:{data / CATALOG}?mode=ro", uri=True, timeout=30)) as source,
        closing(sqlite3.connect(new)) as copy,
    ):
        source.backup(copy)
    if shutil.disk_usage(files).free - _size(data, _missing(data, files)) < ROOM:
        raise OSError("the disk is nearly full")
    names = _files(data)
    _copy_missing(data, files)
    check(new, data, files)
    _list(done).write_text("\n".join(map(str, names)))
    new.replace(done)
    for old in copies(folder)[:-1]:
        if datetime.strptime(old.stem, NAME).replace(tzinfo=UTC) < now - timedelta(days=days):
            old.unlink()
            _list(old).unlink(missing_ok=True)
    _drop_unneeded(folder)
    return done


def restore(data: Path, folder: Path, name: str | None) -> Path:
    found = copies(folder)
    if name:
        found = [copy for copy in found if copy.stem == name]
    if not found:
        raise FileNotFoundError(f"there is no such copy in {folder}")
    check(found[-1], data, folder / "files")
    _copy_missing(folder / "files", data)
    current = data / CATALOG
    if current.exists():
        # Kept, so that a wrong restore can be taken back.
        current.replace(data / f"{CATALOG}.before-restore")
    for left in ("-journal", "-wal", "-shm"):
        (data / f"{CATALOG}{left}").unlink(missing_ok=True)
    _copy(found[-1], current)
    return found[-1]


def copies(folder: Path) -> list[Path]:
    """Oldest first."""
    return sorted(folder.glob("*.db"))


def check(catalog: Path, data: Path, files: Path) -> None:
    """Raise unless the catalog can be read and the files hold every table in it."""
    with closing(sqlite3.connect(f"file:{catalog}?mode=ro", uri=True)) as db:
        if (answer := db.execute("pragma integrity_check").fetchone()[0]) != "ok":
            raise ValueError(f"{catalog} is damaged: {answer}")
        rows = db.execute("select table_name, metadata_location from iceberg_tables").fetchall()
    for table, location in rows:
        path = Path(location.removeprefix("file://"))
        if not (files / path.relative_to(data)).is_file():
            raise ValueError(f"the backup lacks {path.name} of the table {table}")


def _list(copy: Path) -> Path:
    return copy.with_suffix(".files")


def _drop_unneeded(folder: Path) -> None:
    """Delete the files that no copy we still have was made with."""
    lists = [_list(copy) for copy in copies(folder)]
    if not all(path.exists() for path in lists):
        # A copy from before there were lists. It is gone after some days.
        return
    needed = {name for path in lists for name in path.read_text().splitlines()}
    for name in _files(folder / "files"):
        if str(name) not in needed:
            (folder / "files" / name).unlink()


def _files(folder: Path) -> list[Path]:
    names = [path.relative_to(folder) for path in folder.rglob("*") if path.is_file()]
    return [n for n in names if not n.parts[0].startswith(CATALOG) and n.suffix != ".part"]


def _size(folder: Path, names: list[Path]) -> int:
    size = 0
    for name in names:
        # A change that does not go through takes its files with it.
        with suppress(FileNotFoundError):
            size += (folder / name).stat().st_size
    return size


def _missing(source: Path, target: Path) -> list[Path]:
    # One that was still being written last time is longer now.
    return [
        name
        for name in _files(source)
        if not (target / name).exists() or _size(source, [name]) != _size(target, [name])
    ]


def _copy_missing(source: Path, target: Path) -> None:
    for name in _missing(source, target):
        (target / name).parent.mkdir(parents=True, exist_ok=True)
        try:
            _copy(source / name, target / name)
        except FileNotFoundError:
            # As above.
            if (source / name).exists():
                raise


def _copy(source: Path, target: Path) -> None:
    part = target.with_name(f"{target.name}.part")
    shutil.copyfile(source, part)
    part.replace(target)


def run(days: int) -> bool:
    worked = True
    for name, (data, ontology) in PARTS.items():
        if not (data / CATALOG).exists():
            continue
        if not tidy(ontology):
            say(f"{name}: could not tidy")
            worked = False
        if not days:
            continue
        try:
            copy = back_up(data, BACKUPS / name, days, datetime.now(UTC))
            say(f"{name}: backed up as {copy.stem}")
        except (OSError, ValueError, sqlite3.Error) as error:
            say(f"{name}: could not back up: {type(error).__name__}: {error}")
            worked = False
    if worked:
        (BACKUPS / "done").touch()
    return worked


def is_due(done: datetime | None, now: datetime) -> bool:
    """Whether it has not run since the last time that it was HOUR. So a computer that was asleep
    then catches up, and what failed is tried again."""
    last = now.replace(hour=HOUR, minute=0, second=0, microsecond=0)
    if last > now:
        last -= timedelta(days=1)
    return done is None or done < last


def last_done() -> datetime | None:
    try:
        return datetime.fromtimestamp((BACKUPS / "done").stat().st_mtime, UTC)
    except FileNotFoundError:
        return None


def say(text: str) -> None:
    print(text, flush=True)


def main(arguments: list[str]) -> int:
    days = int(os.environ.get("BACKUP_DAYS") or 7)
    match arguments:
        case []:
            say(
                f"tidies every day at {HOUR}:00 UTC, "
                + (f"keeps {days} days" if days else "no backups")
            )
            while True:
                # First, so that Loom has its tables when everything starts together.
                time.sleep(60)
                if is_due(last_done(), datetime.now(UTC)) and not run(days):
                    say("tries again in an hour")
                    time.sleep(3600)
        case ["now"]:
            return 0 if run(days) else 1
        case ["healthy"]:
            done = last_done()
            return 0 if done and datetime.now(UTC) - done < timedelta(days=2) else 1
        case ["list"]:
            for name in PARTS:
                for copy in copies(BACKUPS / name):
                    say(f"{name} {copy.stem}")
        case ["restore", part, *name] if part in PARTS and len(name) < 2:
            try:
                copy = restore(PARTS[part][0], BACKUPS / part, *(name or [None]))
            except (OSError, ValueError, sqlite3.Error) as error:
                say(f"Nothing was restored: {error}")
                return 1
            say(f"{part}: restored {copy.stem}")
        case _:
            say(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
