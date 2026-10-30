"""Phase 1: the migration runner applies each file once and refuses edited history."""

import shutil

import pytest

from migrate import MIGRATIONS_DIR, MigrationError, load_migrations, migrate


def test_all_migrations_recorded(pg):
    recorded = {r[0] for r in pg.execute("SELECT name FROM public.schema_migrations")}
    assert recorded == {m.name for m in load_migrations()}


def test_running_again_does_nothing(pg_db):
    assert migrate(pg_db, verbose=False) == []


def test_edited_migration_is_refused(pg_db, tmp_path):
    shutil.copytree(MIGRATIONS_DIR, tmp_path, dirs_exist_ok=True)
    first = sorted(tmp_path.glob("0*.sql"))[0]
    first.write_text(first.read_text() + "\n-- sneaky edit\n")
    with pytest.raises(MigrationError, match="content has changed"):
        migrate(pg_db, directory=tmp_path, verbose=False)


def test_bad_file_name_is_refused(tmp_path):
    (tmp_path / "add_stuff.sql").write_text("SELECT 1;")
    with pytest.raises(MigrationError, match="Unrecognised"):
        load_migrations(tmp_path)
