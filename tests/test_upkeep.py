import importlib.util
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

SOURCE = Path(__file__).parent.parent / "loom" / "upkeep.py"
NOW = datetime(2026, 12, 28, 12, tzinfo=UTC)


@pytest.fixture
def upkeep(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("upkeep", SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "BACKUPS", tmp_path / "backups")
    monkeypatch.setattr(module, "ROOM", 0)
    module.BACKUPS.mkdir()
    return module


@pytest.fixture
def data(tmp_path):
    """Like Loom's: a catalog that says which file describes each table now."""
    folder = tmp_path / "data"
    folder.mkdir()
    with closing(sqlite3.connect(folder / "catalog.db")) as db, db:
        db.execute("create table iceberg_tables (table_name text, metadata_location text)")
        db.execute("insert into iceberg_tables values ('orders', '')")
    change(folder, "one")
    return folder


def change(data: Path, name: str, table: str = "orders") -> None:
    file = data / "sales" / table / f"{name}.json"
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(name)
    with closing(sqlite3.connect(data / "catalog.db")) as db, db:
        db.execute("update iceberg_tables set metadata_location = ?", (f"file://{file}",))


def current(data: Path) -> str:
    with closing(sqlite3.connect(data / "catalog.db")) as db:
        (location,) = db.execute("select metadata_location from iceberg_tables").fetchone()
    return Path(location.removeprefix("file://")).read_text()


def test_restores_the_newest_or_an_older_copy(upkeep, data, tmp_path):
    folder = tmp_path / "backups" / "loom"
    first = upkeep.back_up(data, folder, 7, NOW)
    change(data, "two")
    upkeep.back_up(data, folder, 7, NOW + timedelta(days=1))
    change(data, "three")
    (data / "sales" / "orders" / "two.json").unlink()

    upkeep.restore(data, folder, None)
    assert current(data) == "two"
    upkeep.restore(data, folder, first.stem)
    assert current(data) == "one"


def test_keeps_the_days_it_is_told_and_always_the_newest(upkeep, data, tmp_path):
    folder = tmp_path / "backups" / "loom"
    for day in range(5):
        upkeep.back_up(data, folder, 2, NOW + timedelta(days=day))
    assert [copy.stem[8:10] for copy in upkeep.copies(folder)] == ["30", "31", "01"]


def test_copies_a_file_again_that_was_only_half_written(upkeep, data, tmp_path):
    folder = tmp_path / "backups" / "loom"
    upkeep.back_up(data, folder, 7, NOW)
    half = data / "sales" / "orders" / "later.json"
    half.write_text("la")
    upkeep.back_up(data, folder, 7, NOW + timedelta(hours=1))
    change(data, "later")
    upkeep.back_up(data, folder, 7, NOW + timedelta(hours=2))
    assert (folder / "files" / "sales" / "orders" / "later.json").read_text() == "later"


def test_a_backup_that_lacks_a_table_does_not_count(upkeep, data, tmp_path):
    folder = tmp_path / "backups" / "loom"
    (data / "sales" / "orders" / "one.json").unlink()
    with pytest.raises(ValueError, match="orders"):
        upkeep.back_up(data, folder, 7, NOW)
    assert upkeep.copies(folder) == []


def test_leaves_room_on_the_disk(upkeep, data, tmp_path, monkeypatch):
    monkeypatch.setattr(upkeep, "ROOM", 2**62)
    with pytest.raises(OSError, match="nearly full"):
        upkeep.back_up(data, tmp_path / "backups" / "loom", 7, NOW)


def test_a_wrong_restore_changes_nothing_and_a_right_one_can_be_taken_back(upkeep, data, tmp_path):
    folder = tmp_path / "backups" / "loom"
    upkeep.back_up(data, folder, 7, NOW)
    change(data, "two")
    with pytest.raises(FileNotFoundError):
        upkeep.restore(data, folder, "2020-01-01T00-00-00")
    assert current(data) == "two"
    upkeep.restore(data, folder, None)
    assert current(data) == "one"
    (data / "catalog.db.before-restore").replace(data / "catalog.db")
    assert current(data) == "two"


def test_runs_once_a_day_and_catches_up(upkeep):
    ten = NOW.replace(hour=10)
    assert upkeep.is_due(None, NOW)
    assert upkeep.is_due(ten - timedelta(minutes=1), ten)
    assert not upkeep.is_due(ten, ten + timedelta(hours=23))
    assert upkeep.is_due(ten, ten + timedelta(days=3))


def test_a_failed_part_does_not_stop_the_other_and_is_tried_again(
    upkeep, data, tmp_path, monkeypatch, capsys
):
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "catalog.db").write_text("not a database")
    monkeypatch.setattr(upkeep, "PARTS", {"loom": (broken, ""), "knowledge": (data, "")})
    monkeypatch.setattr(upkeep, "tidy", lambda ontology: True)
    assert not upkeep.run(7)
    assert upkeep.last_done() is None
    assert len(upkeep.copies(upkeep.BACKUPS / "knowledge")) == 1
    assert "loom: could not back up" in capsys.readouterr().out


def test_without_backups_it_only_tidies(upkeep, data, monkeypatch):
    tidied = []
    monkeypatch.setattr(upkeep, "PARTS", {"loom": (data, "ontology")})
    monkeypatch.setattr(upkeep, "tidy", lambda ontology: tidied.append(ontology) or True)
    assert upkeep.run(0)
    assert tidied == ["ontology"]
    assert upkeep.last_done()
    assert not (upkeep.BACKUPS / "loom").exists()


def test_drops_a_file_once_no_copy_needs_it(upkeep, data, tmp_path):
    folder = tmp_path / "backups" / "loom"
    kept = folder / "files" / "sales" / "orders"
    upkeep.back_up(data, folder, 2, NOW)
    change(data, "two")
    # As the tidying does.
    (data / "sales" / "orders" / "one.json").unlink()
    upkeep.back_up(data, folder, 2, NOW + timedelta(days=1))
    assert {path.name for path in kept.iterdir()} == {"one.json", "two.json"}
    upkeep.restore(data, folder, "2026-12-28T12-00-00")
    assert current(data) == "one"

    upkeep.restore(data, folder, None)
    (data / "sales" / "orders" / "one.json").unlink()
    upkeep.back_up(data, folder, 2, NOW + timedelta(days=4))
    assert {path.name for path in kept.iterdir()} == {"two.json"}
    assert len(list(folder.glob("*.files"))) == 1
    upkeep.restore(data, folder, None)
    assert current(data) == "two"


def test_drops_nothing_while_a_copy_has_no_list(upkeep, data, tmp_path):
    folder = tmp_path / "backups" / "loom"
    first = upkeep.back_up(data, folder, 2, NOW)
    first.with_suffix(".files").unlink()
    change(data, "two")
    (data / "sales" / "orders" / "one.json").unlink()
    upkeep.back_up(data, folder, 2, NOW + timedelta(days=1))
    upkeep.restore(data, folder, first.stem)
    assert current(data) == "one"
