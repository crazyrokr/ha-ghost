"""MySQL boot, revert to SQLite, and loud failure on incomplete options.

The add-on publishes the database settings into the s6 container
environment on every boot, so a mysql boot must migrate the schema in
MySQL (and skip SQLite entirely), a revert must leave no stale mysql
connection variables behind, and a half-configured mysql option set
must stop the container with a message naming the missing options.
"""

import harness
import pytest


def mysql_options(mysql, db_name):
    return harness.default_options() | {
        "db_type": "mysql",
        "db_host": mysql.host,
        "db_user": "root",
        "db_password": "e2e-root",
        "db_name": db_name,
    }


def test_mysql_boot_migrates_and_skips_sqlite(start_addon, mysql):
    # Given a fresh volume and a fresh mysql schema
    # When the container finishes first boot
    # Then the blog serves 200, Ghost's tables exist in mysql,
    # and no SQLite file was created in the volume
    mysql.create_database("e2e_boot")
    addon = start_addon(options=mysql_options(mysql, "e2e_boot"))
    assert addon.get(harness.GHOST_PORT, "/").status == 200
    assert mysql.count_tables("e2e_boot") >= 50  # sanity bound that migrations ran
    # (ADR records 102 tables on Ghost 6, but the named-table check does the real work)
    assert mysql.count_named_tables("e2e_boot", ["posts", "users", "settings", "migrations"]) == 4
    assert not (addon.volume / "ghost" / "content" / "data" / "ghost.db").exists()


def test_reverting_to_sqlite_clears_stale_database_vars(start_addon, mysql):
    # Given a container that booted on its own fresh mysql schema
    # When the options revert to sqlite and the container restarts
    # Then the blog serves 200 on a fresh SQLite file (fresh migrations:
    # allow the 120 s deadline)
    # And the published environment holds no mysql connection variables
    mysql.create_database("e2e_revert")
    addon = start_addon(options=mysql_options(mysql, "e2e_revert"))
    addon.set_options(harness.default_options())
    addon.restart(deadline_s=120)
    assert addon.get(harness.GHOST_PORT, "/").status == 200
    assert (addon.volume / "ghost" / "content" / "data" / "ghost.db").is_file()
    env_listing = addon.exec(["ls", "/run/s6/container_environment"]).stdout.split()
    assert "database__client" in env_listing
    assert addon.exec(
        ["cat", "/run/s6/container_environment/database__client"]).stdout.strip() == "sqlite3"
    for leftover in ("host", "port", "user", "password", "database"):
        assert f"database__connection__{leftover}" not in env_listing


# parametrized over case ids only: parametrize arguments are evaluated at
# import time, so calling default_options() in the decorator would read
# ghost/config.yaml during plain `pytest tests` collection — a collection
# error would break the invisible-without-the-gate constraint
@pytest.mark.parametrize("case", ["missing-keys", "empty-strings"])
def test_incomplete_mysql_options_fail_loudly(start_addon, case):
    # Given db_type mysql without the required host/user/name
    # (absent entirely — bashio reports the literal "null" — or empty strings)
    # When the container boots
    # Then it exits non-zero and names the missing options
    options = {"db_type": "mysql"} if case == "missing-keys" \
        else harness.default_options() | {"db_type": "mysql"}
    addon = start_addon(options=options, wait=False)
    assert addon.wait_stopped(60)
    assert addon.exit_code() != 0
    assert "must all be set" in addon.logs()
    assert "db_host" in addon.logs()
