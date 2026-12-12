"""Option changes applied through the s6 container environment (Given-When-Then).

The add-on options reach Ghost through variables published into
/run/s6/container_environment on every boot, so changing an option and
restarting must take effect without touching the config file — and
clearing one must leave no stale variable behind.
"""

import harness

# Ghost 6 with the url option unset self-fetches its default favicon
# (http://localhost:2368/favicon.ico) while rendering the front page; the
# self-fetch fails inside the container and logs this ERROR while still
# serving 200. Known Ghost behavior, not an add-on regression.
_FAVICON_SELF_FETCH = "URL empty or invalid"


def test_restart_boots_fast_without_errors(start_addon):
    # Given a booted container
    # When it restarts (no migration on this path)
    # Then it serves 200 within the default restart deadline
    # (the no-ERROR assertion covers the container's whole lifetime,
    # first boot included — a stronger claim than restart-only)
    addon = start_addon()
    addon.restart()
    assert addon.get(harness.GHOST_PORT, "/").status == 200
    errors = [line for line in harness.console_error_lines(addon.logs())
              if _FAVICON_SELF_FETCH not in line]
    assert not errors


def test_url_option_applies_and_clears_on_restart(start_addon):
    # Given a booted container
    # When the url option is set and the container restarts
    # Then the blog references the configured origin
    # And when the option is cleared and it restarts again
    # Then the origin reference is gone (no stale 'url' variable)
    addon = start_addon()
    addon.set_options(harness.default_options() | {"url": "http://blog.test:2368/"})
    addon.restart()
    assert b"blog.test" in addon.get(harness.GHOST_PORT, "/").body
    addon.set_options(harness.default_options() | {"url": ""})
    addon.restart()
    assert b"blog.test" not in addon.get(harness.GHOST_PORT, "/").body


def test_log_console_off_keeps_files_but_not_console(start_addon):
    # Given a container booted with log_console false
    # When the console and the volume are read
    # Then the console carries no application INFO lines, but the main log
    # file exists AND carries INFO lines (silence from a broken logger must
    # not pass). Ghost writes ghost.log plus ghost.error.log /
    # ghost.http.log siblings; the error log has no INFO by design, so
    # exclude it. Console levels count Ghost's own lines only; the file
    # transport writes bunyan JSON.
    addon = start_addon(options=harness.default_options() | {"log_console": False})
    assert 30 not in harness.console_levels(addon.logs())
    names = [p.name for p in (addon.volume / "ghost" / "content" / "logs").glob("*.log")
             if not p.name.endswith(".error.log")]
    assert names
    assert any(30 in harness.file_levels(
        addon.read_file(f"/config/ghost/content/logs/{n}").decode()) for n in names)


def test_empty_options_json_boots_on_defaults(start_addon):
    # Given options.json is an empty object (bashio reports every option as "null")
    # When the container boots
    # Then it runs on SQLite with console logging
    addon = start_addon(options={})
    assert addon.get(harness.GHOST_PORT, "/").status == 200
    assert (addon.volume / "ghost" / "content" / "data" / "ghost.db").is_file()
    assert 30 in harness.console_levels(addon.logs())
