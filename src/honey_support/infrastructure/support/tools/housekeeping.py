"""«Limpiar el historial de Honey Support» (PF-011): solo lo propio, con vista previa.

Se borra únicamente lo que Honey Support escribió y ya no se usa:

- registros de acciones terminadas (`acciones`), por antigüedad, estado y herramienta;
- carpetas de preparación de paquetes (`preparacion`) que ningún proceso pendiente usa;
- archivos de `salidas` (capturas, informes) por antigüedad.

Nunca se tocan las acciones en curso, los procesos sin terminar, las definiciones, los
instaladores, los respaldos, los inventarios ni ningún registro de Windows. Antes de borrar se
puede exportar un `.zip` con los registros elegidos; la limpieza queda registrada como una acción
más.
"""

from __future__ import annotations

import shutil
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from honey_support.application.support.ports import SupportEnvironment, ToolContext
from honey_support.application.support.procedures import ProcedureService
from honey_support.domain.procedures import StepKind, StepState
from honey_support.domain.support import Check, CheckStatus, Risk, RunStatus, ToolResult

from ..base import Params, SupportTool, choice, fact, flag, number, step, tool
from ..journal import FileRunJournal
from ..packages import STAGING

CATEGORY = "Datos de Honey Support"
_STATUSES = {
    "finished": (RunStatus.SUCCEEDED, RunStatus.PARTIAL, RunStatus.FAILED, RunStatus.CANCELLED),
    "problems": (RunStatus.PARTIAL, RunStatus.FAILED, RunStatus.CANCELLED),
}


@dataclass
class Selection:
    runs: list[tuple[Path, str]] = field(default_factory=list)  # (archivo, id)
    staging: list[Path] = field(default_factory=list)
    outputs: list[Path] = field(default_factory=list)
    protected: list[str] = field(default_factory=list)  # qué se respetó y por qué

    @property
    def bytes(self) -> int:
        total = sum(_size(p) for p, _ in self.runs)
        return total + sum(_tree_size(p) for p in [*self.staging, *self.outputs])


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _tree_size(path: Path) -> int:
    if path.is_file():
        return _size(path)
    return sum(_size(p) for p in path.rglob("*") if p.is_file())


def _mb(value: int) -> str:
    return f"{value / 1024**2:.1f} MB"


def _mtime(path: Path) -> datetime | None:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC)
    except OSError:
        return None


def _old(path: Path, cutoff: datetime) -> bool:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, UTC) < cutoff
    except OSError:
        return False


def select(params: Params, env: SupportEnvironment, service: ProcedureService) -> Selection:
    days = max(0, int(params.get("days") or 0))
    cutoff = datetime.now(UTC) - timedelta(days=days)
    chosen = Selection()
    if params.get("actions", True):
        statuses = _STATUSES[str(params.get("status") or "finished")]
        only = str(params.get("tool") or "").strip()
        for path, run in FileRunJournal(lambda: env.data_root).records():
            if run.status is RunStatus.RUNNING:
                chosen.protected.append(f"{run.title}: en curso")
                continue
            if run.status not in statuses or run.started_at >= cutoff:
                continue
            if only and run.tool != only:
                continue
            chosen.runs.append((path, run.id))
    if params.get("staging", True):
        in_use = _staging_in_use(service)
        folder = env.data_root / STAGING
        for item in sorted(folder.iterdir()) if folder.is_dir() else []:
            if not item.is_dir():
                continue
            stem = item.name.rsplit("-", 1)[0].casefold()
            if stem in in_use:
                chosen.protected.append(f"{item.name}: lo usa un proceso sin terminar")
                continue
            if _old(item, cutoff):
                chosen.staging.append(item)
    if params.get("outputs", False):
        folder = env.data_root / "salidas"
        for item in sorted(folder.iterdir()) if folder.is_dir() else []:
            # Cada ejecución deja sus salidas en su propia subcarpeta.
            stamps = [t for p in [item, *item.rglob("*")] if (t := _mtime(p)) is not None]
            newest = max(stamps, default=None)
            if newest is not None and newest < cutoff:
                chosen.outputs.append(item)
    return chosen


def _staging_in_use(service: ProcedureService) -> set[str]:
    """Nombre (sin extensión) de cada paquete que un proceso sin terminar todavía instalará."""
    used: set[str] = set()
    for run in service.runs(500):
        if run.finished:
            continue
        try:
            procedure = service.procedure_of(run)
        except LookupError:
            continue
        for item in procedure.steps:
            if item.kind is not StepKind.INSTALL:
                continue
            if run.record(item.id).state in (StepState.OK, StepState.SKIPPED):
                continue
            name = Path(str(item.params.get("file") or "")).stem
            used.add("".join(c if c.isalnum() or c in "-_." else "_" for c in name)[:40].casefold())
    return used


