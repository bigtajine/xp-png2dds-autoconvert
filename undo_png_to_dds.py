#!/usr/bin/env python3
"""
Reverse convert_scenery_png_to_dds.py OBJ edits.

For each X-Plane .obj file under --root, finds adjacent pairs:
  #TEXTURE		foo.png
  TEXTURE		foo.dds
and replaces them with a single active line:
  TEXTURE		foo.png

Optional: --delete-dds removes foo.dds in the same folder as foo.png when both exist
(stem match). Use --dry-run to preview without writing or deleting.

OBJ processing uses parallel workers (--jobs) by default.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from pathlib import Path


COMMENTED_PNG_TEXTURE = re.compile(
    r"^#(?P<directive>TEXTURE(?:_LIT|_NORMAL|_DECAL)?)(?P<sep>\s+)(?P<file>\S+\.png)\s*$",
    re.IGNORECASE,
)

ACTIVE_DDS_TEXTURE = re.compile(
    r"^(?P<directive>TEXTURE(?:_LIT|_NORMAL|_DECAL)?)(?P<sep>\s+)(?P<file>\S+\.dds)\s*$",
    re.IGNORECASE,
)


def undo_obj_text(text: str) -> tuple[str, int]:
    """Return (new_text, number of #png + dds pairs reverted to a single png line)."""
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    reverted = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.rstrip("\r\n")
        m1 = COMMENTED_PNG_TEXTURE.match(stripped)
        if m1 and i + 1 < len(lines):
            line2 = lines[i + 1]
            m2 = ACTIVE_DDS_TEXTURE.match(line2.rstrip("\r\n"))
            if m2:
                d1 = m1.group("directive").casefold()
                d2 = m2.group("directive").casefold()
                png_name = m1.group("file")
                dds_name = m2.group("file")
                expected_dds = png_name[:-4] + ".dds"
                if (
                    d1 == d2
                    and Path(png_name).with_suffix(".dds").name.casefold()
                    == Path(dds_name).name.casefold()
                    and expected_dds.casefold() == dds_name.casefold()
                ):
                    nl = "\r\n" if line.endswith("\r\n") else "\n"
                    core = f"{m1.group('directive')}{m1.group('sep')}{png_name}"
                    out.append(f"{core}{nl}")
                    reverted += 1
                    i += 2
                    continue
        out.append(line)
        i += 1
    return ("".join(out), reverted)


def iter_objs(root: Path) -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    for p in root.rglob("*"):
        if not p.is_file() or p.suffix.lower() != ".obj":
            continue
        k = p.resolve()
        if k not in seen:
            seen.add(k)
            out.append(p)
    return sorted(out, key=lambda x: str(x).casefold())


def collect_dds_to_delete(root: Path) -> list[Path]:
    """Same-folder foo.dds where foo.png exists (cleanup after PNG→DDS workflow)."""
    to_delete: list[Path] = []
    for dds in root.rglob("*"):
        if not dds.is_file() or dds.suffix.lower() != ".dds":
            continue
        png = dds.with_suffix(".png")
        if png.is_file():
            to_delete.append(dds)
    return sorted(to_delete, key=lambda x: str(x).casefold())


def _default_jobs() -> int:
    n = os.cpu_count() or 4
    return max(1, min(n, 16))


def _worker_undo_obj(job: tuple[str, str, bool]) -> tuple[str, int, str | None]:
    """Return (rel path, pairs reverted, error or None). Picklable for Windows spawn."""
    obj_s, root_s, dry_run = job
    obj = Path(obj_s)
    root = Path(root_s)
    rel = str(obj.relative_to(root))
    try:
        raw = obj.read_text(encoding="utf-8", errors="replace")
        new, n = undo_obj_text(raw)
        if n == 0 or new == raw:
            return (rel, 0, None)
        if dry_run:
            return (rel, n, None)
        obj.write_text(new, encoding="utf-8", newline="")
        return (rel, n, None)
    except Exception as e:
        return (rel, 0, str(e))


def _worker_unlink_dds(job: tuple[str, str]) -> tuple[str, str | None]:
    dds_s, root_s = job
    dds = Path(dds_s)
    root = Path(root_s)
    rel = str(dds.relative_to(root))
    try:
        dds.unlink()
        return (rel, None)
    except Exception as e:
        return (rel, str(e))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--root",
        type=Path,
        required=True,
        help="Folder tree to scan (e.g. scenery pack or aircraft objects folder)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print actions only; do not modify OBJ or delete DDS",
    )
    p.add_argument(
        "--delete-dds",
        action="store_true",
        help="Delete .dds files that sit next to a same-name .png (same folder, same stem)",
    )
    p.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=None,
        metavar="N",
        help=f"Parallel workers for OBJ (processes); DDS deletes use threads (default: {_default_jobs()}, 1=sequential OBJ)",
    )
    args = p.parse_args()
    jobs = args.jobs if args.jobs is not None else _default_jobs()
    if jobs < 1:
        print("--jobs must be >= 1", file=sys.stderr)
        return 2
    root: Path = args.root.expanduser().resolve()
    if not root.is_dir():
        print(f"Root is not a directory: {root}", file=sys.stderr)
        return 2

    objs = iter_objs(root)
    total_pairs = 0
    files_changed = 0
    root_s = str(root)

    if jobs == 1:
        for obj in objs:
            raw = obj.read_text(encoding="utf-8", errors="replace")
            new, n = undo_obj_text(raw)
            if n == 0:
                continue
            total_pairs += n
            rel = obj.relative_to(root)
            if new == raw:
                continue
            if args.dry_run:
                print(f"would revert {n} pair(s) in {rel}")
                files_changed += 1
                continue
            obj.write_text(new, encoding="utf-8", newline="")
            print(f"reverted {n} pair(s) in {rel}")
            files_changed += 1
    else:
        work = [(str(o.resolve()), root_s, args.dry_run) for o in objs]
        with ProcessPoolExecutor(max_workers=jobs) as ex:
            futures = [ex.submit(_worker_undo_obj, w) for w in work]
            for fut in as_completed(futures):
                rel, n, err = fut.result()
                if err:
                    print(f"FAIL {rel}: {err}", file=sys.stderr, flush=True)
                    continue
                if n == 0:
                    continue
                total_pairs += n
                files_changed += 1
                if args.dry_run:
                    print(f"would revert {n} pair(s) in {rel}")
                else:
                    print(f"reverted {n} pair(s) in {rel}")

    if args.dry_run:
        print(
            f"OBJ (dry-run): {files_changed} file(s), {total_pairs} texture pair(s) would be reverted."
        )
    else:
        print(f"OBJ: {files_changed} file(s), {total_pairs} texture pair(s) reverted.")

    if args.delete_dds:
        candidates = collect_dds_to_delete(root)
        print(f"DDS cleanup: {len(candidates)} file(s) with matching PNG in same folder.")
        if args.dry_run:
            for dds in candidates:
                print(f"  would delete {dds.relative_to(root)}")
        else:
            del_workers = max(1, min(jobs * 2, 32, len(candidates) or 1))
            work = [(str(p.resolve()), root_s) for p in candidates]
            with ThreadPoolExecutor(max_workers=del_workers) as ex:
                futures = [ex.submit(_worker_unlink_dds, w) for w in work]
                for fut in as_completed(futures):
                    rel, err = fut.result()
                    if err:
                        print(f"  FAIL delete {rel}: {err}", file=sys.stderr, flush=True)
                    else:
                        print(f"  deleted {rel}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
