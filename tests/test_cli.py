from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import (
    local_timestamp,
    make_tiff_with_datetime_original,
    snapshot_tree,
    wrap_jpeg,
    write_photo,
)

from photo_rename import RenameApplyResult, RenameOutcome, build_plan
from photo_rename import cli as cli_module
from photo_rename.cli import main

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "src"


def run_module(*args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONPATH"] = os.pathsep.join(
        part for part in (str(SRC_DIR), env.get("PYTHONPATH", "")) if part
    )
    return subprocess.run(
        [sys.executable, "-m", "photo_rename", *args],
        text=True,
        encoding="utf-8",
        capture_output=True,
        cwd=ROOT,
        env=env,
        check=False,
        stdin=subprocess.DEVNULL,
    )


def test_module_entrypoint_preview_apply_and_rollback(tmp_path):
    root = tmp_path / "photos"
    write_photo(root / "IMG_0001.jpg", b"one", local_timestamp(2026, 12, 30, 9))
    write_photo(root / "IMG_0002.jpg", b"two", local_timestamp(2026, 12, 30, 10))
    before = snapshot_tree(root)

    preview = run_module(str(root), "--event", "家庭聚餐")
    assert preview.returncode == 0
    assert preview.stderr == ""
    assert "改名计划（预览模式，不会改动任何文件）" in preview.stdout
    assert f"目标文件夹：{root.resolve()}" in preview.stdout
    assert "事件关键词：家庭聚餐" in preview.stdout
    assert "命名格式：YYYY-MM-DD_事件_序号.扩展名" in preview.stdout
    assert (
        "  IMG_0001.jpg -> 2026-12-30_家庭聚餐_001.jpg（日期来源：文件修改时间）"
        in preview.stdout
    )
    assert (
        "  IMG_0002.jpg -> 2026-12-30_家庭聚餐_002.jpg（日期来源：文件修改时间）"
        in preview.stdout
    )
    assert "提示：确认无误后加 --apply 执行改名；改名成功后会生成可回滚的改名记录。" in preview.stdout
    assert snapshot_tree(root) == before
    assert not list(root.glob(".photo-rename-log-*.json"))

    applied = run_module(str(root), "--event", "家庭聚餐", "--apply")
    assert applied.returncode == 0
    assert applied.stderr == ""
    assert "改名结果" in applied.stdout
    assert "已重命名（2 个）：" in applied.stdout
    assert "完成：重命名 2 个，无需修改 0 个，跳过 0 个，失败 0 个。" in applied.stdout
    assert "改名记录：" in applied.stdout
    assert "回滚方式：photo-rename --rollback" in applied.stdout
    assert (root / "2026-12-30_家庭聚餐_001.jpg").read_bytes() == b"one"
    assert (root / "2026-12-30_家庭聚餐_002.jpg").read_bytes() == b"two"
    logs = list(root.glob(".photo-rename-log-*.json"))
    assert len(logs) == 1
    log_path = logs[0]

    rollback_preview = run_module("--rollback", str(log_path))
    assert rollback_preview.returncode == 0
    assert rollback_preview.stderr == ""
    assert "回滚计划（预览模式，不会改动任何文件）" in rollback_preview.stdout
    assert "将恢复（2 个）：" in rollback_preview.stdout
    assert "  2026-12-30_家庭聚餐_002.jpg -> IMG_0002.jpg" in rollback_preview.stdout
    assert "  2026-12-30_家庭聚餐_001.jpg -> IMG_0001.jpg" in rollback_preview.stdout
    assert "提示：确认无误后加 --apply 执行回滚。" in rollback_preview.stdout
    assert (root / "2026-12-30_家庭聚餐_001.jpg").exists()

    rollback_applied = run_module("--rollback", str(log_path), "--apply")
    assert rollback_applied.returncode == 0
    assert rollback_applied.stderr == ""
    assert "回滚结果" in rollback_applied.stdout
    assert "已恢复（2 个）：" in rollback_applied.stdout
    assert "完成：恢复 2 个，跳过 0 个，失败 0 个。" in rollback_applied.stdout
    assert (root / "IMG_0001.jpg").read_bytes() == b"one"
    assert (root / "IMG_0002.jpg").read_bytes() == b"two"
    after = {
        key: value
        for key, value in snapshot_tree(root).items()
        if not key.startswith(".")
    }
    assert after == before