def _review(
    params: Params, env: SupportEnvironment, service: ProcedureService
) -> tuple[str | None, list[Check], bool]:
    chosen = select(params, env, service)
    checks = [
        Check(
            label="Registros de acciones",
            status=CheckStatus.INFO,
            detail=f"{len(chosen.runs)} se borran",
        ),
        Check(
            label="Preparación de paquetes",
            status=CheckStatus.INFO,
            detail=f"{len(chosen.staging)} carpetas se borran",
        ),
        Check(label="Salidas", status=CheckStatus.INFO, detail=f"{len(chosen.outputs)} archivos"),
    ]
    if chosen.protected:
        checks.append(
            Check(
                label="Se respetan",
                status=CheckStatus.INFO,
                detail="; ".join(chosen.protected[:8]),
            )
        )
    total = len(chosen.runs) + len(chosen.staging) + len(chosen.outputs)
    if not total:
        return "No hay nada que limpiar con estos filtros.", checks, False
    return (
        f"Se borran {total} elementos propios de Honey Support ({_mb(chosen.bytes)}). "
        "Respaldos, inventarios, instaladores, procesos y lo que está en curso no se tocan.",
        checks,
        False,
    )


def _export(selection: Selection, ctx: ToolContext) -> Path | None:
    if not selection.runs:
        return None
    target = ctx.output_path(f"historial-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.zip")
    target.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, _ in selection.runs:
            ctx.cancel.raise_if_cancelled()
            archive.write(path, path.name)
    return target


def _run(params: Params, ctx: ToolContext, service: ProcedureService) -> ToolResult:
    chosen = select(params, ctx.env, service)
    freed = chosen.bytes
    exported = _export(chosen, ctx) if params.get("export") else None
    if exported:
        ctx.info(f"Exportado a {exported}")
    removed = FileRunJournal(lambda: ctx.env.data_root).forget({i for _, i in chosen.runs})
    failed: list[str] = []
    for folder in chosen.staging:
        ctx.cancel.raise_if_cancelled()
        shutil.rmtree(folder, onexc=lambda _f, p, _e: failed.append(Path(p).name))
    for item in chosen.outputs:
        try:
            if item.is_dir():
                shutil.rmtree(item)
            else:
                item.unlink()
        except OSError:
            failed.append(item.name)
    ctx.info(
        f"Limpieza: {removed} registros, {len(chosen.staging)} preparaciones, "
        f"{len(chosen.outputs)} salidas"
    )
    checks = [
        Check(
            label="Registros de acciones",
            status=CheckStatus.OK if removed == len(chosen.runs) else CheckStatus.WARN,
            detail=f"{removed} de {len(chosen.runs)} borrados; el índice del historial se rehízo",
        ),
        Check(
            label="Preparación y salidas",
            status=CheckStatus.WARN if failed else CheckStatus.OK,
            detail=("No se pudieron borrar: " + ", ".join(failed[:5]))
            if failed
            else f"{len(chosen.staging)} preparaciones y {len(chosen.outputs)} salidas borradas",
        ),
    ]
    return ToolResult(
        summary=[
            fact("Liberado", _mb(freed)),
            fact("Exportado", str(exported) if exported else "No"),
        ],
        checks=checks,
        verified=not failed and removed == len(chosen.runs),
    )


def cleanup_tools(service: ProcedureService) -> list[SupportTool]:
    return [
        SupportTool(
            tool(
                "history.cleanup",
                CATEGORY,
                "Limpiar el historial de Honey Support",
                "Borra registros de acciones terminadas, carpetas de preparación de paquetes que "
                "ya no se usan y salidas antiguas, con vista previa. Nunca toca respaldos, "
                "inventarios, instaladores, procesos sin terminar ni registros de Windows.",
                Risk.CHANGE,
                params=[
                    number("days", "Más antiguos que (días)", default=30),
                    choice(
                        "status",
                        "Acciones",
                        [("finished", "Todas las terminadas"), ("problems", "Solo con problemas")],
                    ),
                    flag("actions", "Registros de acciones", default=True),
                    flag("staging", "Preparación de paquetes", default=True),
                    flag("outputs", "Salidas (capturas, informes)"),
                    flag("export", "Exportar a un .zip antes de borrar", default=True),
                ],
                action="Limpiar",
            ),
            lambda _p, _e: [
                step("Elegir lo propio que cumple los filtros (vista previa)"),
                step("Exportar los registros elegidos a salidas, si se marcó"),
                step("Borrar y rehacer el índice del historial"),
            ],
            lambda p, c: _run(p, c, service),
            review=lambda p, e: _review(p, e, service),
            backup="Si lo marca, los registros se exportan a un .zip en salidas antes de borrarse.",
        )
    ]
