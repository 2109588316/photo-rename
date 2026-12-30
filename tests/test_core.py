from __future__ import annotations

import errno
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from helpers import (
    local_timestamp,
    make_tiff_with_datetime_original,
    snapshot_tree,
    wrap_jpeg,
    write_photo,
)

from photo_rename import (
    DATE_SOURCE_EXIF,
    DATE_SOURCE_MTIME,
    RenameRecord,
    apply_plan,
    apply_rollback,
    build_plan,
    build_rollback_plan,
    is_photo_file,
    load_rename_log,
    sanitize_event,
    write_rename_log,
)
from photo_rename import core as core_module


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("IMG_0001.JPG", True),
        ("photo.jpeg", True),
        ("x.heic", True),
        ("x.PNG", True),
        ("x.webp", True),
        ("x.tiff", True),
        ("notes.txt", False),
        ("archive.jpg.zip", False),
        ("README", False),
    ],
)
def test_is_photo_file(filename, expected):
    assert is_photo_file(filename) is expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("家庭聚餐", "家庭聚餐"),
        (" 家庭 聚餐 ", "家庭_聚餐"),
        ("旅行/海边:2026", "旅行_海边_2026"),
        ("a__b", "a_b"),
        ("家庭／聚餐", "家庭_聚餐"),
    ],
)
def test_sanitize_event(raw, expected):
    assert sanitize_event(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "///", "  ..__  ", "／：＊"])
def test_sanitize_event_rejects_empty_result(raw):
    with pytest.raises(ValueError):
        sanitize_event(raw)


def test_build_plan_uses_mtime_and_orders_by_time_per_date(tmp_path):
    root = tmp_path / "photos"
    write_photo(root / "IMG_0002.jpg", b"two", local_timestamp(2026, 12, 30, 11))
    write_photo(root / "IMG_0001.JPG", b"one", local_timestamp(2026, 12, 30, 9))
    write_photo(root / "IMG_0100.jpg", b"hundred", local_timestamp(2026, 12, 29, 8))
    write_photo(root / "notes.txt", b"notes", local_timestamp(2026, 12, 29, 8))
    write_photo(root / ".hidden.jpg", b"hidden", local_timestamp(2026, 12, 29, 8))
    write_photo(root / "empty.jpg", b"", local_timestamp(2026, 12, 29, 8))
    write_photo(root / "sub" / "IMG_9999.jpg", b"nested", local_timestamp(2026, 12, 29, 8))
    before = snapshot_tree(root)

    plan = build_plan(root, event="家庭聚餐")

    assert plan.root == root.resolve()
    assert plan.event == "家庭聚餐"
    assert plan.errors == ()
    assert plan.unchanged == ()
    assert plan.conflicts == ()
    assert [move.source.name for move in plan.planned] == [
        "IMG_0100.jpg",
        "IMG_0001.JPG",
        "IMG_0002.jpg",
    ]
    assert {move.source.name: move.target.name for move in plan.planned} == {
        "IMG_0100.jpg": "2026-12-29_家庭聚餐_001.jpg",
        "IMG_0001.JPG": "2026-12-30_家庭聚餐_001.jpg",
        "IMG_0002.jpg": "2026-12-30_家庭聚餐_002.jpg",
    }
    assert all(move.date_source == DATE_SOURCE_MTIME for move in plan.planned)
    assert snapshot_tree(root) == before
    assert not list(root.glob(".photo-rename-log-*.json"))


def test_build_plan_prefers_exif_and_sorts_with_mtime(tmp_path):
    root = tmp_path / "photos"
    write_photo(
        root / "exif_photo.jpg",
        wrap_jpeg(make_tiff_with_datetime_original("2026:12:28 12:00:00")),
        local_timestamp(2026, 12, 30, 10),
    )
    write_photo(root / "IMG_1.jpg", b"mtime-photo", local_timestamp(2026, 12, 28, 15))

    plan = build_plan(root, event="旅行")

    assert [move.source.name for move in plan.planned] == ["exif_photo.jpg", "IMG_1.jpg"]
    by_source = {move.source.name: move for move in plan.moves}
    assert by_source["exif_photo.jpg"].target.name == "2026-12-28_旅行_001.jpg"
    assert by_source["exif_photo.jpg"].date_source == DATE_SOURCE_EXIF
    assert by_source["IMG_1.jpg"].target.name == "2026-12-28_旅行_002.jpg"
    assert by_source["IMG_1.jpg"].date_source == DATE_SOURCE_MTIME


def test_build_plan_without_event_and_lowercases_extension(tmp_path):
    root = tmp_path / "photos"
    write_photo(root / "IMG_1.JPG", b"one", local_timestamp(2026, 12, 30, 9))

    plan = build_plan(root)

    assert plan.event is None
    assert len(plan.planned) == 1
    assert plan.planned[0].target.name == "2026-12-30_001.jpg"


