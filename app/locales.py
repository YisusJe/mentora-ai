"""Which UI languages exist: one JSON file per language in web/locales/ (besides index.json)."""
from __future__ import annotations

from pathlib import Path


def available_locales(web_dir: Path) -> tuple[str, ...]:
    """Sorted locale codes found in <web_dir>/locales; read on every call, so a new file needs no restart."""
    folder = Path(web_dir) / "locales"
    if not folder.is_dir():
        return ()
    return tuple(sorted(p.stem for p in folder.glob("*.json") if p.stem != "index"))
