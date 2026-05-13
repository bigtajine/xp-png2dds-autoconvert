#!/usr/bin/env python3
"""
Fix X-Plane .obj files after normal-map PNGs were removed or you want PNG again:
  - Any TEXTURE / TEXTURE_LIT / TEXTURE_NORMAL / TEXTURE_DECAL line referencing
    *_NML.dds or *_NRM.dds becomes the same name with .png
  - Collapses mistaken pairs from earlier tooling:
      #TEXTURE		foo_NML.png
      TEXTURE		foo_NML.dds
    into a single active line:
      TEXTURE		foo_NML.png

Does not touch other .dds names.

Repeat --root for each pack you ran PNG-to-DDS on. Processing uses parallel workers
(--jobs, default min(CPU, 16)); use --jobs 1 for sequential output order.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path


TEXTURE_ANY = re.compile(
    r"^(?P<lead>\s*#?\s*)(?P<dir>TEXTURE(?:_LIT|_NORMAL|_DECAL)?)(?P<sep>\s+)(?P<file>\S+)\s*$",
    re.IGNORECASE,
)

_COMMENT_PNG = re.compile(
    r"^#(?P<dir>TEXTURE(?:_LIT|_NORMAL|_DECAL)?)(?P<sep>\s+)(?P<file>\S+\.png)\s*$",
    re.IGNORECASE,
)
_ACTIVE_DDS = re.compile(
    r"^(?P<dir>TEXTURE(?:_LIT|_NORMAL|_DECAL)?)(?P<sep>\s+)(?P<file>\S+\.dds)\s*$",
    re.IGNORECASE,
)


def is_nml_or_nrm_map_file(name: str) -> bool:
    n = name.casefold()
    return n.endswith("_nml.dds") or n.endswith("_nrm.dds")


def is_nml_or_nrm_png_file(name: str) -> bool:
    n = name.casefold()
    return n.endswith("_nml.png") or n.endswith("_nrm.png")


def dds_to_png_name(dds_name: str) -> str:
    if dds_name.casefold().endswith(".dds"):
        return dds_name[:-4] + ".png"
    return dds_name


def collapse_commented_nml_pair(lines: list[str]) -> tuple[list[str], int]:
    """Merge #TEXTURE ..._NML.png + TEXTURE ..._NML.dds -> one TEXTURE ..._NML.png."""
    out: list[str] = []
    i = 0
    fixed = 0
    while i < len(lines):
        line = lines[i]
        s = line.rstrip("\r\n")
        m1 = _COMMENT_PNG.match(s)
        if m1 and is_nml_or_nrm_png_file(m1.group("file")) and i + 1 < len(lines):
            m2 = _ACTIVE_DDS.match(lines[i + 1].rstrip("\r\n"))
            if m2:
                d1 = m1.group("dir").casefold()
                d2 = m2.group("dir").casefold()
                png = m1.group("file")
                dds = m2.group("file")
                if d1 == d2 and dds_to_png_name(dds).casefold() == png.casefold():
                    nl = "\r\n" if line.endswith("\r\n") else "\n"
                    core = f"{m1.group('dir')}{m1.group('sep')}{png}"
                    out.append(f"{core}{nl}")
                    i += 2
                    fixed += 1
                    continue
        out.append(line)
        i += 1
    return out, fixed


def replace_nml_dds_on_texture_lines(lines: list[str]) -> tuple[list[str], int]:
    out: list[str] = []
    changed = 0
    for line in lines:
        s = line.rstrip("\r\n")
        m = TEXTURE_ANY.match(s)
        if not m:
            out.append(line)
            continue
        f = m.group("file")
        if not is_nml_or_nrm_map_file(f):
            out.append(line)
            continue
        new_f = dds_to_png_name(f)
        nl = "\r\n" if line.endswith("\r\n") else "\n"
        new_line = f"{m.group('lead')}{m.group('dir')}{m.group('sep')}{new_f}{nl}"
        if new_line != line:
            changed += 1
        out.append(new_line)
    return out, changed


