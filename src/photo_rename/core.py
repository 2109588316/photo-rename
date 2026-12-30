"""照片批量改名的核心逻辑：生成计划、安全改名、记录与回滚。"""

from __future__ import annotations

import errno
import json
import os
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .exif import extract_exif_datetime

PHOTO_EXTENSIONS = frozenset(
    {
        ".jpg", ".jpeg", ".jfif", ".png", ".gif", ".webp", ".bmp",
        ".tif", ".tiff", ".heic", ".heif", ".avif",
        ".dng", ".cr2", ".nef", ".arw", ".raf", ".orf", ".rw2",
    }
)
DATE_SOURCE_EXIF = "EXIF"
DATE_SOURCE_MTIME = "文件修改时间"

STATUS_RENAME = "rename"
STATUS_UNCHANGED = "unchanged"
STATUS_CONFLICT = "conflict"

_INVALID_EVENT_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f／＼：＊？＂＜＞｜]+')
_WHITESPACE_RE = re.compile(r"\s+")
_MULTI_UNDERSCORE_RE = re.compile(r"_+")

_LINK_FALLBACK_ERRNOS = {
    errno.EPERM,
    errno.EOPNOTSUPP,
    errno.EXDEV,
    getattr(errno, "ENOTSUP", errno.EOPNOTSUPP),
    getattr(errno, "ENOSYS", errno.EOPNOTSUPP),
}


@dataclass(frozen=True)
class ScanError:
    path: Path
    reason: str


@dataclass(frozen=True)
class RenameMove:
    """一条改名计划；source 和 target 都是相对于 root 的文件名。"""

    source: Path
    target: Path
    date_source: str
    status: str
    reason: str = ""


@dataclass(frozen=True)
class RenamePlan:
    root: Path
    event: str | None
    moves: tuple[RenameMove, ...]
    errors: tuple[ScanError, ...] = ()

    @property
    def planned(self) -> tuple[RenameMove, ...]:
        return tuple(move for move in self.moves if move.status == STATUS_RENAME)

    @property
    def unchanged(self) -> tuple[RenameMove, ...]:
        return tuple(move for move in self.moves if move.status == STATUS_UNCHANGED)

    @property
    def conflicts(self) -> tuple[RenameMove, ...]:
        return tuple(move for move in self.moves if move.status == STATUS_CONFLICT)


@dataclass(frozen=True)
class RenameOutcome:
    move: RenameMove
    status: str
    reason: str = ""


@dataclass(frozen=True)
class RenameApplyResult:
    outcomes: tuple[RenameOutcome, ...]
    log_path: Path | None = None
    log_error: str | None = None

    def _with_status(self, status: str) -> tuple[RenameOutcome, ...]:
        return tuple(outcome for outcome in self.outcomes if outcome.status == status)

    @property
    def renamed(self) -> tuple[RenameOutcome, ...]:
        return self._with_status("renamed")

    @property
    def unchanged(self) -> tuple[RenameOutcome, ...]:
        return self._with_status("unchanged")

    @property
    def skipped(self) -> tuple[RenameOutcome, ...]:
        return self._with_status("skipped")

    @property
    def failed(self) -> tuple[RenameOutcome, ...]:
        return self._with_status("failed")


@dataclass(frozen=True)
class RenameRecord:
    old: Path
    new: Path


@dataclass(frozen=True)
class RenameLog:
    folder: Path
    created_at: str
    renames: tuple[RenameRecord, ...]


@dataclass(frozen=True)
class RollbackMove:
    source: Path
    target: Path
    status: str
    reason: str = ""


@dataclass(frozen=True)
class RollbackPlan:
    log_path: Path
    folder: Path
    moves: tuple[RollbackMove, ...]

    @property
    def planned(self) -> tuple[RollbackMove, ...]:
        return tuple(move for move in self.moves if move.status == "rollback")

    @property
    def conflicts(self) -> tuple[RollbackMove, ...]:
        return tuple(move for move in self.moves if move.status == "conflict")

    @property
    def missing(self) -> tuple[RollbackMove, ...]:
        return tuple(move for move in self.moves if move.status == "missing")


