import io
import os
import tarfile
import zipfile

import pytest

from avoriontui import config, galaxy, rcon, server_ini, service, system, users


@pytest.fixture(autouse=True)
def _account(monkeypatch):
    monkeypatch.setattr(users, "get_service_account",
                        lambda n: users.ServiceAccount(n, os.getuid(), os.getgid()))
    monkeypatch.setattr(service, "is_active", lambda s: False)


def make_galaxy(settings, name="g1", files=None):
    root = settings.galaxies_dir / name
    root.mkdir(parents=True, exist_ok=True)
    (root / "server.ini").write_text("Seed=s1\nrconPassword=pw\n")
    (root / "sectors").mkdir(exist_ok=True)
    for rel, data in (files or {"sectors/1_2.bin": b"x" * 100}).items():
        (root / rel).write_bytes(data)
    return root


def tar_bytes(entries):
    """entries: list of (name, data|None for dir, tarinfo type override)"""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data, kind in entries:
            info = tarfile.TarInfo(name)
            if kind == "dir":
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            elif kind == "symlink":
                info.type, info.linkname = tarfile.SYMTYPE, "/etc/passwd"
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


GOOD = [("g2", None, "dir"), ("g2/server.ini", b"Seed=s2\n", "file"), ("g2/sectors/a.bin", b"1234", "file")]


def test_validate_and_list(settings):
    for bad in ("", "a/b", "..", "a b", "x" * 65):
        with pytest.raises(ValueError):
            galaxy.validate_name(bad)
    make_galaxy(settings, "avorion_galaxy")
    make_galaxy(settings, "other")
    (settings.galaxies_dir / ".import-x").mkdir()
    (settings.galaxies_dir / "stray.txt").write_text("x")
    infos = galaxy.list_galaxies(settings)
    assert [g.name for g in infos] == ["avorion_galaxy", "other"]
    assert infos[0].active and not infos[1].active and infos[0].seed == "s1" and infos[0].size > 100


def test_create_galaxy(settings):
    path = galaxy.create_galaxy(settings, "new1", seed="hello", difficulty=2)
    ini = (path / "server.ini").read_text()
    assert "rconPassword=" in ini and "Seed=hello" in ini and "Difficulty=2" in ini
    assert rcon.read_password(path)
    with pytest.raises(FileExistsError):
        galaxy.create_galaxy(settings, "new1")
    for kwargs in ({"difficulty": 9}, {"seed": "a\nb"}):
        with pytest.raises(ValueError):
            galaxy.create_galaxy(settings, "new2", **kwargs)
    assert not (settings.galaxies_dir / "new2").exists()


def test_set_active(settings):
    make_galaxy(settings, "other")
    galaxy.set_active(settings, "other")
    assert config.load_settings(config.CONFIG_FILE).active_galaxy == "other"
    with pytest.raises(FileNotFoundError):
        galaxy.set_active(settings, "missing")
    assert settings.active_galaxy == "other"


def test_backup_prunes_per_galaxy_and_saves_running_galaxy(settings, monkeypatch):
    make_galaxy(settings, "avorion_galaxy")
    make_galaxy(settings, "avorion_galaxy-2")                   # name that starts like the other one
    settings.keep_backups = 2
    saved = []
    monkeypatch.setattr(service, "is_active", lambda s: True)
    monkeypatch.setattr(rcon, "save_now", lambda s: saved.append(1))
    monkeypatch.setattr(galaxy.time, "sleep", lambda s: None)
    stamps = iter(f"20261201-0000{n:02d}" for n in range(10))
    monkeypatch.setattr(galaxy.time, "strftime", lambda fmt: next(stamps))
    made = [galaxy.backup(settings, "avorion_galaxy") for _ in range(3)]
    galaxy.backup(settings, "avorion_galaxy-2")
    left = galaxy.list_backups(settings, "avorion_galaxy")
    assert len(left) == 2 and made[0] not in left
    assert len(galaxy.list_backups(settings, "avorion_galaxy-2")) == 1
    assert len(saved) == 3                                          # only the active galaxy is saved first
    assert oct(made[-1].stat().st_mode & 0o777) == "0o600"
    with tarfile.open(made[-1]) as tar:
        assert {m.name.split("/")[0] for m in tar.getmembers()} == {"avorion_galaxy"}


def test_check_archive_accepts_tar_and_zip(tmp_path):
    p = tmp_path / "g.tar.gz"
    p.write_bytes(tar_bytes(GOOD))
    assert galaxy.check_archive(p) == "g2"
    z = tmp_path / "g.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("g3/server.ini", "x")
        zf.writestr("g3/players/p.dat", "y")
    assert galaxy.check_archive(z) == "g3"


@pytest.mark.parametrize("entries,msg", [
    ([("../evil/server.ini", b"x", "file")], "unsafe"),
    ([("/abs/server.ini", b"x", "file")], "unsafe"),
    ([("g/server.ini", b"x", "file"), ("h/server.ini", b"x", "file")], "one top-level"),
    ([("server.ini", b"x", "file")], "loose files"),
    ([("g/server.ini", b"x", "file"), ("g/link", b"", "symlink")], "link or device"),
    ([("g/other.txt", b"x", "file")], "no server.ini"),
    ([("bad name/server.ini", b"x", "file")], "valid galaxy name"),
    ([], "empty"),
])
def test_check_archive_rejects(tmp_path, entries, msg):
    p = tmp_path / "bad.tar.gz"
    p.write_bytes(tar_bytes(entries))
    with pytest.raises(ValueError, match=msg):
        galaxy.check_archive(p)


