# xp-png2dds-autoconvert

Small Python helpers for **X-Plane 11/12** scenery and aircraft: batch-convert PNG textures to DDS, update `.obj` texture lines, and undo or repair mistakes (especially around **normal maps**, which should usually stay PNG).

No third-party Python packages are required (stdlib only). Conversion uses external tools on your machine.

## Prerequisites

- **Python 3.10+** (uses modern type hints).
- For PNG → DDS you need at least one of:
  - **[texconv](https://github.com/microsoft/DirectXTex/wiki/Texconv)** (recommended): BC7, good for X-Plane 12. Often installed with the **Windows 10/11 SDK**; the main script also searches under `Program Files (x86)\Windows Kits\10\bin\...\texconv.exe`.
  - **ImageMagick 7** (`magick` on PATH, or pass `--magick` to `magick.exe`): writes **DXT5** DDS only (coarser than BC7). Used when `--backend magick` or when `--backend auto` and texconv is not found.

Always try a **`--dry-run`** first on a copy of your pack until you are happy with the result.

---

## 1. `convert_scenery_png_to_dds.py` — convert PNGs and patch OBJs

Recursively under `--root`:

1. Converts eligible `.png` files to sibling `.dds` files (same folder, same basename).
2. Edits each `.obj`: for each active `TEXTURE` / `TEXTURE_LIT` / `TEXTURE_NORMAL` / `TEXTURE_DECAL` line that points at a `.png`, it comments the PNG line and adds the same directive with the matching `.dds` name below.

**Normal maps:** By default, PNGs whose names look like normal maps (`*_NML`, `*_NRM`, `*_normal`, `*_norm`, `*_nrml`, etc.) and any `TEXTURE_NORMAL` line are **not** converted and **not** switched to DDS—X-Plane shading expects those as PNG unless you know what you are doing. Use `--include-normal-maps` only if you intentionally want DDS normals.

### Typical usage

```powershell
python convert_scenery_png_to_dds.py --root "C:\Path\To\Your\Custom Scenery\Some Airport Pack"
```

The script’s built-in default `--root` may point at another machine’s path; **always pass `--root`** for your install.

### Useful options

| Option | Meaning |
|--------|---------|
| `--dry-run` | Print what would happen; no DDS writes, no OBJ writes. |
| `--backend auto` | Default: texconv if found, else ImageMagick DXT5. |
| `--backend texconv` | Force BC7 (or `--texconv-format`, e.g. `BC3_UNORM`). |
| `--backend magick` | Force ImageMagick DXT5. |
| `--texconv` *path* | Explicit `texconv.exe` if not on PATH. |
| `--magick` *path* | Explicit `magick.exe`. |
| `--skip-convert` | Only patch OBJs (no PNG→DDS). |
| `--skip-obj` | Only convert PNGs (no OBJ edits). |
| `--force-dds` | Regenerate DDS even if newer than the PNG. |
| `--prune-normal-dds` | Delete mistaken `*_NML.dds` / similar when a matching normal-map PNG exists. |
| `-j N` / `--jobs N` | Parallel workers (default caps at 16). Use `-j 1` for sequential logs. |

### After a bad run on normals

If normal maps were incorrectly converted, use `--prune-normal-dds` (and/or `fix_nml_dds_to_png_objs.py` below) to clean OBJ references and stray DDS files.

---

## 2. `undo_png_to_dds.py` — revert OBJ edits (and optional DDS delete)

Reverses the pattern introduced by the converter: adjacent

```text
#TEXTURE   foo.png
TEXTURE    foo.dds
```

becomes a single active `TEXTURE   foo.png` line again.

```powershell
python undo_png_to_dds.py --root "C:\Path\To\Pack" --dry-run
python undo_png_to_dds.py --root "C:\Path\To\Pack"
```

Optional: **`--delete-dds`** removes each `.dds` file that sits next to a same-stem `.png` in the same folder (cleanup after full revert). Combine with `--dry-run` to preview deletes.

---

## 3. `fix_nml_dds_to_png_objs.py` — point NML/NRM OBJ lines back to PNG

For OBJ lines that reference **`_NML.dds`** or **`_NRM.dds`**, rewrites them to the matching **`.png`** names. Also collapses mistaken `#..._NML.png` + `..._NML.dds` pairs into one active PNG line. Other DDS names are left alone.

Repeat **`--root`** for each tree you want scanned (e.g. several aircraft `objects` folders):

```powershell
python fix_nml_dds_to_png_objs.py --root "C:\...\Custom Scenery\Airport" --root "C:\...\Aircraft\SomePlane\objects" --dry-run
```

---

## 4. `list_normal_dds_files.py` — local inventory helper

Prints paths of existing `*_NML.dds` and `*_NRM.dds` files under hardcoded roots in the script. **Edit the `ROOTS` list** at the top of the file to match your X-Plane paths, then run:

```powershell
python list_normal_dds_files.py
```

---

## Safety tips

- Work on a **copy** of a payware or large pack until you trust the workflow.
- Use **`--dry-run`** on convert, undo, and fix scripts before writing.
- Keep backups or use version control for packs you maintain yourself.
