"""Procesos de instalación: definiciones versionadas (plantillas o propias) y su ejecución.

La secuencia es regla de aplicación: los pasos se recorren en orden, los hechos u omitidos no se
repiten, un paso manual o un reinicio detiene la ejecución hasta que el técnico lo marque, un paso
obligatorio que falla la detiene, uno opcional que falla queda omitido con su motivo, y la
ejecución termina cuando todos los pasos están hechos u omitidos. Cada cambio se guarda al
instante para poder reanudar.

El técnico solo confirma lo que le toca: un paso manual o un reinicio, y solo el que sigue. Un
paso automático se cumple ejecutándolo (o se omite, y queda dicho que lo omitió el técnico).
Una ejecución terminada no admite más cambios, y solo se reanuda en el equipo donde empezó, con la
definición exacta con la que empezó.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import ValidationError

from honey_support.application.ports import CollectionCancelled
from honey_support.domain.procedures import (
    MANUAL_KINDS,
    TEMPLATES,
    Procedure,
    ProcedureRun,
    ProcedureStatus,
    ProcedureStep,
    StepRecord,
    StepState,
)
from honey_support.domain.support import Check, PlanStep

from .ports import SupportEnvironment, ToolContext

_WAITS_FOR_TECHNICIAN = MANUAL_KINDS


class ProcedureNotFound(LookupError):
    pass


class StepBlocked(RuntimeError):
    """Un control de seguridad retuvo el paso (cuarentena, directiva, WDAC). Detiene el proceso
    aunque el paso sea opcional y no se reintenta solo: lo resuelve quien administra ese control."""


class InvalidProcedureAction(ValueError):
    """Lo pedido no corresponde al estado de la ejecución; el mensaje dice qué hacer."""


class ProcedureStore(Protocol):
    def saved(self) -> list[Procedure]:
        """La última versión guardada de cada proceso."""
        ...

    def versions(self, slug: str) -> list[Procedure]: ...

    def save(self, procedure: Procedure) -> Procedure: ...

    def remove(self, slug: str) -> int: ...

    def save_run(self, run: ProcedureRun) -> None: ...

    def run(self, run_id: str) -> ProcedureRun | None: ...

    def runs(self, limit: int) -> list[ProcedureRun]: ...


class StepExecutor(Protocol):
    """Ejecuta un paso automático y dice si se cumplió, con un detalle legible."""

    def execute(self, step: ProcedureStep, ctx: ToolContext) -> tuple[bool, str]: ...


# Lo que el adaptador aporta sin que la aplicación lo conozca: los pasos con su comando
# equivalente y las comprobaciones previas de un borrador, y los instaladores de la carpeta.
Inspector = Callable[[Procedure, SupportEnvironment], tuple[list[PlanStep], list[Check]]]
Finder = Callable[[SupportEnvironment], list[dict[str, Any]]]


@dataclass
class ProcedurePreview:
    """Un borrador revisado sin guardarlo: errores por campo o los pasos y lo que los impediría."""

    errors: list[tuple[str, str]] = field(default_factory=list)  # (campo, motivo)
    steps: list[PlanStep] = field(default_factory=list)
    checks: list[Check] = field(default_factory=list)


_MANAGED = {"version", "template", "saved_at", "savedAt"}


class ProcedureService:
    def __init__(self, store: ProcedureStore) -> None:
        self._store = store
        self._inspector: Inspector | None = None
        self._finder: Finder | None = None

    def attach(self, inspector: Inspector, finder: Finder) -> None:
        self._inspector = inspector
        self._finder = finder

    def preview(self, document: Mapping[str, Any], env: SupportEnvironment) -> ProcedurePreview:
        """Valida un borrador y dice qué haría, sin guardarlo ni ejecutar nada."""
        try:
            procedure = Procedure.model_validate(
                {k: v for k, v in document.items() if k not in _MANAGED}
            )
        except ValidationError as error:
            return ProcedurePreview(
                errors=[
                    (".".join(str(part) for part in item["loc"]), item["msg"])
                    for item in error.errors()
                ]
            )
        if self._inspector is None:
            return ProcedurePreview()
        steps, checks = self._inspector(procedure, env)
        return ProcedurePreview(steps=steps, checks=checks)

    def installers(self, env: SupportEnvironment) -> list[dict[str, Any]]:
        return self._finder(env) if self._finder else []

    # --- Definiciones ---------------------------------------------------------------------------

    def catalog(self) -> list[Procedure]:
        saved = {p.slug: p for p in self._store.saved()}
        templates = [t for t in TEMPLATES if t.slug not in saved]
        return sorted([*saved.values(), *templates], key=lambda p: p.name.lower())

    def versions(self, slug: str) -> list[Procedure]:
        versions = self._store.versions(slug)
        if versions:
            return versions
        template = next((t for t in TEMPLATES if t.slug == slug), None)
        if template is None:
            raise ProcedureNotFound(slug)
        return [template]

    def get(self, slug: str, version: int | None = None) -> Procedure:
        versions = self.versions(slug)
        if version is None or version <= 0:
            return versions[0]
        match = next((p for p in versions if p.version == version), None)
        if match is None:
            raise ProcedureNotFound(f"{slug} v{version}")
        return match

    def save(self, document: Mapping[str, Any]) -> Procedure:
        """Valida y guarda como versión nueva: nunca reemplaza una anterior."""
        procedure = Procedure.model_validate(
            {k: v for k, v in document.items() if k not in _MANAGED}
        )
        stamped = procedure.model_copy(update={"template": False, "saved_at": datetime.now(UTC)})
        return self._store.save(stamped)

    def remove(self, slug: str) -> int:
        return self._store.remove(slug)

    # --- Ejecuciones ----------------------------------------------------------------------------

    def run(self, run_id: str) -> ProcedureRun:
        run = self._store.run(run_id)
        if run is None:
            raise ProcedureNotFound(run_id)
        return run

    def runs(self, limit: int = 50) -> list[ProcedureRun]:
        return self._store.runs(limit)

    def procedure_of(self, run: ProcedureRun) -> Procedure:
        if run.procedure is not None:
            return run.procedure
        return self.get(run.slug, run.version)

    def pending_steps(self, procedure: Procedure, run: ProcedureRun | None) -> list[ProcedureStep]:
        if run is None:
            return list(procedure.steps)
        return [
            s
            for s in procedure.steps
            if run.record(s.id).state not in (StepState.OK, StepState.SKIPPED)
        ]

    def begin(self, procedure: Procedure, device: str | None) -> ProcedureRun:
        now = datetime.now(UTC)
        run = ProcedureRun(
            id=secrets.token_hex(8),
            slug=procedure.slug,
            version=procedure.version,
            name=procedure.name,
            device=device,
            started_at=now,
            updated_at=now,
            steps=[StepRecord(step=s.id) for s in procedure.steps],
            procedure=procedure,
        )
        self._store.save_run(run)
        return run

    def advance(
        self,
        run: ProcedureRun,
        executor: StepExecutor,
        ctx: ToolContext,
        *,
        retry_failed: bool = False,
        device: str | None = None,
    ) -> ProcedureRun:
        procedure = self.procedure_of(run)
        _same_device(run, device)
        if run.finished:
            raise InvalidProcedureAction("Esta ejecución ya terminó: inicie el proceso de nuevo")
        if run.cancelled:
            run = run.model_copy(update={"cancelled": False})
            self._store.save_run(run)
        total = len(procedure.steps)
        for index, step in enumerate(procedure.steps):
            record = run.record(step.id)
            if record.state in (StepState.OK, StepState.SKIPPED):
                continue
            if record.state is StepState.FAILED and not retry_failed:
                break
            ctx.progress(index, total, step.title)
            ctx.info(f"Paso {index + 1}/{total}: {step.title}")
            if step.kind in _WAITS_FOR_TECHNICIAN:
                run = self._set(
                    run,
                    step.id,
                    StepState.WAITING,
                    step.help or "Márquelo como hecho cuando termine",
                )
                break
            try:
                ok, detail = executor.execute(step, ctx)
            except CollectionCancelled:
                # Se conserva lo hecho; el paso interrumpido queda pendiente y dice por qué.
                run = self._set(
                    run,
                    step.id,
                    StepState.PENDING,
                    "Cancelado durante el paso: pudo quedar a medias; revíselo antes de continuar",
                )
                run = run.model_copy(update={"cancelled": True})
                self._store.save_run(run)
                raise
            except StepBlocked as error:
                run = self._set(run, step.id, StepState.FAILED, str(error))
                ctx.error(f"{step.title}: {error}")
                break
            except (OSError, ValueError, RuntimeError) as error:
                ok, detail = False, str(error)
            state = (
                StepState.OK if ok else (StepState.SKIPPED if step.optional else StepState.FAILED)
            )
            run = self._set(run, step.id, state, detail)
            if state is StepState.FAILED:
                ctx.error(f"{step.title}: {detail}")
                break
            stop = getattr(ctx, "stop_requested", None)
            if stop is not None and stop() and index + 1 < total:
                ctx.info("Detenido por el técnico después de este paso; se puede continuar")
                break
        return self._close(run)

    def mark(
        self,
        run_id: str,
        step_id: str,
        done: bool,
        note: str | None,
        *,
        device: str | None = None,
    ) -> ProcedureRun:
        run = self.run(run_id)
        procedure = self.procedure_of(run)
        step = next((s for s in procedure.steps if s.id == step_id), None)
        if step is None or not any(r.step == step_id for r in run.steps):
            raise ProcedureNotFound(step_id)
        _same_device(run, device)
        if run.finished:
            raise InvalidProcedureAction("Esta ejecución ya terminó: no admite cambios")
        current = run.current()
        if current is None or current.step != step_id:
            raise InvalidProcedureAction(
                "Solo se puede marcar el paso que sigue; los anteriores tienen que estar hechos"
            )
        if done and step.kind not in MANUAL_KINDS:
            raise InvalidProcedureAction(
                "Un paso automático se cumple ejecutándolo: use «Continuar» o «Reintentar»"
            )
        state = StepState.OK if done else StepState.SKIPPED
        run = self._set(run, step_id, state, note or "Marcado por el técnico", by_technician=True)
        return self._close(run)

    def _set(
        self,
        run: ProcedureRun,
        step_id: str,
        state: StepState,
        detail: str | None,
        *,
        by_technician: bool = False,
    ) -> ProcedureRun:
        now = datetime.now(UTC)
        steps = [
            r.model_copy(
                update={"state": state, "detail": detail, "at": now, "by_technician": by_technician}
            )
            if r.step == step_id
            else r
            for r in run.steps
        ]
        run = run.model_copy(update={"steps": steps, "updated_at": now})
        self._store.save_run(run)
        return run

    def status_of(self, run: ProcedureRun) -> ProcedureStatus:
        return run.status(self.procedure_of(run))

    def _close(self, run: ProcedureRun) -> ProcedureRun:
        finished = all(r.state in (StepState.OK, StepState.SKIPPED) for r in run.steps)
        if finished != run.finished:
            run = run.model_copy(update={"finished": finished})
            self._store.save_run(run)
        return run


def _same_device(run: ProcedureRun, device: str | None) -> None:
    if run.device and device and run.device.casefold() != device.casefold():
        raise InvalidProcedureAction(
            f"Esta ejecución empezó en {run.device}: en este equipo inicie el proceso de nuevo"
        )