@dataclass(frozen=True)
class RollbackOutcome:
    move: RollbackMove
    status: str
    reason: str = ""


@dataclass(frozen=True)
class RollbackResult:
    outcomes: tuple[RollbackOutcome, ...]

    def _with_status(self, status: str) -> tuple[RollbackOutcome, ...]:
        return tuple(outcome for outcome in self.outcomes if outcome.status == status)

    @property
    def restored(self) -> tuple[RollbackOutcome, ...]:
        return self._with_status("restored")

    @property
    def skipped(self) -> tuple[RollbackOutcome, ...]:
        return self._with_status("skipped")

    @property
    def failed(self) -> tuple[RollbackOutcome, ...]:
        return self._with_status("failed")


@dataclass(frozen=True)
class _PhotoItem:
    name: str
    suffix: str
    captured_at: datetime
    date_source: str
    date_text: str
    base_prefix: str


def is_photo_file(filename: str) -> bool:
    """按扩展名（不区分大小写）判断是否为支持的照片文件。"""
    return Path(filename).suffix.lower() in PHOTO_EXTENSIONS


def sanitize_event(event: str | None) -> str | None:
    """清理事件关键词中的空白和文件名非法字符；结果为空时报错。"""
    if event is None:
        return None
    cleaned = _WHITESPACE_RE.sub("_", event.strip())
    cleaned = _INVALID_EVENT_RE.sub("_", cleaned)
    cleaned = _MULTI_UNDERSCORE_RE.sub("_", cleaned).strip("._")
    if not cleaned:
        raise ValueError("事件关键词不能为空，且不能只包含非法字符")
    return cleaned


def _rename_without_overwrite(source: Path, target: Path) -> None:
    """把 source 改名为 target，目标存在时绝不覆盖。

    优先使用硬链接再删除源文件名的方式，让“目标不存在并创建”在文件系统层面
    保持原子性；遇到不支持硬链接的文件系统时，退回再次检查后的 os.rename。
    """
    try:
        os.link(source, target)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in _LINK_FALLBACK_ERRNOS:
            raise
        if os.path.lexists(target):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(target)) from exc
        os.rename(source, target)
        return

    try:
        source.unlink()
    except OSError:
        try:
            target.unlink()
        except OSError:
            pass
        raise


def build_plan(folder: str | Path, *, event: str | None = None) -> RenamePlan:
    """扫描文件夹第一层的照片并生成改名计划，不修改文件系统。"""
    clean_event = sanitize_event(event)

    root = Path(folder).expanduser()
    if not root.exists():
        raise FileNotFoundError(errno.ENOENT, "文件夹不存在", str(root))
    if not root.is_dir():
        raise NotADirectoryError(errno.ENOTDIR, "路径不是文件夹", str(root))
    root = root.resolve()

    items: list[_PhotoItem] = []
    errors: list[ScanError] = []

    with os.scandir(root) as iterator:
        entries = sorted(iterator, key=lambda entry: entry.name)

    for entry in entries:
        name = entry.name
        if name.startswith(".") or not is_photo_file(name):
            continue
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
            continue

        try:
            file_stat = entry.stat(follow_symlinks=False)
        except OSError as exc:
            errors.append(ScanError(Path(name), exc.strerror or str(exc)))
            continue
        if file_stat.st_size == 0:
            continue

        exif_datetime = extract_exif_datetime(root / name)
        if exif_datetime is not None:
            captured_at = exif_datetime
            date_source = DATE_SOURCE_EXIF
        else:
            captured_at = datetime.fromtimestamp(file_stat.st_mtime)
            date_source = DATE_SOURCE_MTIME

        date_text = captured_at.strftime("%Y-%m-%d")
        base_prefix = (
            f"{date_text}_{clean_event}_" if clean_event else f"{date_text}_"
        )
        items.append(
            _PhotoItem(
                name=name,
                suffix=Path(name).suffix.lower(),
                captured_at=captured_at,
                date_source=date_source,
                date_text=date_text,
                base_prefix=base_prefix,
            )
        )

    reserved_by_date: dict[str, set[int]] = defaultdict(set)
    unchanged_moves: list[RenameMove] = []
    pending: list[_PhotoItem] = []

    for item in items:
        pattern = re.compile(
            r"^"
            + re.escape(item.base_prefix)
            + r"([0-9]{3,})"
            + re.escape(item.suffix)
            + r"$"
        )
        match = pattern.fullmatch(item.name)
        if match is not None:
            reserved_by_date[item.date_text].add(int(match.group(1)))
            unchanged_moves.append(
                RenameMove(
                    source=Path(item.name),
                    target=Path(item.name),
                    date_source=item.date_source,
                    status=STATUS_UNCHANGED,
                )
            )
        else:
            pending.append(item)

    next_sequence: dict[str, int] = defaultdict(lambda: 1)
    new_moves: list[RenameMove] = []

    for item in sorted(pending, key=lambda entry: (entry.captured_at, entry.name)):
        reserved = reserved_by_date[item.date_text]
        sequence = next_sequence[item.date_text]
        while sequence in reserved:
            sequence += 1
        next_sequence[item.date_text] = sequence + 1

        target_name = f"{item.base_prefix}{sequence:03d}{item.suffix}"
        target_path = root / target_name
        if os.path.lexists(target_path):
            new_moves.append(
                RenameMove(
                    source=Path(item.name),
                    target=Path(target_name),
                    date_source=item.date_source,
                    status=STATUS_CONFLICT,
                    reason="目标已存在",
                )
            )
        else:
            new_moves.append(
                RenameMove(
                    source=Path(item.name),
                    target=Path(target_name),
                    date_source=item.date_source,
                    status=STATUS_RENAME,
                )
            )

    return RenamePlan(
        root=root,
        event=clean_event,
        moves=tuple(new_moves + unchanged_moves),
        errors=tuple(errors),
    )


