#!/usr/bin/env python3
"""
Convert PNG textures under an X-Plane folder to DDS and patch OBJs (comment .png line,
add .dds line below).

Normal maps must stay PNG (X-Plane / aircraft shading). This script never converts
normal-map PNGs to DDS or points OBJs at *_NML.dds by default. Skipped names include
typical *_NML / *_NRM / *_normal / *_norm stems, and any line using TEXTURE_NORMAL.
Use --include-normal-maps only if you intentionally want DDS normals (not recommended).

Texture encoding (--backend):
  auto (default)  Use Microsoft texconv (BC7) if found, else ImageMagick (DXT).
  texconv         BC7_UNORM via DirectXTex texconv (recommended for X-Plane 12).
  magick          DXT5 only via ImageMagick. Blocky vs BC7; use texconv when possible.

PNG conversion and OBJ patching run in parallel (--jobs) by default.
texconv: https://github.com/microsoft/DirectXTex/wiki/Texconv
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path


TEXTURE_LINE = re.compile(
    r"^(?P<prefix>\s*)(?P<directive>TEXTURE(?:_LIT|_NORMAL|_DECAL)?)(?P<sep>\s+)(?P<file>\S+\.png)\s*$",
    re.IGNORECASE,
)


_NORMAL_MAP_STEMS = ("_nml", "_nrm", "_normal", "_norm", "_nrml")


def is_normal_map_png_filename(filename: str) -> bool:
    """True if the PNG basename looks like a tangent-space or similar normal map."""
    if not filename.casefold().endswith(".png"):
        return False
    stem = Path(filename).stem.casefold()
    return any(stem.endswith(s) for s in _NORMAL_MAP_STEMS)


def is_normal_map_texture_directive(directive: str) -> bool:
    return directive.casefold() == "texture_normal"


_COMMENTED_PNG_TEX = re.compile(
    r"^#(?P<directive>TEXTURE(?:_LIT|_NORMAL|_DECAL)?)(?P<sep>\s+)(?P<file>\S+\.png)\s*$",
    re.IGNORECASE,
)
_ACTIVE_DDS_TEX = re.compile(
    r"^(?P<directive>TEXTURE(?:_LIT|_NORMAL|_DECAL)?)(?P<sep>\s+)(?P<file>\S+\.dds)\s*$",
    re.IGNORECASE,
)


def strip_wrong_normal_map_dds_pairs(text: str) -> tuple[str, int]:
    """
    If a prior run commented a normal-map .png and added a .dds line, collapse back to one
    active .png line. Matches normal-map filenames or TEXTURE_NORMAL directives.
    Returns (new_text, number of pairs repaired).
    """
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    repaired = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        m1 = _COMMENTED_PNG_TEX.match(line.rstrip("\r\n"))
        if (
            m1
            and i + 1 < len(lines)
            and (
                is_normal_map_png_filename(m1.group("file"))
                or is_normal_map_texture_directive(m1.group("directive"))
            )
        ):
            m2 = _ACTIVE_DDS_TEX.match(lines[i + 1].rstrip("\r\n"))
            if m2:
                d1 = m1.group("directive").casefold()
                d2 = m2.group("directive").casefold()
                png_name = m1.group("file")
                dds_name = m2.group("file")
                if (
                    d1 == d2
                    and (png_name[:-4] + ".dds").casefold() == dds_name.casefold()
                ):
                    nl = "\r\n" if line.endswith("\r\n") else "\n"
                    core = f"{m1.group('directive')}{m1.group('sep')}{png_name}"
                    out.append(f"{core}{nl}")
                    i += 2
                    repaired += 1
                    continue
        out.append(line)
        i += 1
    return "".join(out), repaired


def patch_obj_text(text: str, *, skip_tangent_normal_pngs: bool) -> tuple[str, int]:
    """Return (new_text, number of texture rows patched or normal pairs repaired)."""
    repaired = 0
    if skip_tangent_normal_pngs:
        text, repaired = strip_wrong_normal_map_dds_pairs(text)
    lines = text.splitlines(keepends=True)
    out: list[str] = []
    patched = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        m = TEXTURE_LINE.match(line.rstrip("\r\n"))
        if not m:
            out.append(line)
            i += 1
            continue
        if line.lstrip().startswith("#"):
            out.append(line)
            i += 1
            continue
        directive = m.group("directive")
        sep = m.group("sep")
        png_name = m.group("file")
        if skip_tangent_normal_pngs and (
            is_normal_map_png_filename(png_name)
            or is_normal_map_texture_directive(directive)
        ):
            out.append(line)
            i += 1
            continue
        dds_name = png_name[:-4] + ".dds"
        nl = "\r\n" if line.endswith("\r\n") else "\n"
        core = f"{directive}{sep}{png_name}"
        out.append(f"#{core}{nl}")
        out.append(f"{directive}{sep}{dds_name}{nl}")
        patched += 1
        i += 1
    return ("".join(out), patched + repaired)


def find_magick(explicit: Path | None) -> Path:
    if explicit and explicit.is_file():
        return explicit
    w = shutil.which("magick")
    if w:
        return Path(w)
    common = Path(r"C:\Program Files\ImageMagick-7.1.2-Q16-HDRI\magick.exe")
    if common.is_file():
        return common
    raise FileNotFoundError(
        "ImageMagick `magick` not found. Install ImageMagick or pass --magick path/to/magick.exe"
    )


def find_texconv(explicit: Path | None) -> Path | None:
    if explicit and explicit.is_file():
        return explicit
    w = shutil.which("texconv")
    if w:
        return Path(w)
    kits = Path(r"C:\Program Files (x86)\Windows Kits\10\bin")
    if kits.is_dir():
        for ver in sorted(kits.iterdir(), key=lambda p: p.name, reverse=True):
            if not ver.is_dir():
                continue
            for arch in ("x64", "x86"):
                cand = ver / arch / "texconv.exe"
                if cand.is_file():
                    return cand
    return None


def convert_png_to_dds(magick: Path, png: Path, dds: Path, *, force: bool) -> None:
    if dds.is_file() and not force and dds.stat().st_mtime >= png.stat().st_mtime:
        return
    dds.parent.mkdir(parents=True, exist_ok=True)
    # ImageMagick only writes DXT; DXT5 for all avoids DXT1's worse color banding.
    # Still 4x4 block compression; use --backend texconv for BC7 (X-Plane 12).
    cmd = [
        str(magick),
        str(png),
        "-define",
        "dds:compression=dxt5",
        str(dds),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()
        raise RuntimeError(f"magick failed ({png}): {err or r.returncode}")


def convert_png_to_dds_texconv(
    texconv: Path, png: Path, dds: Path, *, force: bool, fmt: str
) -> None:
    if dds.is_file() and not force and dds.stat().st_mtime >= png.stat().st_mtime:
        return
    dds.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        str(texconv),
        "-nologo",
        "-y",
        "-f",
        fmt,
        "-o",
        str(png.parent),
        str(png),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()
        raise RuntimeError(f"texconv failed ({png}): {err or r.returncode}")
    if not dds.is_file():
        raise RuntimeError(f"texconv reported success but DDS missing: {dds}")


def iter_pngs(root: Path) -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []
    for p in root.rglob("*"):
        if not p.is_file() or p.suffix.lower() != ".png":
            continue
        k = p.resolve()
        if k not in seen:
            seen.add(k)
            out.append(p)
    return sorted(out, key=lambda x: str(x).casefold())


def iter_pngs_for_dds(root: Path, *, include_normal_maps: bool) -> list[Path]:
    all_png = iter_pngs(root)
    if include_normal_maps:
        return all_png
    return [p for p in all_png if not is_normal_map_png_filename(p.name)]


def prune_tangent_normal_map_ddss(
    root: Path, *, dry_run: bool
) -> tuple[int, list[str]]:
    """Remove normal-map .dds when a matching PNG exists (cleanup after bad runs)."""
    removed = 0
    rels: list[str] = []
    for png in iter_pngs(root):
        if not is_normal_map_png_filename(png.name):
            continue
        dds = png.with_suffix(".dds")
        if not dds.is_file():
            continue
        rel = str(dds.relative_to(root))
        if dry_run:
            rels.append(rel)
            removed += 1
            continue
        dds.unlink()
        rels.append(rel)
        removed += 1
    return removed, rels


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


def _worker_convert_png(
    job: tuple[str, str, str, str, bool, str],
) -> tuple[str, str | None]:
    """job = (backend, tool_path, png_path, root_path, force, texconv_format)."""
    backend, tool_s, png_s, root_s, force, tex_fmt = job
    png = Path(png_s)
    root = Path(root_s)
    dds = png.with_suffix(".dds")
    rel = str(png.relative_to(root))
    try:
        if backend == "texconv":
            convert_png_to_dds_texconv(
                Path(tool_s), png, dds, force=force, fmt=tex_fmt or "BC7_UNORM"
            )
        else:
            convert_png_to_dds(Path(tool_s), png, dds, force=force)
        return (rel, None)
    except Exception as e:
        return (rel, str(e))


def _worker_patch_obj(
    job: tuple[str, str, bool, bool],
) -> tuple[str, int, str | None]:
    """Return (rel path, patch count, error or None). If dry_run and n>0, count only, no write."""
    obj_s, root_s, dry_run, skip_normals = job
    obj = Path(obj_s)
    root = Path(root_s)
    rel = str(obj.relative_to(root))
    try:
        raw = obj.read_text(encoding="utf-8", errors="replace")
        new, n = patch_obj_text(raw, skip_tangent_normal_pngs=skip_normals)
        if n == 0:
            return (rel, 0, None)
        if dry_run:
            return (rel, n, None)
        obj.write_text(new, encoding="utf-8", newline="")
        return (rel, n, None)
    except Exception as e:
        return (rel, 0, str(e))


def main() -> int:
    default_root = Path(
        r"C:\Users\Daniel\Desktop\X-Plane 12\Custom Scenery"
        r"\Rimco - KPIT - Pittsburgh International Airport Pennsylvania USA"
    )
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--root",
        type=Path,
        default=default_root,
        help=f"Custom scenery pack root (default: {default_root})",
    )
    p.add_argument("--magick", type=Path, default=None, help="Path to magick.exe")
    p.add_argument(
        "--backend",
        choices=("auto", "texconv", "magick"),
        default="auto",
        help="DDS encoder: texconv (BC7, best), magick (DXT5 only), auto prefers texconv",
    )
    p.add_argument(
        "--texconv",
        type=Path,
        default=None,
        help="Path to texconv.exe (Microsoft DirectXTex); auto-searched if omitted",
    )
    p.add_argument(
        "--texconv-format",
        default="BC7_UNORM",
        metavar="FMT",
        help="DirectX format passed to texconv (default: BC7_UNORM). Try BC3_UNORM if needed.",
    )
    p.add_argument(
        "--dry-run", action="store_true", help="Print actions only; do not write files"
    )
    p.add_argument("--skip-convert", action="store_true", help="Only patch .obj files")
    p.add_argument("--skip-obj", action="store_true", help="Only convert PNG to DDS")
    p.add_argument(
        "--force-dds",
        action="store_true",
        help="Regenerate DDS even if newer than source PNG",
    )
    p.add_argument(
        "--include-normal-maps",
        action="store_true",
        help="Also convert normal-map PNGs to DDS (default: off; normal maps must stay PNG for correct shading)",
    )
    p.add_argument(
        "--prune-normal-dds",
        action="store_true",
        help="Delete normal-map .dds files when matching PNG exists (same stems as skipped names)",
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
    root: Path = args.root.expanduser().resolve()
    if not root.is_dir():
        print(f"Root is not a directory: {root}", file=sys.stderr)
        return 2

    magick = find_magick(args.magick)
    texconv = find_texconv(args.texconv)

    if not args.skip_convert:
        if args.backend == "texconv" and texconv is None:
            print(
                "Backend texconv was requested but texconv.exe was not found. "
                "Install Windows 10 SDK (includes texconv) or add texconv to PATH, "
                "or pass --texconv path\\to\\texconv.exe -- see "
                "https://github.com/microsoft/DirectXTex/wiki/Texconv",
                file=sys.stderr,
            )
            return 2
        use_texconv = args.backend == "texconv" or (
            args.backend == "auto" and texconv is not None
        )
        if args.backend == "auto" and not use_texconv:
            print(
                "Note: Using ImageMagick DXT5 (blocky at fine detail). "
                "For sharp DDS in X-Plane 12, install texconv (DirectXTex or Windows 10 SDK) "
                "or pass --texconv path\\to\\texconv.exe. "
                "https://github.com/microsoft/DirectXTex/wiki/Texconv",
                file=sys.stderr,
                flush=True,
            )
    else:
        use_texconv = False

    skip_tangent_normal_pngs = not args.include_normal_maps
    all_png = iter_pngs(root)
    pngs = iter_pngs_for_dds(root, include_normal_maps=args.include_normal_maps)
    norm_skipped = len(all_png) - len(pngs)
    if not args.skip_convert:
        enc = (
            f"texconv {texconv} ({args.texconv_format})"
            if use_texconv
            else f"ImageMagick {magick} (DXT5)"
        )
        print(
            f"Found {len(pngs)} PNG file(s). Converting with {enc} ({jobs} job(s)) ...",
            flush=True,
        )
        if norm_skipped:
            print(
                f"  (Skipping {norm_skipped} normal-map PNG(s); they must stay PNG. Use --include-normal-maps to override.)",
                flush=True,
            )
        if args.dry_run:
            for i, png in enumerate(pngs, 1):
                rel = png.relative_to(root)
                print(f"  [{i}/{len(pngs)}] would convert {rel}", flush=True)
            print("(dry-run: no DDS files written)")
        elif jobs == 1:
            for i, png in enumerate(pngs, 1):
                rel = png.relative_to(root)
                try:
                    dds = png.with_suffix(".dds")
                    if use_texconv:
                        assert texconv is not None
                        convert_png_to_dds_texconv(
                            texconv,
                            png,
                            dds,
                            force=args.force_dds,
                            fmt=args.texconv_format,
                        )
                    else:
                        convert_png_to_dds(
                            magick, png, dds, force=args.force_dds
                        )
                    print(f"  [{i}/{len(pngs)}] OK {rel}", flush=True)
                except Exception as e:
                    print(f"  [{i}/{len(pngs)}] FAIL {rel}: {e}", file=sys.stderr, flush=True)
        else:
            root_s = str(root)
            backend = "texconv" if use_texconv else "magick"
            tool_s = str(texconv) if use_texconv else str(magick)
            tex_fmt = args.texconv_format if use_texconv else ""
            work = [
                (backend, tool_s, str(p.resolve()), root_s, args.force_dds, tex_fmt)
                for p in pngs
            ]
            done = 0
            total = len(work)
            with ProcessPoolExecutor(max_workers=jobs) as ex:
                futures = [ex.submit(_worker_convert_png, w) for w in work]
                for fut in as_completed(futures):
                    done += 1
                    rel, err = fut.result()
                    if err:
                        print(
                            f"  [{done}/{total}] FAIL {rel}: {err}",
                            file=sys.stderr,
                            flush=True,
                        )
                    else:
                        print(f"  [{done}/{total}] OK {rel}", flush=True)
    else:
        print("Skipping PNG->DDS (--skip-convert).")

    if args.prune_normal_dds:
        n_prune, rels = prune_tangent_normal_map_ddss(root, dry_run=args.dry_run)
        if args.dry_run:
            print(
                f"Would prune {n_prune} normal-map .dds file(s) (PNG required for those).",
                flush=True,
            )
        else:
            print(
                f"Pruned {n_prune} normal-map .dds file(s) (PNG required for those).",
                flush=True,
            )
        for rel in rels[:50]:
            print(f"  {rel}", flush=True)
        if len(rels) > 50:
            print(f"  ... and {len(rels) - 50} more", flush=True)

    # objs = iter_objs(root)
    # if not args.skip_obj:
    #     print(f"Scanning {len(objs)} OBJ file(s) ({jobs} job(s)) ...", flush=True)
    #     obj_changed = 0
    #     obj_lines = 0
    #     if jobs == 1:
    #         for obj in objs:
    #             raw = obj.read_text(encoding="utf-8", errors="replace")
    #             new, n = patch_obj_text(
    #                 raw, skip_tangent_normal_pngs=skip_tangent_normal_pngs
    #             )
    #             if n == 0 and new == raw:
    #                 continue
    #             obj_lines += n
    #             rel = obj.relative_to(root)
    #             if args.dry_run:
    #                 print(f"  would patch {rel} ({n} texture line(s))", flush=True)
    #                 obj_changed += 1
    #                 continue
    #             if new != raw:
    #                 obj.write_text(new, encoding="utf-8", newline="")
    #                 print(f"  patched {rel} ({n} texture line(s))", flush=True)
    #                 obj_changed += 1
    #     else:
    #         root_s = str(root)
    #         work = [
    #             (str(o.resolve()), root_s, args.dry_run, skip_tangent_normal_pngs)
    #             for o in objs
    #         ]
    #         with ProcessPoolExecutor(max_workers=jobs) as ex:
    #             futures = [ex.submit(_worker_patch_obj, w) for w in work]
    #             for fut in as_completed(futures):
    #                 rel, n, err = fut.result()
    #                 if err:
    #                     print(f"  FAIL {rel}: {err}", file=sys.stderr, flush=True)
    #                     continue
    #                 if n == 0:
    #                     continue
    #                 obj_lines += n
    #                 obj_changed += 1
    #                 if args.dry_run:
    #                     print(f"  would patch {rel} ({n} texture line(s))", flush=True)
    #                 else:
    #                     print(f"  patched {rel} ({n} texture line(s))", flush=True)
    #     print(
    #         f"OBJ summary: {obj_changed} file(s), {obj_lines} texture row pair(s).",
    #         flush=True,
    #     )
    #     if args.dry_run and obj_changed:
    #         print("(dry-run: no OBJ files written)")
    # else:
    #     print("Skipping OBJ updates (--skip-obj).")

    print("Skipping OBJ updates (commented out; X-Plane auto-selects textures).", flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