def test_preview_with_exif_and_event_sanitization(tmp_path, capsys):
    root = tmp_path / "photos"
    write_photo(
        root / "IMG_EXIF.jpg",
        wrap_jpeg(make_tiff_with_datetime_original("2026:12:28 12:00:00")),
        local_timestamp(2026, 12, 30, 10),
    )
    write_photo(root / "IMG_M.jpg", b"mtime", local_timestamp(2026, 12, 29, 10))
    before = snapshot_tree(root)

    exit_code = main([str(root), "--event", " 家庭 聚餐 "])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.err == ""
    assert "事件关键词：家庭_聚餐" in captured.out
    assert "命名格式：YYYY-MM-DD_事件_序号.扩展名" in captured.out
    assert (
        "  IMG_EXIF.jpg -> 2026-12-28_家庭_聚餐_001.jpg（日期来源：EXIF）"
        in captured.out
    )
    assert (
        "  IMG_M.jpg -> 2026-12-29_家庭_聚餐_001.jpg（日期来源：文件修改时间）"
        in captured.out
    )
    assert snapshot_tree(root) == before


def test_apply_conflict_and_unchanged(tmp_path, capsys):
    root = tmp_path / "photos"
    already = write_photo(
        root / "2026-12-30_001.jpg", b"keep", local_timestamp(2026, 12, 30, 12)
    )
    write_photo(root / "IMG_0001.jpg", b"one", local_timestamp(2026, 12, 30, 8))
    conflict_source = write_photo(
        root / "IMG_0002.jpg", b"two", local_timestamp(2026, 12, 30, 9)
    )
    blocking_dir = root / "2026-12-30_003.jpg"
    blocking_dir.mkdir()

    assert main([str(root)]) == 0
    preview = capsys.readouterr()
    assert preview.err == ""
    assert "将重命名（1 个）：" in preview.out
    assert "  IMG_0001.jpg -> 2026-12-30_002.jpg（日期来源：文件修改时间）" in preview.out
    assert "无需修改（1 个）：" in preview.out
    assert "  2026-12-30_001.jpg" in preview.out
    assert "将跳过（1 个，目标已存在）：" in preview.out
    assert "  IMG_0002.jpg -> 2026-12-30_003.jpg（目标已存在）" in preview.out

    assert main([str(root), "--apply"]) == 0
    applied = capsys.readouterr()
    assert applied.err == ""
    assert "已重命名（1 个）：" in applied.out
    assert "  IMG_0001.jpg -> 2026-12-30_002.jpg" in applied.out
    assert "无需修改（1 个）：" in applied.out
    assert "已跳过（1 个）：" in applied.out
    assert "  IMG_0002.jpg -> 2026-12-30_003.jpg（目标已存在）" in applied.out
    assert "完成：重命名 1 个，无需修改 1 个，跳过 1 个，失败 0 个。" in applied.out
    assert "改名记录：" in applied.out

    assert already.read_bytes() == b"keep"
    assert conflict_source.read_bytes() == b"two"
    assert blocking_dir.is_dir()
    assert (root / "2026-12-30_002.jpg").read_bytes() == b"one"
    logs = list(root.glob(".photo-rename-log-*.json"))
    assert len(logs) == 1
    data = json.loads(logs[0].read_text(encoding="utf-8"))
    assert data["renames"] == [
        {"old": "IMG_0001.jpg", "new": "2026-12-30_002.jpg"}
    ]