def write_rename_log(
    folder: Path,
    renames: Sequence[RenameRecord],
    *,
    now: datetime | None = None,
) -> Path:
    """把成功的改名记录写入隐藏 JSON 文件，返回记录路径。"""
    created = now or datetime.now().astimezone()
    base_name = f".photo-rename-log-{created.strftime('%Y%m%d-%H%M%S')}"
    suffix = 1

    while True:
        filename = f"{base_name}.json" if suffix == 1 else f"{base_name}-{suffix}.json"
        log_path = folder / filename
        payload = {
            "version": 1,
            "created_at": created.isoformat(timespec="seconds"),
            "folder": str(folder),
            "renames": [
                {"old": record.old.as_posix(), "new": record.new.as_posix()}
                for record in renames
            ],
        }
        try:
            with log_path.open("x", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
            return log_path
        except FileExistsError:
            suffix += 1


def apply_plan(plan: RenamePlan) -> RenameApplyResult:
    """执行改名计划：跳过冲突，成功后生成可回滚的改名记录。"""
    outcomes: list[RenameOutcome] = []
    records: list[RenameRecord] = []

    for move in plan.moves:
        if move.status == STATUS_UNCHANGED:
            outcomes.append(RenameOutcome(move, "unchanged"))
            continue
        if move.status == STATUS_CONFLICT:
            outcomes.append(RenameOutcome(move, "skipped", move.reason or "目标已存在"))
            continue

        source = plan.root / move.source
        target = plan.root / move.target

        if not os.path.lexists(source):
            outcomes.append(RenameOutcome(move, "skipped", "源文件已不存在"))
            continue
        if source.is_symlink() or not source.is_file():
            outcomes.append(RenameOutcome(move, "skipped", "源文件类型已变化"))
            continue
        if os.path.lexists(target):
            outcomes.append(RenameOutcome(move, "skipped", "目标已存在"))
            continue

        try:
            _rename_without_overwrite(source, target)
        except FileExistsError:
            outcomes.append(RenameOutcome(move, "skipped", "目标已存在"))
        except OSError as exc:
            outcomes.append(RenameOutcome(move, "failed", exc.strerror or str(exc)))
        else:
            outcomes.append(RenameOutcome(move, "renamed"))
            records.append(RenameRecord(old=move.source, new=move.target))

    log_path: Path | None = None
    log_error: str | None = None
    if records:
        try:
            log_path = write_rename_log(plan.root, records)
        except OSError as exc:
            log_error = f"文件已重命名，但写入改名记录失败：{exc.strerror or exc}"

    return RenameApplyResult(
        outcomes=tuple(outcomes),
        log_path=log_path,
        log_error=log_error,
    )


def _is_simple_filename(value: str) -> bool:
    return (
        bool(value)
        and value not in (".", "..")
        and "/" not in value
        and "\\" not in value
        and Path(value).name == value
    )


def load_rename_log(log_path: str | Path) -> RenameLog:
    """读取并校验改名记录。"""
    path = Path(log_path).expanduser()
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise FileNotFoundError(errno.ENOENT, "找不到改名记录", str(path)) from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"改名记录不是有效的 JSON：{exc.msg}") from exc

    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("改名记录格式不受支持（需要 version: 1）")

    folder_raw = data.get("folder")
    renames_raw = data.get("renames")
    created_raw = data.get("created_at", "")
    if not isinstance(folder_raw, str) or not folder_raw or not isinstance(renames_raw, list):
        raise ValueError("改名记录缺少 folder 或 renames 字段")

    renames: list[RenameRecord] = []
    for index, item in enumerate(renames_raw, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"改名记录第 {index} 项格式不对")
        old_raw = item.get("old")
        new_raw = item.get("new")
        if not isinstance(old_raw, str) or not isinstance(new_raw, str):
            raise ValueError(f"改名记录第 {index} 项缺少 old 或 new")
        if not _is_simple_filename(old_raw) or not _is_simple_filename(new_raw):
            raise ValueError(f"改名记录第 {index} 项包含非法文件名")
        renames.append(RenameRecord(old=Path(old_raw), new=Path(new_raw)))

    return RenameLog(
        folder=Path(folder_raw).expanduser(),
        created_at=created_raw if isinstance(created_raw, str) else "",
        renames=tuple(renames),
    )