def test_check_archive_size_limit_and_garbage(tmp_path):
    p = tmp_path / "g.tar.gz"
    p.write_bytes(tar_bytes(GOOD))
    with pytest.raises(ValueError, match="too large"):
        galaxy.check_archive(p, max_bytes=5)
    junk = tmp_path / "junk.tar.gz"
    junk.write_bytes(b"not an archive at all")
    with pytest.raises(ValueError):
        galaxy.check_archive(junk)


def test_restore_into_new_and_existing(settings):
    make_galaxy(settings, "g1", {"sectors/a.bin": b"old"})
    b = galaxy.backup(settings, "g1")
    (settings.galaxies_dir / "g1" / "sectors" / "a.bin").write_bytes(b"changed")
    galaxy.restore(settings, b, "copy")                                  # new name
    assert (settings.galaxies_dir / "copy" / "sectors" / "a.bin").read_bytes() == b"old"
    galaxy.restore(settings, b, "g1")                                    # replaces, backing up the current one first
    assert (settings.galaxies_dir / "g1" / "sectors" / "a.bin").read_bytes() == b"old"
    assert len(galaxy.list_backups(settings, "g1")) == 2
    assert not [p for p in settings.galaxies_dir.iterdir() if p.name.startswith(".")]


def test_restore_refusals(settings, monkeypatch, tmp_path):
    make_galaxy(settings, "avorion_galaxy")
    b = galaxy.backup(settings, "avorion_galaxy")
    foreign = tmp_path / "avorion_galaxy-20260101-000000.tar.gz"
    foreign.write_bytes(b.read_bytes())
    with pytest.raises(ValueError, match="not one of"):
        galaxy.restore(settings, foreign, "x")
    monkeypatch.setattr(service, "is_active", lambda s: True)
    with pytest.raises(system.CommandError):
        galaxy.restore(settings, b, "avorion_galaxy")


def test_import_from_home(settings, user):
    (user.home / "up.tar.gz").write_bytes(tar_bytes(GOOD))
    dest = galaxy.import_from_home(settings, user, user.home / "up.tar.gz", "uploaded")
    assert (dest / "sectors" / "a.bin").read_bytes() == b"1234"
    assert oct((dest / "server.ini").stat().st_mode & 0o777) == "0o640"
    with pytest.raises(FileExistsError):
        galaxy.import_from_home(settings, user, user.home / "up.tar.gz", "uploaded")
    assert not [p for p in settings.galaxies_dir.iterdir() if p.name.startswith(".")]
    assert not [p for p in settings.backup_dir.iterdir()]
    (user.home / "bad.tar.gz").write_bytes(tar_bytes([("g/x.txt", b"x", "file")]))
    with pytest.raises(ValueError):
        galaxy.import_from_home(settings, user, user.home / "bad.tar.gz", "bad")
    assert not (settings.galaxies_dir / "bad").exists()


def test_export_to_home_roundtrip(settings, user):
    make_galaxy(settings, "g1")
    out = galaxy.export_to_home(settings, user, "g1")
    assert out.parent == user.home / "avorion-galaxies" and out.name.endswith(".tar.gz")
    assert galaxy.check_archive(out) == "g1"
    assert not [p for p in settings.data_dir.iterdir() if p.name.startswith(".export")]


def test_delete(settings):
    make_galaxy(settings, "avorion_galaxy")
    make_galaxy(settings, "old")
    with pytest.raises(ValueError, match="active"):
        galaxy.delete(settings, "avorion_galaxy")
    kept = galaxy.delete(settings, "old")
    assert kept.exists() and not (settings.galaxies_dir / "old").exists()
    with pytest.raises(FileNotFoundError):
        galaxy.delete(settings, "old")


# --- tar.zst ---------------------------------------------------------------------------------

import shutil  # noqa: E402

needs_zstd = pytest.mark.skipif(shutil.which("zstd") is None, reason="zstd not installed")


@needs_zstd
def test_zst_backup_restore_upload_roundtrip(settings, user):
    settings.backup_format = "tar.zst"
    make_galaxy(settings, "g1", {"sectors/a.bin": b"old"})
    b = galaxy.backup(settings, "g1")
    assert b.name.endswith(".tar.zst") and galaxy.list_backups(settings, "g1") == [b]
    assert galaxy.check_archive(b) == "g1"
    (settings.galaxies_dir / "g1" / "sectors" / "a.bin").write_bytes(b"changed")
    galaxy.restore(settings, b, "copy")
    assert (settings.galaxies_dir / "copy" / "sectors" / "a.bin").read_bytes() == b"old"
    out = galaxy.export_to_home(settings, user, "g1")
    assert out.name.endswith(".tar.zst")
    dest = galaxy.import_from_home(settings, user, out, "uploaded")
    assert (dest / "sectors" / "a.bin").read_bytes() == b"changed"


@needs_zstd
def test_zst_rejects_corrupt_and_bombs(tmp_path):
    bad = tmp_path / "bad.tar.zst"
    bad.write_bytes(b"\x28\xb5\x2f\xfd" + b"garbage" * 10)
    with pytest.raises(ValueError):
        galaxy.check_archive(bad)


def test_zst_needs_the_program(settings, monkeypatch):
    make_galaxy(settings, "g1")
    settings.backup_format = "tar.zst"
    monkeypatch.setattr(galaxy.shutil, "which", lambda n: None)
    with pytest.raises(system.CommandError, match="zstd"):
        galaxy.backup(settings, "g1")
    assert not [p for p in settings.backup_dir.iterdir() if p.name.endswith(".part")]


def test_empty_seed_is_drawn_at_random(settings):
    seeds = set()
    for name in ("r1", "r2", "r3"):
        path = galaxy.create_galaxy(settings, name)
        seed = server_ini.get(server_ini.load(path / "server.ini"), "seed", "Game")
        assert seed.isdigit() and 1 <= int(seed) < 10**9
        seeds.add(seed)
    assert len(seeds) == 3