def test_apply_nothing_to_rename_creates_no_log(tmp_path, capsys):
    root = tmp_path / "photos"
    write_photo(
        root / "2026-12-30_001.jpg", b"done", local_timestamp(2026, 12, 30, 9)
    )

    exit_code = main([str(root), "--apply"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.err == ""
    assert "完成：重命名 0 个，无需修改 1 个，跳过 0 个，失败 0 个。" in captured.out
    assert "没有文件被重命名，未生成改名记录。" in captured.out
    assert not list(root.glob(".photo-rename-log-*.json"))


def test_rollback_skips_conflict_and_missing(tmp_path, capsys):
    root = tmp_path / "photos"
    write_photo(root / "IMG_0001.jpg", b"one", local_timestamp(2026, 12, 30, 9))
    write_photo(root / "IMG_0002.jpg", b"two", local_timestamp(2026, 12, 30, 10))
    assert main([str(root), "--apply"]) == 0
    capsys.readouterr()
    log_path = next(root.glob(".photo-rename-log-*.json"))

    conflict_old = write_photo(root / "IMG_0001.jpg", b"new-file")
    (root / "2026-12-30_002.jpg").unlink()

    exit_code = main(["--rollback", str(log_path), "--apply"])
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.err == ""
    assert "已跳过（2 个）：" in captured.out
    assert "  2026-12-30_001.jpg -> IMG_0001.jpg（原文件名已存在）" in captured.out
    assert "  2026-12-30_002.jpg -> IMG_0002.jpg（当前文件不存在）" in captured.out
    assert "完成：恢复 0 个，跳过 2 个，失败 0 个。" in captured.out
    assert conflict_old.read_bytes() == b"new-file"
    assert (root / "2026-12-30_001.jpg").read_bytes() == b"one"
    assert not (root / "IMG_0002.jpg").exists()


def test_invalid_arguments(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc_info:
        main([])
    assert exc_info.value.code == 2
    assert "请提供要改名的照片文件夹" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_info:
        main([str(tmp_path), "--rollback", "x.json"])
    assert exc_info.value.code == 2
    assert "不要再传文件夹路径" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_info:
        main(["--rollback", "x.json", "--event", "聚餐"])
    assert exc_info.value.code == 2
    assert "--rollback 不能和 --event 一起使用" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_info:
        main([str(tmp_path), "--event", "///"])
    assert exc_info.value.code == 2
    assert "事件关键词不能为空" in capsys.readouterr().err


def test_missing_folder_and_path_not_folder(tmp_path, capsys):
    assert main([str(tmp_path / "missing")]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "文件夹不存在" in captured.err

    file_path = write_photo(tmp_path / "photo.jpg", b"x")
    assert main([str(file_path)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "路径不是文件夹" in captured.err


def test_rollback_errors(tmp_path, capsys):
    assert main(["--rollback", str(tmp_path / "missing.json")]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "找不到改名记录" in captured.err

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("not json", encoding="utf-8")
    assert main(["--rollback", str(bad_json)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "无法读取改名记录" in captured.err
    assert "不是有效的 JSON" in captured.err

    bad_version = tmp_path / "version.json"
    bad_version.write_text(
        json.dumps({"version": 2, "folder": str(tmp_path), "renames": []}),
        encoding="utf-8",
    )
    assert main(["--rollback", str(bad_version)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "格式不受支持" in captured.err

    missing_folder_log = tmp_path / "gone.json"
    missing_folder_log.write_text(
        json.dumps(
            {"version": 1, "folder": str(tmp_path / "gone"), "renames": []}
        ),
        encoding="utf-8",
    )
    assert main(["--rollback", str(missing_folder_log)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "改名记录中的文件夹不存在" in captured.err


def test_apply_returns_1_when_rename_fails(tmp_path, monkeypatch, capsys):
    root = tmp_path / "photos"
    write_photo(root / "IMG_1.jpg", b"one", local_timestamp(2026, 12, 30, 9))
    plan = build_plan(root)
    failed = RenameOutcome(plan.moves[0], "failed", "磁盘错误")
    monkeypatch.setattr(
        cli_module,
        "apply_plan",
        lambda _plan: RenameApplyResult(outcomes=(failed,)),
    )

    exit_code = main([str(root), "--apply"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "失败（1 个）：" in captured.out
    assert "（磁盘错误）" in captured.out
    assert "完成：重命名 0 个，无需修改 0 个，跳过 0 个，失败 1 个。" in captured.out


def test_apply_returns_1_when_log_write_fails(tmp_path, monkeypatch, capsys):
    root = tmp_path / "photos"
    write_photo(root / "IMG_1.jpg", b"one", local_timestamp(2026, 12, 30, 9))
    plan = build_plan(root)
    renamed = RenameOutcome(plan.moves[0], "renamed")
    monkeypatch.setattr(
        cli_module,
        "apply_plan",
        lambda _plan: RenameApplyResult(
            outcomes=(renamed,),
            log_path=None,
            log_error="文件已重命名，但写入改名记录失败：Permission denied",
        ),
    )

    exit_code = main([str(root), "--apply"])
    captured = capsys.readouterr()

    assert exit_code == 1
    assert "写入改名记录失败" in captured.err
    assert "改名记录：写入失败（见错误提示）。" in captured.out


def test_help(capsys):
    with pytest.raises(SystemExit) as exc_info:
        main(["--help"])

    captured = capsys.readouterr()
    assert exc_info.value.code == 0
    assert "usage: photo-rename" in captured.out
    assert "--event" in captured.out
    assert "--rollback" in captured.out
    assert "--apply" in captured.out
    assert "默认只预览" in captured.out
