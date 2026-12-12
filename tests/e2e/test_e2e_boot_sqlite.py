"""Fresh-boot scenarios on the built-in SQLite database (Given-When-Then).

One session-scoped boot is shared by all three tests: they assert on the
state a first boot must leave behind, and none of them mutates it.
"""

import harness


def test_fresh_boot_serves_blog_and_admin(booted_addon):
    # Given a fresh volume and default options
    # When the container finishes first boot
    # Then the blog and the admin both answer 200
    assert booted_addon.get(harness.GHOST_PORT, "/").status == 200
    assert booted_addon.get(harness.GHOST_PORT, "/ghost/").status == 200


def test_fresh_boot_creates_sqlite_database_and_seeds_content(booted_addon):
    # Given a fresh volume
    # When the container finishes first boot
    # Then the built-in database file exists, the content tree is seeded
    # from the image, and no legacy app layout is present
    assert (booted_addon.volume / "ghost" / "content" / "data" / "ghost.db").is_file()
    assert (booted_addon.volume / "ghost" / "content" / "settings").is_dir()
    assert (booted_addon.volume / "ghost" / "config.production.json").is_file()
    assert not (booted_addon.volume / "ghost" / "versions").exists()


def test_console_carries_app_log_without_errors(booted_addon):
    # Given a fresh boot with the default log_console option
    # When the boot-time console snapshot is parsed (not the live log:
    # tests in other modules may have added request logs by now)
    # Then it carries INFO and no ERROR lines
    # (this is also the positive control for console_levels parsing)
    assert 30 in harness.console_levels(booted_addon.boot_log)
    # Ghost 6 with the url option unset fetches its own default favicon
    # (http://localhost:2368/favicon.ico) while rendering the front page;
    # the self-fetch fails inside the container and logs this ERROR while
    # still serving 200. Known Ghost behavior, not an add-on regression.
    errors = [line for line in harness.console_error_lines(booted_addon.boot_log)
              if "URL empty or invalid" not in line]
    assert not errors
