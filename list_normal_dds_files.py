"""Print paths of *_NML.dds and *_NRM.dds under known pack roots (on-disk files only)."""
from __future__ import annotations

from pathlib import Path

ROOTS = [
    Path(r"C:\Users\Daniel\Desktop\X-Plane 12\Custom Scenery\Rimco - KPIT - Pittsburgh International Airport Pennsylvania USA"),
    Path(r"C:\Users\Daniel\Desktop\X-Plane 12\Aircraft\RG\objects"),
    Path(r"C:\Users\Daniel\Desktop\X-Plane 12\Aircraft\Rotate\MD-80\objects"),
    Path(r"C:\Users\Daniel\Desktop\X-Plane 12\Aircraft\Zibo\737-800\objects"),
    Path(r"C:\Users\Daniel\Desktop\X-Plane 12\Aircraft\FlightFactor\757\objects"),
    Path(r"C:\Users\Daniel\Desktop\X-Plane 12\Aircraft\FlightFactor\767\objects"),
    Path(r"C:\Users\Daniel\Desktop\X-Plane 12\Aircraft\LevelUp\737NG Series\objects"),
]


def main() -> None:
    hits: list[Path] = []
    for root in ROOTS:
        if not root.is_dir():
            print("MISSING:", root)
            continue
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            n = p.name.casefold()
            if n.endswith("_nml.dds") or n.endswith("_nrm.dds"):
                hits.append(p)
    hits.sort(key=lambda x: str(x).casefold())
    print(f"{len(hits)} file(s) matching *_NML.dds or *_NRM.dds\n")
    for p in hits:
        print(p)


if __name__ == "__main__":
    main()
