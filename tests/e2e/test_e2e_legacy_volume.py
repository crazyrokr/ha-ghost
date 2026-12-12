"""In-place migration of a legacy in-volume app layout (Given-When-Then).

Earlier add-on versions kept the Ghost installation inside the blog
volume (versions/ tree plus a .ghost-cli marker) and wrote an add-on
generated database section into config.production.json. The current
add-on must migrate such a volume in place: drop the legacy app files
and the database section, and leave the user's uploaded files and
database rows untouched.
"""

import json
import os
import sqlite3
import tempfile
from pathlib import Path

import harness
import pytest


@pytest.fixture(scope="module")
def legacy_volume(request, ghost_image, e2e_network):
    # Given a container that completed a real first boot on a fresh volume
    # (launched through harness.launch so a failed boot still has a finalizer;
    # launch does not remove a caller-supplied volume — the fixture owns it)
    volume = Path(tempfile.mkdtemp())
    # 99-ghost chowns the /config mount point to the container's ghost user
    # (uid 1000); mkdtemp's 0o700 would then lock out any host user with a
    # different uid (CI runners run as uid 1001), so keep it traversable.
    volume.chmod(0o755)
    request.addfinalizer(lambda: harness.remove_tree(volume))
    first = harness.launch(ghost_image, e2e_network, harness.default_options(),
                           addfinalizer=request.addfinalizer, volume=volume)
    first.graceful_stop()  # a real add-on stop: Ghost closes the SQLite journal
    # When the volume is reclaimed to the host user and overlaid with the
    # legacy layout plus user-data sentinels
    blog = volume / "ghost"
    owner = (blog.stat().st_uid, blog.stat().st_gid)  # the container's ghost user
    harness.reclaim(volume)
    (blog / "versions" / "5.0.0").mkdir(parents=True)
    (blog / ".ghost-cli").write_text('{"dir": "/config/ghost"}')
    config_path = blog / "config.production.json"
    config = json.loads(config_path.read_text())
    config["database"] = {"client": "sqlite3",
                          "connection": {"filename": "/config/ghost/content/data/ghost.db"}}
    config_path.write_text(json.dumps(config))
    (blog / "content" / "images" / "e2e-sentinel.txt").write_text("user upload\n")
    db = sqlite3.connect(blog / "content" / "data" / "ghost.db")
    db.execute("CREATE TABLE e2e_sentinel(x)")
    db.execute("INSERT INTO e2e_sentinel VALUES (42)")
    db.commit()
    db.close()
    # restore container ownership: a real legacy volume is container-owned,
    # and the migration boot must face that (reclaim would be a no-op here —
    # it chowns to the host uid, which is what we are leaving)
    harness.chown(volume, *owner)
    yield volume


def test_legacy_volume_is_migrated_in_place(start_addon, legacy_volume):
    # Given a volume carrying an earlier add-on version's in-volume app tree,
    # .ghost-cli marker and a config with the add-on-generated database
    # section, plus user data (an uploaded file and a database row)
    # When the container boots on it
    # Then the legacy app files are gone, the database section is dropped,
    # the user's file and database row survive untouched, and the blog serves 200
    # (all container-owned content read through the container: read_file)
    addon = start_addon(volume=legacy_volume)
    assert addon.get(harness.GHOST_PORT, "/").status == 200
    assert not (addon.volume / "ghost" / "versions").exists()
    assert not (addon.volume / "ghost" / ".ghost-cli").exists()
    config = json.loads(addon.read_file("/config/ghost/config.production.json"))
    assert "database" not in config
    assert addon.read_file("/config/ghost/content/images/e2e-sentinel.txt") == b"user upload\n"
    # the db is copied out and opened locally: host-side sqlite3 on the live
    # file would need host read permission and WAL sidecars
    fd, tmp = tempfile.mkstemp()
    os.close(fd)
    Path(tmp).write_bytes(addon.read_file("/config/ghost/content/data/ghost.db"))
    db = sqlite3.connect(tmp)
    assert db.execute("SELECT x FROM e2e_sentinel").fetchone()[0] == 42
    db.close()
    os.unlink(tmp)
