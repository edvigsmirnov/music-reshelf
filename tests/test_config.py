from music_reshelf.config import move_legacy_home


def make_legacy_home(user_home):
    legacy = user_home / ".ytmo"
    (legacy / "backups").mkdir(parents=True)
    (legacy / "browser.json").write_text('{"cookie": "x"}', encoding="utf-8")
    (legacy / "cache.db").write_bytes(b"sqlite bytes")
    (legacy / "backups" / "ytmo-backup-20261216-100000.json").write_text("{}", encoding="utf-8")
    return legacy


def test_move_legacy_home_with_only_old_folder_moves_all_files(tmp_path):
    make_legacy_home(tmp_path)

    outcome = move_legacy_home(tmp_path)

    assert outcome == "moved"
    assert not (tmp_path / ".ytmo").exists()
    home = tmp_path / ".music-reshelf"
    assert (home / "browser.json").read_text(encoding="utf-8") == '{"cookie": "x"}'
    assert (home / "cache.db").read_bytes() == b"sqlite bytes"
    assert (home / "backups" / "ytmo-backup-20261216-100000.json").read_text(encoding="utf-8") == "{}"


def test_move_legacy_home_with_both_folders_leaves_both_untouched(tmp_path):
    make_legacy_home(tmp_path)
    home = tmp_path / ".music-reshelf"
    home.mkdir()
    (home / "cache.db").write_bytes(b"newer")

    outcome = move_legacy_home(tmp_path)

    assert outcome == "kept"
    assert (home / "cache.db").read_bytes() == b"newer"
    assert not (home / "browser.json").exists()
    assert (tmp_path / ".ytmo" / "cache.db").read_bytes() == b"sqlite bytes"


def test_move_legacy_home_without_old_folder_creates_nothing(tmp_path):
    outcome = move_legacy_home(tmp_path)

    assert outcome == "none"
    assert list(tmp_path.iterdir()) == []