def test_build_plan_reserves_already_named_and_skips_conflicts(tmp_path):
    root = tmp_path / "photos"
    already = write_photo(
        root / "2026-12-30_001.jpg", b"already", local_timestamp(2026, 12, 30, 12)
    )
    write_photo(root / "IMG_0001.jpg", b"one", local_timestamp(2026, 12, 30, 8))
    conflict_source = write_photo(
        root / "IMG_0002.jpg", b"two", local_timestamp(2026, 12, 30, 9)
    )
    write_photo(root / "IMG_0003.jpg", b"three", local_timestamp(2026, 12, 30, 10))
    blocking_dir = root / "2026-12-30_003.jpg"
    blocking_dir.mkdir()

    plan = build_plan(root)

    assert [move.source.name for move in plan.unchanged] == ["2026-12-30_001.jpg"]
    assert {move.source.name: move.target.name for move in plan.planned} == {
        "IMG_0001.jpg": "2026-12-30_002.jpg",
        "IMG_0003.jpg": "2026-12-30_004.jpg",
    }
    assert [
        (move.source.name, move.target.name, move.status, move.reason)
        for move in plan.conflicts
    ] == [("IMG_0002.jpg", "2026-12-30_003.jpg", "conflict", "目标已存在")]

    result = apply_plan(plan)

    assert [outcome.move.source.name for outcome in result.renamed] == [
        "IMG_0001.jpg",
        "IMG_0003.jpg",
    ]
    assert [outcome.move.source.name for outcome in result.unchanged] == [
        "2026-12-30_001.jpg"
    ]
    assert [outcome.move.source.name for outcome in result.skipped] == ["IMG_0002.jpg"]
    assert result.failed == ()
    assert result.log_path is not None
    assert result.log_path.exists()

    assert already.read_bytes() == b"already"
    assert conflict_source.read_bytes() == b"two"
    assert blocking_dir.is_dir()
    assert (root / "2026-12-30_002.jpg").read_bytes() == b"one"
    assert (root / "2026-12-30_004.jpg").read_bytes() == b"three"
    assert not (root / "IMG_0001.jpg").exists()
    assert not (root / "IMG_0003.jpg").exists()

    log = load_rename_log(result.log_path)
    assert [(record.old.name, record.new.name) for record in log.renames] == [
        ("IMG_0001.jpg", "2026-12-30_002.jpg"),
        ("IMG_0003.jpg", "2026-12-30_004.jpg"),
    ]


def test_apply_skips_conflict_created_after_plan(tmp_path):
    root = tmp_path / "photos"
    source = write_photo(root / "IMG_1.jpg", b"source", local_timestamp(2026, 12, 30, 9))
    plan = build_plan(root)
    target = write_photo(
        root / "2026-12-30_001.jpg", b"existing", local_timestamp(2026, 12, 30, 8)
    )

    result = apply_plan(plan)

    assert result.renamed == ()
    assert len(result.skipped) == 1
    assert result.skipped[0].reason == "目标已存在"
    assert result.log_path is None
    assert source.read_bytes() == b"source"
    assert target.read_bytes() == b"existing"


def test_apply_reports_log_write_failure(tmp_path, monkeypatch):
    root = tmp_path / "photos"
    source = write_photo(root / "IMG_1.jpg", b"one", local_timestamp(2026, 12, 30, 9))
    plan = build_plan(root)

    def fail_write_log(*args, **kwargs):
        raise PermissionError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(core_module, "write_rename_log", fail_write_log)

    result = apply_plan(plan)

    assert len(result.renamed) == 1
    assert result.log_path is None
    assert result.log_error is not None
    assert "写入改名记录失败" in result.log_error
    assert (root / "2026-12-30_001.jpg").read_bytes() == b"one"
    assert not source.exists()


def test_apply_creates_log_and_rollback_restores(tmp_path):
    root = tmp_path / "photos"
    write_photo(root / "IMG_0001.jpg", b"one", local_timestamp(2026, 12, 30, 9))
    write_photo(root / "IMG_0002.jpg", b"two", local_timestamp(2026, 12, 30, 10))

    plan = build_plan(root, event="聚餐")
    result = apply_plan(plan)

    assert result.log_path is not None
    assert (root / "2026-12-30_聚餐_001.jpg").read_bytes() == b"one"
    assert (root / "2026-12-30_聚餐_002.jpg").read_bytes() == b"two"
    assert not (root / "IMG_0001.jpg").exists()

    log = load_rename_log(result.log_path)
    assert log.folder == root.resolve()
    assert log.created_at
    assert [(record.old.name, record.new.name) for record in log.renames] == [
        ("IMG_0001.jpg", "2026-12-30_聚餐_001.jpg"),
        ("IMG_0002.jpg", "2026-12-30_聚餐_002.jpg"),
    ]

    rollback_plan = build_rollback_plan(result.log_path)
    assert [move.status for move in rollback_plan.moves] == ["rollback", "rollback"]
    assert [move.source.name for move in rollback_plan.moves] == [
        "2026-12-30_聚餐_002.jpg",
        "2026-12-30_聚餐_001.jpg",
    ]

    before_rollback = snapshot_tree(root)
    assert snapshot_tree(root) == before_rollback

    rollback_result = apply_rollback(rollback_plan)
    assert len(rollback_result.restored) == 2
    assert rollback_result.skipped == ()
    assert rollback_result.failed == ()
    assert (root / "IMG_0001.jpg").read_bytes() == b"one"
    assert (root / "IMG_0002.jpg").read_bytes() == b"two"
    assert not (root / "2026-12-30_聚餐_001.jpg").exists()
    assert result.log_path.exists()


