"""«Exportar diagnóstico» de una ejecución (PF-006): un `.zip` para quien revise el caso.

Lleva la ejecución en JSON, su registro como texto y los archivos que la propia ejecución adjuntó
(por ejemplo el log de un `.msi`), solo si están dentro de la carpeta de datos y no son enormes. El
registro ya viene con los secretos redactados; nada se envía a ningún lado.
"""

from __future__ import annotations

import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from honey_support.domain.support import Run

MAX_ATTACHMENT = 20 * 1024**2


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def write_diagnostic(run: Run, data_root: Path) -> Path:
    folder = data_root / "salidas" / "diagnosticos"
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = folder / f"{stamp}_{run.tool.replace('.', '-')}_{run.id[:8]}.zip"
    log = "\n".join(f"{e.at:%Y-%m-%d %H:%M:%S} {e.level.value:7} {e.text}" for e in run.log)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "ejecucion.json",
            json.dumps(run.model_dump(mode="json", by_alias=True), ensure_ascii=False, indent=2),
        )
        archive.writestr("registro.txt", log)
        attached = [Path(ref.path) for ref in (run.result.files if run.result else [])]
        # Lo que la ejecución dejó en su propia carpeta de salidas (log de un .msi, capturas).
        outputs = data_root / "salidas"
        for own in outputs.glob(f"*_{run.id[:8]}") if outputs.is_dir() else []:
            attached.extend(p for p in own.rglob("*") if p.is_file())
        seen: set[str] = set()
        for index, path in enumerate(attached):
            key = str(path).casefold()
            if key in seen or not path.is_file() or not _inside(path, data_root):
                continue
            seen.add(key)
            if path.stat().st_size > MAX_ATTACHMENT:
                continue
            archive.write(path, f"adjuntos/{index:02d}_{path.name}")
    return target