def build_rollback_plan(log_path: str | Path) -> RollbackPlan:
    """读取改名记录并生成回滚计划，不修改文件系统。"""
    log = load_rename_log(log_path)
    folder = log.folder
    if not folder.exists():
        raise FileNotFoundError(errno.ENOENT, "改名记录中的文件夹不存在", str(folder))
    if not folder.is_dir():
        raise NotADirectoryError(errno.ENOTDIR, "改名记录中的路径不是文件夹", str(folder))
    folder = folder.resolve()

    moves: list[RollbackMove] = []
    for record in reversed(log.renames):
        source = folder / record.new
        target = folder / record.old
        if not os.path.lexists(source):
            moves.append(
                RollbackMove(record.new, record.old, "missing", "当前文件不存在")
            )
        elif os.path.lexists(target):
            moves.append(
                RollbackMove(record.new, record.old, "conflict", "原文件名已存在")
            )
        elif source.is_symlink() or not source.is_file():
            moves.append(
                RollbackMove(record.new, record.old, "conflict", "当前路径不是普通文件")
            )
        else:
            moves.append(RollbackMove(record.new, record.old, "rollback"))

    return RollbackPlan(
        log_path=Path(log_path).expanduser(),
        folder=folder,
        moves=tuple(moves),
    )


def apply_rollback(plan: RollbackPlan) -> RollbackResult:
    """执行回滚计划，不覆盖已存在的原文件名。"""
    outcomes: list[RollbackOutcome] = []

    for move in plan.moves:
        if move.status != "rollback":
            outcomes.append(RollbackOutcome(move, "skipped", move.reason))
            continue

        source = plan.folder / move.source
        target = plan.folder / move.target

        if not os.path.lexists(source):
            outcomes.append(RollbackOutcome(move, "skipped", "当前文件不存在"))
            continue
        if os.path.lexists(target):
            outcomes.append(RollbackOutcome(move, "skipped", "原文件名已存在"))
            continue

        try:
            _rename_without_overwrite(source, target)
        except FileExistsError:
            outcomes.append(RollbackOutcome(move, "skipped", "原文件名已存在"))
        except OSError as exc:
            outcomes.append(RollbackOutcome(move, "failed", exc.strerror or str(exc)))
        else:
            outcomes.append(RollbackOutcome(move, "restored"))

    return RollbackResult(outcomes=tuple(outcomes))