def test_rollback_skips_conflict_and_missing(tmp_path):
    root = tmp_path / "photos"
    write_photo(root / "IMG_0001.jpg", b"one", local_timestamp(2026, 12, 30, 9))
    write_photo(root / "IMG_0002.jpg", b"two", local_timestamp(2026, 12, 30, 10))
    result = apply_plan(build_plan(root))
    assert result.log_path is not None

    conflict_old = write_photo(root / "IMG_0001.jpg", b"new-file")
    (root / "2026-12-30_002.jpg").unlink()

    rollback_plan = build_rollback_plan(result.log_path)
    statuses = {move.source.name: (move.status, move.reason) for move in rollback_plan.moves}
    assert statuses == {
        "2026-12-30_001.jpg": ("conflict", "原文件名已存在"),
        "2026-12-30_002.jpg": ("missing", "当前文件不存在"),
    }

    rollback_result = apply_rollback(rollback_plan)
    assert rollback_result.restored == ()
    assert len(rollback_result.skipped) == 2
    assert conflict_old.read_bytes() == b"new-file"
    assert (root / "2026-12-30_001.jpg").read_bytes() == b"one"
    assert not (root / "IMG_0002.jpg").exists()


def test_apply_with_no_renames_does_not_create_log(tmp_path):
    root = tmp_path / "photos"
    write_photo(
        root / "2026-12-30_001.jpg", b"done", local_timestamp(2026, 12, 30, 9)
    )

    plan = build_plan(root)
    assert [move.source.name for move in plan.unchanged] == ["2026-12-30_001.jpg"]

    result = apply_plan(plan)

    assert result.renamed == ()
    assert len(result.unchanged) == 1
    assert result.log_path is None
    assert result.log_error is None
    assert not list(root.glob(".photo-rename-log-*.json"))


def test_write_rename_log_avoids_overwriting_existing_log(tmp_path):
    root = tmp_path / "photos"
    root.mkdir()
    record = RenameRecord(Path("IMG_1.jpg"), Path("2026-12-30_001.jpg"))
    moment = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)

    first = write_rename_log(root, [record], now=moment)
    second = write_rename_log(root, [record], now=moment)

    assert first != second
    assert first.name == ".photo-rename-log-20261230-120000.json"
    assert second.name == ".photo-rename-log-20261230-120000-2.json"
    data = json.loads(first.read_text(encoding="utf-8"))
    assert data["version"] == 1
    assert data["folder"] == str(root)
    assert data["renames"] == [{"old": "IMG_1.jpg", "new": "2026-12-30_001.jpg"}]


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        json.dumps({"version": 2, "folder": "/tmp", "renames": []}),
        json.dumps({"version": 1, "folder": "/tmp", "renames": [{"old": "../x.jpg", "new": "a.jpg"}]}),
        json.dumps({"version": 1, "folder": "/tmp", "renames": [{"old": "a.jpg"}]}),
        json.dumps({"version": 1, "folder": "/tmp", "renames": "bad"}),
        json.dumps({"version": 1, "renames": []}),
    ],
)
def test_load_rename_log_rejects_invalid_records(tmp_path, payload):
    path = tmp_path / "log.json"
    path.write_text(payload, encoding="utf-8")

    with pytest.raises(ValueError):
        load_rename_log(path)


def test_build_rollback_plan_missing_log_or_folder(tmp_path):
    with pytest.raises(FileNotFoundError):
        build_rollback_plan(tmp_path / "missing.json")

    log_path = tmp_path / "log.json"
    log_path.write_text(
        json.dumps({"version": 1, "folder": str(tmp_path / "gone"), "renames": []}),
        encoding="utf-8",
    )
    with pytest.raises(FileNotFoundError):
        build_rollback_plan(log_path)


def test_build_plan_rejects_invalid_folder_and_event(tmp_path):
    with pytest.raises(FileNotFoundError):
        build_plan(tmp_path / "missing")

    file_path = write_photo(tmp_path / "photo.jpg", b"x")
    with pytest.raises(NotADirectoryError):
        build_plan(file_path)

    root = tmp_path / "photos"
    root.mkdir()
    with pytest.raises(ValueError):
        build_plan(root, event="///")


def test_build_plan_skips_symlinks(tmp_path):
    root = tmp_path / "photos"
    real_photo = write_photo(root / "real.jpg", b"real")
    link = root / "link.jpg"
    try:
        link.symlink_to(real_photo)
    except (OSError, NotImplementedError):
        pytest.skip("当前系统不支持创建符号链接")

    plan = build_plan(root)

    assert [move.source.name for move in plan.planned] == ["real.jpg"]
