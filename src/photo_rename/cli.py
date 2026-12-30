"""photo-rename 命令行入口。"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from .core import (
    RenameApplyResult,
    RenameMove,
    RenamePlan,
    RollbackMove,
    RollbackPlan,
    RollbackResult,
    ScanError,
    apply_plan,
    apply_rollback,
    build_plan,
    build_rollback_plan,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="photo-rename",
        description=(
            "按拍摄日期（EXIF 或文件修改时间）和事件关键词批量重命名照片。"
            "默认只预览，加 --apply 才真正改名；遇到重名会跳过并生成可回滚的改名记录。"
        ),
    )
    parser.add_argument(
        "folder",
        nargs="?",
        help="要改名的照片文件夹（普通模式必填，只处理第一层照片）",
    )
    parser.add_argument(
        "--event",
        metavar="KEYWORD",
        help="事件或地点关键词，例如 家庭聚餐；生成 日期_关键词_序号.扩展名",
    )
    parser.add_argument(
        "--rollback",
        metavar="LOG",
        help="按改名记录回滚；默认只预览，加 --apply 才真正恢复",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="真正执行改名或回滚；不加时只预览",
    )
    return parser


def _format_move(move: RenameMove) -> str:
    return (
        f"  {move.source.as_posix()} -> {move.target.as_posix()}"
        f"（日期来源：{move.date_source}）"
    )


def _format_rollback_move(move: RollbackMove) -> str:
    return f"  {move.source.as_posix()} -> {move.target.as_posix()}"


def format_errors(errors: Sequence[ScanError]) -> str:
    """把无法读取的项目整理成提醒文本。"""
    lines = [f"扫描提醒：有 {len(errors)} 项无法读取，已跳过："]
    for error in errors:
        lines.append(f"  {error.path}：{error.reason}")
    return "\n".join(lines)


def format_plan(plan: RenamePlan) -> str:
    """把改名计划格式化为预览文本。"""
    name_format = (
        "YYYY-MM-DD_事件_序号.扩展名" if plan.event else "YYYY-MM-DD_序号.扩展名"
    )
    lines = [
        "改名计划（预览模式，不会改动任何文件）",
        f"目标文件夹：{plan.root}",
        f"事件关键词：{plan.event or '（未指定）'}",
        f"命名格式：{name_format}",
        "",
    ]

    planned = plan.planned
    lines.append(f"将重命名（{len(planned)} 个）：")
    if planned:
        lines.extend(_format_move(move) for move in planned)
    else:
        lines.append("  没有需要重命名的照片。")

    unchanged = sorted(plan.unchanged, key=lambda move: move.source.name)
    if unchanged:
        lines.append("")
        lines.append(f"无需修改（{len(unchanged)} 个）：")
        lines.extend(f"  {move.source.as_posix()}" for move in unchanged)

    conflicts = plan.conflicts
    if conflicts:
        lines.append("")
        lines.append(f"将跳过（{len(conflicts)} 个，目标已存在）：")
        for move in conflicts:
            lines.append(
                f"  {move.source.as_posix()} -> {move.target.as_posix()}（{move.reason}）"
            )

    lines.append("")
    lines.append("提示：确认无误后加 --apply 执行改名；改名成功后会生成可回滚的改名记录。")
    return "\n".join(lines)


def format_apply_result(result: RenameApplyResult) -> str:
    """把实际改名结果格式化为终端文本。"""
    lines = ["改名结果", f"已重命名（{len(result.renamed)} 个）："]
    if result.renamed:
        lines.extend(
            f"  {outcome.move.source.as_posix()} -> {outcome.move.target.as_posix()}"
            for outcome in result.renamed
        )
    else:
        lines.append("  无。")

    if result.unchanged:
        lines.append("")
        lines.append(f"无需修改（{len(result.unchanged)} 个）：")
        lines.extend(
            f"  {outcome.move.source.as_posix()}"
            for outcome in sorted(
                result.unchanged, key=lambda item: item.move.source.name
            )
        )

    if result.skipped:
        lines.append("")
        lines.append(f"已跳过（{len(result.skipped)} 个）：")
        for outcome in result.skipped:
            lines.append(
                f"  {outcome.move.source.as_posix()} -> "
                f"{outcome.move.target.as_posix()}（{outcome.reason}）"
            )

    if result.failed:
        lines.append("")
        lines.append(f"失败（{len(result.failed)} 个）：")
        for outcome in result.failed:
            lines.append(
                f"  {outcome.move.source.as_posix()} -> "
                f"{outcome.move.target.as_posix()}（{outcome.reason}）"
            )

    lines.append("")
    lines.append(
        f"完成：重命名 {len(result.renamed)} 个，无需修改 {len(result.unchanged)} 个，"
        f"跳过 {len(result.skipped)} 个，失败 {len(result.failed)} 个。"
    )

    if result.log_path is not None:
        lines.append(f"改名记录：{result.log_path}")
        lines.append(f'回滚方式：photo-rename --rollback "{result.log_path}" --apply')
    elif result.log_error is not None:
        lines.append("改名记录：写入失败（见错误提示）。")
    elif not result.renamed:
        lines.append("没有文件被重命名，未生成改名记录。")

    return "\n".join(lines)


def format_rollback_plan(plan: RollbackPlan) -> str:
    """把回滚计划格式化为预览文本。"""
    lines = [
        "回滚计划（预览模式，不会改动任何文件）",
        f"改名记录：{plan.log_path}",
        f"原文件夹：{plan.folder}",
        "",
    ]

    planned = plan.planned
    lines.append(f"将恢复（{len(planned)} 个）：")
    if planned:
        lines.extend(_format_rollback_move(move) for move in planned)
    else:
        lines.append("  没有可恢复的文件。")

    skipped = [move for move in plan.moves if move.status != "rollback"]
    if skipped:
        lines.append("")
        lines.append(f"将跳过（{len(skipped)} 个）：")
        for move in skipped:
            lines.append(f"{_format_rollback_move(move)}（{move.reason}）")

    lines.append("")
    lines.append("提示：确认无误后加 --apply 执行回滚。")
    return "\n".join(lines)


def format_rollback_result(result: RollbackResult) -> str:
    """把实际回滚结果格式化为终端文本。"""
    lines = ["回滚结果", f"已恢复（{len(result.restored)} 个）："]
    if result.restored:
        lines.extend(_format_rollback_move(outcome.move) for outcome in result.restored)
    else:
        lines.append("  无。")

    if result.skipped:
        lines.append("")
        lines.append(f"已跳过（{len(result.skipped)} 个）：")
        for outcome in result.skipped:
            lines.append(
                f"{_format_rollback_move(outcome.move)}（{outcome.reason}）"
            )

    if result.failed:
        lines.append("")
        lines.append(f"失败（{len(result.failed)} 个）：")
        for outcome in result.failed:
            lines.append(
                f"{_format_rollback_move(outcome.move)}（{outcome.reason}）"
            )

    lines.append("")
    lines.append(
        f"完成：恢复 {len(result.restored)} 个，跳过 {len(result.skipped)} 个，"
        f"失败 {len(result.failed)} 个。"
    )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.rollback:
        if args.folder:
            parser.error("使用 --rollback 时不要再传文件夹路径")
        if args.event:
            parser.error("--rollback 不能和 --event 一起使用")

        try:
            rollback_plan = build_rollback_plan(args.rollback)
        except FileNotFoundError as exc:
            print(
                f"错误：{exc.strerror or '找不到改名记录'}：{exc.filename or args.rollback}",
                file=sys.stderr,
            )
            return 1
        except NotADirectoryError as exc:
            print(
                f"错误：{exc.strerror or '路径不是文件夹'}：{exc.filename or ''}",
                file=sys.stderr,
            )
            return 1
        except (ValueError, OSError) as exc:
            reason = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            print(f"错误：无法读取改名记录 {args.rollback}：{reason}", file=sys.stderr)
            return 1

        if not args.apply:
            print(format_rollback_plan(rollback_plan))
            return 0

        rollback_result = apply_rollback(rollback_plan)
        print(format_rollback_result(rollback_result))
        return 1 if rollback_result.failed else 0

    if not args.folder:
        parser.error("请提供要改名的照片文件夹，或使用 --rollback LOG")

    try:
        plan = build_plan(args.folder, event=args.event)
    except ValueError as exc:
        parser.error(str(exc))
    except FileNotFoundError as exc:
        print(f"错误：文件夹不存在：{exc.filename or args.folder}", file=sys.stderr)
        return 1
    except NotADirectoryError as exc:
        print(f"错误：路径不是文件夹：{exc.filename or args.folder}", file=sys.stderr)
        return 1
    except PermissionError as exc:
        print(f"错误：没有权限读取文件夹：{exc.filename or args.folder}", file=sys.stderr)
        return 1
    except OSError as exc:
        reason = exc.strerror or str(exc)
        print(f"错误：无法读取文件夹 {args.folder}：{reason}", file=sys.stderr)
        return 1

    if plan.errors:
        print(format_errors(plan.errors), file=sys.stderr)
    if not args.apply:
        print(format_plan(plan))
        return 0

    result = apply_plan(plan)
    if result.log_error:
        print(f"错误：{result.log_error}", file=sys.stderr)
    print(format_apply_result(result))
    return 1 if (result.failed or result.log_error) else 0