def fix_obj_text(text: str) -> tuple[str, int]:
    lines = text.splitlines(keepends=True)
    lines2, n1 = collapse_commented_nml_pair(lines)
    lines3, n2 = replace_nml_dds_on_texture_lines(lines2)
    new_text = "".join(lines3)
    return new_text, n1 + n2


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


def _default_jobs() -> int:
    n = os.cpu_count() or 4
    return max(1, min(n, 16))


def _worker_fix_nml_obj(job: tuple[str, str, bool]) -> tuple[str, str, int, str | None]:
    """
    Picklable worker (Windows spawn). Returns (root_tag, rel, change_count, error_or_None).
    """
    obj_s, root_s, dry_run = job
    obj = Path(obj_s)
    root = Path(root_s)
    root_tag = root.name or str(root)
    try:
        rel = str(obj.relative_to(root))
    except ValueError:
        rel = obj_s
    try:
        raw = obj.read_text(encoding="utf-8", errors="replace")
        new, n = fix_obj_text(raw)
        if n == 0:
            return (root_tag, rel, 0, None)
        if dry_run:
            return (root_tag, rel, n, None)
        obj.write_text(new, encoding="utf-8", newline="")
        return (root_tag, rel, n, None)
    except Exception as e:
        return (root_tag, rel, 0, str(e))


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--root",
        type=Path,
        action="append",
        dest="roots",
        metavar="DIR",
        required=True,
        help="Folder tree to scan; repeat --root for each pack (KPIT, Zibo, RG, FF757, ...)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would change; do not write files",
    )
    p.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=None,
        metavar="N",
        help=f"Parallel worker processes (default: {_default_jobs()}, use 1 for sequential)",
    )
    args = p.parse_args()
    jobs = args.jobs if args.jobs is not None else _default_jobs()
    if jobs < 1:
        print("--jobs must be >= 1", file=sys.stderr)
        return 2

    roots_in = [r.expanduser().resolve() for r in args.roots]
    seen_k: set[str] = set()
    roots: list[Path] = []
    for root in roots_in:
        k = str(root)
        if k not in seen_k:
            seen_k.add(k)
            roots.append(root)
        if not root.is_dir():
            print(f"Not a directory: {root}", file=sys.stderr)
            return 2

    work: list[tuple[str, str, bool]] = []
    for root in roots:
        for o in iter_objs(root):
            work.append((str(o.resolve()), str(root), args.dry_run))

    total_changes = 0
    files_touched = 0
    done = 0
    total = len(work)

    print(
        f"Scanning {total} .obj file(s) across {len(roots)} root(s), {jobs} job(s) ...",
        flush=True,
    )

    if jobs == 1 or total == 0:
        for job in work:
            tag, rel, n, err = _worker_fix_nml_obj(job)
            done += 1
            if err:
                print(f"  [{done}/{total}] FAIL [{tag}] {rel}: {err}", file=sys.stderr, flush=True)
                continue
            if n == 0:
                continue
            total_changes += n
            files_touched += 1
            if args.dry_run:
                print(f"  [{done}/{total}] would update [{tag}] {rel} ({n} change(s))", flush=True)
            else:
                print(f"  [{done}/{total}] updated [{tag}] {rel} ({n} change(s))", flush=True)
    else:
        with ProcessPoolExecutor(max_workers=jobs) as ex:
            futures = [ex.submit(_worker_fix_nml_obj, w) for w in work]
            for fut in as_completed(futures):
                done += 1
                tag, rel, n, err = fut.result()
                if err:
                    print(
                        f"  [{done}/{total}] FAIL [{tag}] {rel}: {err}",
                        file=sys.stderr,
                        flush=True,
                    )
                    continue
                if n == 0:
                    continue
                total_changes += n
                files_touched += 1
                if args.dry_run:
                    print(
                        f"  [{done}/{total}] would update [{tag}] {rel} ({n} change(s))",
                        flush=True,
                    )
                else:
                    print(
                        f"  [{done}/{total}] updated [{tag}] {rel} ({n} change(s))",
                        flush=True,
                    )

    mode = "Would touch" if args.dry_run else "Touched"
    print(
        f"{mode} {files_touched} .obj file(s), {total_changes} line change(s) total "
        f"({len(roots)} root(s)).",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
