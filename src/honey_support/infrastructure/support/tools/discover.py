"""«Buscar instaladores» (PF-008): recorre la carpeta de instaladores y propone pasos. Solo lee.

Clasifica cada archivo (instalador, paquete, transformación MST, configuración de Office, script),
reconoce la tecnología de cada `.exe` por sus bytes y sugiere los argumentos documentados. Nunca
ejecuta nada, y una carpeta con varios instaladores no se resuelve sola: cada uno es un candidato
que el técnico elige.
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from honey_support.application.support.ports import SupportEnvironment, ToolContext
from honey_support.domain.installer_profiles import (
    PROFILES,
    SCAN_BYTES,
    OfficeConfigError,
    looks_like_office_config,
    parse_office_config,
    technology,
)
from honey_support.domain.packages import PACKAGE_SUFFIXES, SCRIPT_SUFFIXES
from honey_support.domain.support import Tone, ToolResult

from ..base import Params, check, col, fact, table

MAX_FILES = 5000
MAX_DEPTH = 6
TIME_LIMIT_S = 60.0

KIND_LABELS = {
    "installer": "Instalador",
    "package": "Paquete (se revisa y extrae aparte)",
    "office": "Office Deployment Tool",
    "transform": "Transformación MSI (.mst)",
    "patch": "Revisión MSI (.msp)",
    "office_xml": "Configuración de Office",
    "script": "Script (paso «command» con su intérprete)",
}


@dataclass
class Candidate:
    file: str  # relativo a la carpeta de instaladores, con «\»
    kind: str
    tech: str | None = None
    args: str = ""
    note: str = ""
    step: dict[str, Any] | None = None
    variant: str = ""  # el XML, cuando un mismo setup.exe de Office tiene varios

    def row(self) -> dict[str, Any]:
        profile = PROFILES.get(self.tech or "")
        return {
            "key": f"{self.file}|{self.variant}",
            "file": self.file,
            "kind": KIND_LABELS[self.kind],
            "tech": profile.label if profile else "",
            "args": self.args,
            "note": self.note,
            "step": json.dumps(self.step, ensure_ascii=False) if self.step else "",
        }


def _step_id(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    return slug or "instalar"


def _install_step(file: str, title: str, args: str) -> dict[str, Any]:
    return {
        "id": _step_id(Path(file).stem),
        "kind": "install",
        "title": title,
        "params": {"file": file, **({"args": args} if args else {})},
    }


def _read_head(path: Path, size: int = SCAN_BYTES) -> bytes:
    try:
        with path.open("rb") as handle:
            return handle.read(size)
    except OSError:
        return b""


def walk(base: Path, ctx: ToolContext | None) -> tuple[list[Path], bool]:
    """Archivos bajo `base`, con límites de profundidad, cantidad y tiempo. (archivos, recortado)."""
    found: list[Path] = []
    deadline = time.monotonic() + TIME_LIMIT_S
    stack: list[tuple[Path, int]] = [(base, 0)]
    while stack:
        if ctx is not None:
            ctx.cancel.raise_if_cancelled()
        folder, depth = stack.pop()
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name.casefold())
        except OSError:
            continue
        for entry in entries:
            if len(found) >= MAX_FILES or time.monotonic() > deadline:
                return found, True
            try:
                if entry.is_dir(follow_symlinks=False):
                    if depth + 1 <= MAX_DEPTH:
                        stack.append((Path(entry.path), depth + 1))
                elif entry.is_file(follow_symlinks=False):
                    found.append(Path(entry.path))
            except OSError:
                continue
    return found, False


def classify(base: Path, files: list[Path]) -> list[Candidate]:
    by_folder: dict[Path, list[Path]] = {}
    for path in files:
        by_folder.setdefault(path.parent, []).append(path)
    candidates: list[Candidate] = []
    for _folder, items in sorted(by_folder.items(), key=lambda kv: str(kv[0]).casefold()):
        names = {p.name.casefold(): p for p in items}
        transforms = [p for p in items if p.suffix.lower() == ".mst"]
        office_xml: list[tuple[Path, str]] = []
        for path in items:
            if path.suffix.lower() != ".xml":
                continue
            data = _read_head(path, 256 * 1024 + 1)
            if not looks_like_office_config(data):
                continue
            try:
                office_xml.append((path, parse_office_config(data).describe()))
            except OfficeConfigError as error:
                office_xml.append((path, f"No se puede usar: {error}"))
        odt = names.get("setup.exe") if office_xml else None
        for path in items:
            rel = str(path.relative_to(base)).replace("/", "\\")
            suffix = path.suffix.lower()
            if suffix == ".msi":
                args = ""
                note = PROFILES["msi"].note
                if len(transforms) == 1:
                    args = f'TRANSFORMS="{transforms[0].name}"'
                    note = f"Con la transformación {transforms[0].name} de la misma carpeta"
                elif transforms:
                    note = "Hay varias transformaciones .mst: indique cuál en TRANSFORMS"
                candidates.append(
                    Candidate(
                        rel,
                        "installer",
                        "msi",
                        args,
                        note,
                        _install_step(rel, f"Instalar {path.stem}", args),
                    )
                )
            elif suffix == ".exe" and path == odt:
                for xml, described in office_xml:
                    args = f'/configure "{xml.name}"'
                    candidates.append(
                        Candidate(
                            rel,
                            "office",
                            "odt",
                            args,
                            f"{xml.name}: {described}",
                            _install_step(rel, f"Instalar Office ({xml.stem})", args),
                            xml.name,
                        )
                    )
            elif suffix == ".exe":
                tech = technology(_read_head(path))
                profile = PROFILES.get(tech or "")
                args = profile.args if profile else ""
                note = (
                    (profile.note + "; " if profile and profile.note else "")
                    + "Argumentos sugeridos por la tecnología: confírmelos con el fabricante"
                    if profile
                    else "Tecnología no reconocida: indique los argumentos del fabricante"
                )
                candidates.append(
                    Candidate(
                        rel,
                        "installer",
                        tech,
                        args,
                        note,
                        _install_step(rel, f"Instalar {path.stem}", args),
                    )
                )
            elif suffix in PACKAGE_SUFFIXES:
                candidates.append(
                    Candidate(
                        rel,
                        "package",
                        None,
                        "",
                        "Revíselo con «Revisar un paquete de instalación»",
                        _install_step(rel, f"Instalar {path.stem}", ""),
                    )
                )
            elif suffix == ".msp":
                candidates.append(Candidate(rel, "patch", "msi", "", "Se aplica con msiexec /p"))
            elif suffix == ".mst":
                candidates.append(Candidate(rel, "transform", "msi", "", "Se usa con su .msi"))
            elif suffix == ".xml" and any(x == path for x, _ in office_xml):
                described = next(d for x, d in office_xml if x == path)
                candidates.append(Candidate(rel, "office_xml", "odt", "", described))
            elif suffix in SCRIPT_SUFFIXES:
                candidates.append(Candidate(rel, "script", None, "", "No se ejecuta solo"))
    return candidates


def ambiguous_folders(base: Path, candidates: list[Candidate]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for item in candidates:
        if item.kind in ("installer", "office"):
            folder = str(Path(item.file).parent)
            counts[folder] = counts.get(folder, 0) + 1
    return [(f if f != "." else str(base.name), n) for f, n in counts.items() if n > 1]


def installer_rows(env: SupportEnvironment) -> list[dict[str, Any]]:
    """Los candidatos de toda la carpeta de instaladores, para el editor de procesos."""
    base = (env.data_root / "instaladores").resolve()
    if not base.is_dir():
        return []
    files, _truncated = walk(base, None)
    return [c.row() for c in classify(base, files) if c.step]


def discover(params: Params, ctx: ToolContext) -> ToolResult:
    base = (ctx.env.data_root / "instaladores").resolve()
    sub = str(params.get("folder") or "").strip().strip("\\/")
    root = (base / sub).resolve() if sub else base
    if root != base and base not in root.parents:
        raise ValueError("La carpeta debe estar dentro de HoneySupport-datos\\instaladores")
    if not root.is_dir():
        raise ValueError(f"No existe la carpeta {root}")
    files, truncated = walk(root, ctx)
    candidates = classify(base, files)
    ambiguous = ambiguous_folders(base, candidates)
    installers = [c for c in candidates if c.kind in ("installer", "office", "package")]
    return ToolResult(
        summary=[
            fact("Carpeta", str(root)),
            fact("Archivos revisados", str(len(files))),
            fact("Candidatos", str(len(installers)), Tone.OK if installers else Tone.NEUTRAL),
        ],
        checks=[
            check(
                "Recorrido completo",
                not truncated,
                None
                if not truncated
                else f"Se detuvo en {len(files)} archivos o {TIME_LIMIT_S:.0f} s: elija una "
                "subcarpeta",
                warn=True,
            ),
            check(
                "Un instalador por carpeta",
                not ambiguous,
                "; ".join(f"{f}: {n} instaladores, elija cuál" for f, n in ambiguous[:5])
                if ambiguous
                else None,
                warn=True,
            ),
            check(
                "Nada se ejecutó",
                True,
                "Solo se leyeron nombres y cabeceras; cada paso propuesto se revisa antes de "
                "ejecutar el proceso",
            ),
        ],
        tables=[
            table(
                "candidatos",
                "Instaladores y recursos",
                [
                    col("file", "Archivo"),
                    col("kind", "Tipo"),
                    col("tech", "Tecnología", priority=2),
                    col("args", "Argumentos sugeridos", priority=2),
                    col("note", "Nota", priority=3),
                    col("step", "Paso para el proceso (JSON)", priority=3),
                ],
                [c.row() for c in candidates],
                "key",
            )
        ],
    )
