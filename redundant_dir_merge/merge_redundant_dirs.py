#!/usr/bin/env python3
"""
merge_redundant_dirs.py
=======================

Collapse redundant single-branch same-name directories.

Pattern
-------
A directory ``<name>/`` is collapsed into its parent when it is the *only*
entry in that parent and shares the parent's name, i.e.

    parent/
        parent/        <- this level is redundant

After the collapse the child's contents are pulled one level up and the
child directory itself is removed. The process is applied top-down:

    1. Inspect the current directory.
    2. If it is "pure" — it contains exactly one entry, that entry is a
       subdirectory with the same name, and there are no files or other
       subdirectories — merge the child upward.
    3. After a merge, re-inspect the same directory (new redundant layers
       may have been exposed) before descending.
    4. If not pure, do not merge here; recurse into each child directory
       and repeat.

Examples
--------
Long chain, all empty:

    dir1/dir1/dir1/dir1   ->   dir1

File in an outer layer blocks the outer merge but inner pure chains still
collapse:

    dir1/
        file1
        dir1/
            dir1/
                dir1/
                    file2

    ->

    dir1/
        file1
        dir1/
            file2

A directory that holds a file alongside the same-name child is NOT pure
and is not merged:

    dir1/
        dir1/
        file1          <- blocks the merge of dir1/dir1 into dir1

Safety
------
Default mode is read-only (``--plan``): it prints the planned merges and
changes nothing. Filesystem changes require ``--apply`` plus an explicit
confirmation (or ``--yes`` / ``-y``).

Before applying, ``--backup`` copies the whole tree to a backup directory
inside ``--root``. After applying, an undo log (``.redundant_merge_undo.json``
by default) is written so the operation can be reverted with ``--undo``.

Name conflicts while pulling child contents up are handled by ``--strategy``:
``skip`` (default, abort that merge), ``overwrite``, or ``rename``.

Usage
-----
    python merge_redundant_dirs.py --root . --plan          # audit only
    python merge_redundant_dirs.py --root . --apply --backup --yes
    python merge_redundant_dirs.py --root . --undo --yes

Options
-------
--root DIR          Working directory (default: current directory)
--plan / -n         Read-only audit; print planned merges, change nothing
--apply             Apply the planned merges (requires confirmation or -y)
--undo              Undo the last applied run using the undo log
--yes / -y          Skip interactive confirmation
--backup            Copy the tree to a backup directory before applying
--backup-dir NAME   Backup directory name inside --root
--include-hidden    Allow dot-directories to participate in merges
--max-depth N       Maximum depth below --root to consider
--strategy {skip,overwrite,rename}
                    Name-conflict strategy (default: skip)
--undo-log NAME     Undo log file name inside --root
--verbose / -v      Verbose output
--help / -h         Show this help message and exit
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

UNDO_LOG_NAME = ".redundant_merge_undo.json"
BACKUP_DIR_NAME = ".redundant_merge_backup"


def _is_plain_dir(entry: Path) -> bool:
    """True for real directories; symlinks (even to dirs) are excluded."""
    return entry.is_dir() and not entry.is_symlink()


# ---------------------------------------------------------------------------
# In-memory tree simulation (used by --plan to predict merges accurately)
# ---------------------------------------------------------------------------

def _build_tree(path: Path, *, include_hidden: bool) -> dict:
    """Read a directory into a nested dict tree (read-only, no mutation)."""
    tree: dict = {"dirs": {}, "files": set(), "others": set()}
    try:
        entries = list(path.iterdir())
    except OSError:
        return tree
    for entry in entries:
        if not include_hidden and entry.name.startswith("."):
            continue
        if _is_plain_dir(entry):
            tree["dirs"][entry.name] = _build_tree(entry, include_hidden=include_hidden)
        elif entry.is_symlink():
            tree["others"].add(entry.name)
        else:
            tree["files"].add(entry.name)
    return tree


def _simulate_collapse(
    tree: dict,
    dir_path: str,
    *,
    include_hidden: bool,
    max_depth: int | None,
    current_depth: int = 0,
) -> list[dict]:
    """
    Top-down simulation of pure single-branch same-name collapse on an in-memory
    tree. Returns the list of merge operations that *would* happen.
    """
    operations: list[dict] = []
    name = os.path.basename(dir_path) if dir_path else ""

    # Respect max_depth for the current directory itself.
    if max_depth is not None and current_depth > max_depth:
        return operations

    # Repeatedly collapse the current directory while it is pure.
    while True:
        dirs = tree["dirs"]
        files = tree["files"]
        others = tree["others"]
        # Pure condition: no files, no others, exactly one subdirectory,
        # and that subdirectory shares this directory's name.
        if not files and not others and len(dirs) == 1:
            child_name = next(iter(dirs))
            if child_name == name:
                child = dirs[child_name]
                # Hidden check.
                if not include_hidden and (
                    name.startswith(".") or child_name.startswith(".")
                ):
                    break
                moved = sorted(
                    list(child["dirs"].keys())
                    + list(child["files"])
                    + list(child["others"])
                )
                operations.append(
                    {
                        "parent": dir_path or ".",
                        "child": os.path.join(dir_path, child_name) if dir_path else child_name,
                        "conflicts": [],
                        "moved": moved,
                    }
                )
                # Pull child contents up into current directory.
                # Delete the child key first so an identically-named
                # grandchild is not clobbered / removed by the update.
                del tree["dirs"][child_name]
                tree["dirs"].update(child["dirs"])
                tree["files"].update(child["files"])
                tree["others"].update(child["others"])
                # Re-inspect the same directory (new layers may be exposed).
                continue
        break

    # Recurse into remaining child directories.
    for sub_name, sub_tree in list(tree["dirs"].items()):
        sub_path = os.path.join(dir_path, sub_name) if dir_path else sub_name
        operations.extend(
            _simulate_collapse(
                sub_tree,
                sub_path,
                include_hidden=include_hidden,
                max_depth=max_depth,
                current_depth=current_depth + 1,
            )
        )

    return operations


# ---------------------------------------------------------------------------
# Real filesystem operations (used by --apply)
# ---------------------------------------------------------------------------

def _unique_path(path: Path) -> Path:
    i = 1
    while True:
        candidate = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not candidate.exists():
            return candidate
        i += 1


def _apply_merge(parent: Path, child: Path, *, strategy: str = "skip") -> list[str] | None:
    """Merge ``child`` into ``parent`` and delete ``child``.

    Returns the list of moved entry names, or ``None`` when skipped due to
    conflicts under the ``skip`` strategy.
    """
    existing = {e.name for e in parent.iterdir() if e != child}
    conflicts = [e.name for e in child.iterdir() if e.name in existing]
    if conflicts:
        if strategy == "skip":
            return None
        if strategy == "overwrite":
            for name in conflicts:
                target = parent / name
                if _is_plain_dir(target):
                    shutil.rmtree(target)
                else:
                    target.unlink()
        elif strategy == "rename":
            for name in conflicts:
                os.rename(parent / name, _unique_path(parent / name))
        else:
            raise ValueError(f"unknown conflict strategy: {strategy}")

    # Rename child to a temporary name first. Otherwise, when a grandchild
    # shares the same name (e.g. dir1/dir1/dir1), moving it up to
    # parent/child_name would target the child directory itself.
    tmp_child = _unique_path(child.with_name(child.name + ".merge_tmp"))
    os.rename(child, tmp_child)
    try:
        moved: list[str] = []
        for entry in list(tmp_child.iterdir()):
            target = parent / entry.name
            if target.exists():  # safety net
                target = _unique_path(target)
            shutil.move(str(entry), str(target))
            moved.append(entry.name)
        tmp_child.rmdir()
    except Exception:
        os.rename(tmp_child, child)
        raise
    return moved


def collapse_directory(
    directory: Path,
    *,
    apply_mode: bool,
    include_hidden: bool,
    max_depth: int | None,
    strategy: str,
    verbose: bool,
    current_depth: int = 0,
) -> list[dict]:
    """
    Top-down pure single-branch same-name collapse on the real filesystem.

    Returns the list of merge operations performed (or planned, when
    ``apply_mode`` is False).
    """
    operations: list[dict] = []
    name = directory.name

    # Skip hidden directories entirely when hidden entries are not included.
    if not include_hidden and name.startswith("."):
        return operations

    if max_depth is not None and current_depth > max_depth:
        return operations

    # Repeatedly collapse the current directory while it is pure.
    while True:
        try:
            entries = list(directory.iterdir())
        except OSError:
            break
        subdirs = [
            e
            for e in entries
            if _is_plain_dir(e) and (include_hidden or not e.name.startswith("."))
        ]
        others = [
            e
            for e in entries
            if not _is_plain_dir(e)
            or (not include_hidden and e.name.startswith("."))
        ]

        if not others and len(subdirs) == 1 and subdirs[0].name == name:
            child = subdirs[0]
            if not include_hidden and (
                name.startswith(".") or child.name.startswith(".")
            ):
                break
            if apply_mode:
                moved = _apply_merge(directory, child, strategy=strategy)
                if moved is None:
                    # Conflict under skip strategy; stop collapsing here.
                    break
                operations.append(
                    {
                        "parent": str(directory),
                        "child": str(child),
                        "conflicts": [],
                        "moved": moved or [],
                    }
                )
                if verbose:
                    print(f"  merged {child} -> {directory}: {moved}")
                # Re-inspect the same directory after merge.
                continue
            else:
                # Plan mode: report but do not modify; the in-memory simulator
                # above already handles the full top-down chain prediction.
                break
        break

    # Recurse into child directories.
    try:
        subdirs = [
            e
            for e in directory.iterdir()
            if _is_plain_dir(e) and (include_hidden or not e.name.startswith("."))
        ]
    except OSError:
        subdirs = []
    for sub in subdirs:
        operations.extend(
            collapse_directory(
                sub,
                apply_mode=apply_mode,
                include_hidden=include_hidden,
                max_depth=max_depth,
                strategy=strategy,
                verbose=verbose,
                current_depth=current_depth + 1,
            )
        )

    return operations


# ---------------------------------------------------------------------------
# Undo / backup helpers
# ---------------------------------------------------------------------------

def write_undo_log(log_path: Path, operations: list[dict]) -> None:
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "operations": operations,
    }
    with log_path.open("w", encoding="utf-8") as handle:
        json.dump(record, handle, ensure_ascii=False, indent=2)


def load_undo_log(log_path: Path) -> list[dict]:
    with log_path.open(encoding="utf-8") as handle:
        return json.load(handle).get("operations", [])


def confirm(prompt: str, yes: bool) -> bool:
    if yes:
        return True
    try:
        answer = input(f"{prompt} [y/N]: ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


# ---------------------------------------------------------------------------
# Command handlers
# ---------------------------------------------------------------------------

def cmd_plan(root: Path, *, include_hidden: bool, max_depth: int | None, verbose: bool) -> list[dict]:
    tree = _build_tree(root, include_hidden=include_hidden)
    operations = _simulate_collapse(
        tree,
        str(root),
        include_hidden=include_hidden,
        max_depth=max_depth,
        current_depth=0,
    )
    print(f"Found {len(operations)} merge candidate(s) under {root}:")
    for op in operations:
        parent = Path(op["parent"])
        child = Path(op["child"])
        try:
            parent_rel = parent.relative_to(root)
        except ValueError:
            parent_rel = parent
        try:
            child_rel = child.relative_to(root)
        except ValueError:
            child_rel = child
        print(f"  {parent_rel}/{child_rel.name}  ->  {parent_rel}")
        if op["moved"]:
            print(f"      will move: {op['moved']}")
    return operations


def cmd_apply(
    root: Path,
    *,
    yes: bool,
    backup: bool,
    backup_dir: str,
    strategy: str,
    undo_log: str,
    verbose: bool,
    include_hidden: bool,
    max_depth: int | None,
) -> int:
    if not confirm(f"Apply merges under {root}", yes):
        print("Aborted by user.")
        return 1

    backup_path: Path | None = None
    if backup:
        backup_path = root / backup_dir
        if backup_path.exists():
            print(f"error: backup directory already exists: {backup_path}", file=sys.stderr)
            return 2
        ignored = shutil.ignore_patterns(backup_dir, UNDO_LOG_NAME)
        shutil.copytree(root, backup_path, ignore=ignored, symlinks=True)
        print(f"Backup created at {backup_path}")

    operations = collapse_directory(
        root,
        apply_mode=True,
        include_hidden=include_hidden,
        max_depth=max_depth,
        strategy=strategy,
        verbose=verbose,
    )

    log_path = root / undo_log
    write_undo_log(log_path, operations)
    print(f"\nApplied {len(operations)} merge(s). Undo log: {log_path}")
    return 0


def cmd_undo(root: Path, *, yes: bool, undo_log: str, verbose: bool) -> int:
    log_path = root / undo_log
    if not log_path.exists():
        print(f"error: undo log not found: {log_path}", file=sys.stderr)
        return 2
    operations = load_undo_log(log_path)
    if not operations:
        print("Nothing to undo.")
        return 0
    print(f"Undo log {log_path} ({len(operations)} operation(s)):")
    for op in operations:
        print(
            f"  {Path(op['child']).name} <- {Path(op['parent']).name} "
            f"({len(op.get('moved', []))} entries)"
        )
    if not confirm("Undo these operations", yes):
        print("Aborted by user.")
        return 1
    for op in reversed(operations):
        parent = Path(op["parent"])
        child = Path(op["child"])
        child.mkdir(parents=True, exist_ok=True)
        for name in op.get("moved", []):
            src = parent / name
            dst = child / name
            if not src.exists():
                continue
            if dst.exists():
                continue
            shutil.move(str(src), str(dst))
        if verbose:
            print(f"  restored {child}")
    print("Undo complete.")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="merge_redundant_dirs.py",
        description=(
            "Collapse redundant single-branch same-name directories "
            "(<name>/<name> -> <name>) using a top-down pure-branch rule. "
            "Default is read-only --plan; use --apply to modify the filesystem."
        ),
        epilog=(
            "Examples:\n"
            "  python merge_redundant_dirs.py --root . --plan\n"
            "  python merge_redundant_dirs.py --root . --apply --backup --yes\n"
            "  python merge_redundant_dirs.py --root . --undo --yes"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--root", default=".", help="Working directory (default: current directory)"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--plan", "-n", action="store_true", help="Read-only audit: print planned merges, change nothing"
    )
    mode.add_argument(
        "--apply", action="store_true", help="Apply the planned merges (requires --yes/-y or interactive confirmation)"
    )
    mode.add_argument(
        "--undo", action="store_true", help="Undo the last applied run via the undo log"
    )
    parser.add_argument("--yes", "-y", action="store_true", help="Skip interactive confirmation")
    parser.add_argument("--backup", action="store_true", help="Copy the tree to a backup directory before applying")
    parser.add_argument("--backup-dir", default=BACKUP_DIR_NAME, help="Backup directory name inside --root")
    parser.add_argument("--include-hidden", action="store_true", help="Allow dot-directories to participate in merges")
    parser.add_argument("--max-depth", type=int, default=None, help="Maximum depth below --root to consider")
    parser.add_argument(
        "--strategy",
        choices=["skip", "overwrite", "rename"],
        default="skip",
        help="Name-conflict strategy when pulling child contents up (default: skip)",
    )
    parser.add_argument("--undo-log", default=UNDO_LOG_NAME, help="Undo log file name inside --root")
    parser.add_argument("--verbose", "-v", action="store_true", help="Verbose output")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if not root.is_dir():
        print(f"error: not a directory: {root}", file=sys.stderr)
        return 2

    if args.undo:
        return cmd_undo(root, yes=args.yes, undo_log=args.undo_log, verbose=args.verbose)

    # Always print the plan first (read-only prediction).
    operations = cmd_plan(
        root,
        include_hidden=args.include_hidden,
        max_depth=args.max_depth,
        verbose=args.verbose,
    )

    if not operations:
        print("No redundant single-branch same-name directories found.")
        return 0

    if args.plan:
        print("\nDry-run complete: nothing was modified. Re-run with --apply to execute.")
        return 0

    if not args.apply:
        print(
            "\nRefusing to modify the filesystem: pass --plan to audit or --apply to execute."
        )
        return 2

    return cmd_apply(
        root,
        yes=args.yes,
        backup=args.backup,
        backup_dir=args.backup_dir,
        strategy=args.strategy,
        undo_log=args.undo_log,
        verbose=args.verbose,
        include_hidden=args.include_hidden,
        max_depth=args.max_depth,
    )


if __name__ == "__main__":
    raise SystemExit(main())
