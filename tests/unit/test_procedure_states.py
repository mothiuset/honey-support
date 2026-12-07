"""PF-004, PF-005 y la cancelación de PF-010: estados honestos de un proceso de instalación.

Un paso automático no se da por hecho con una marca, solo se marca el paso que sigue, una ejecución
terminada no ofrece acciones, y «espera al técnico» nunca se muestra como «hecho y verificado».
"""

from __future__ import annotations

from pathlib import Path

import pytest

from honey_support.application.ports import CancelToken, CollectionCancelled
from honey_support.application.support.procedures import (
    InvalidProcedureAction,
    ProcedureService,
)
from honey_support.domain.procedures import (
    TEMPLATES,
    ProcedureStatus,
    ProcedureStep,
    StepState,
)
from honey_support.domain.support import CheckStatus, ToolResult
from honey_support.infrastructure.support.procedure_store import FileProcedureStore
from honey_support.infrastructure.support.tools.procedures import report


class Ctx:
    def __init__(self) -> None:
        self.cancel = CancelToken()

    def info(self, _text: str) -> None:
        return None

    warn = error = info

    def progress(self, *_args: object) -> None:
        return None


class Executor:
    def __init__(self, outcomes: dict[str, bool] | None = None, cancel_on: str = "") -> None:
        self.outcomes = outcomes or {}
        self.cancel_on = cancel_on
        self.calls: list[str] = []

    def execute(self, step: ProcedureStep, _ctx: object) -> tuple[bool, str]:
        self.calls.append(step.id)
        if step.id == self.cancel_on:
            raise CollectionCancelled
        return self.outcomes.get(step.id, True), f"resultado de {step.id}"


@pytest.fixture
def service(tmp_path: Path) -> ProcedureService:
    service = ProcedureService(FileProcedureStore(lambda: tmp_path))
    service.save(
        {
            "slug": "prueba",
            "name": "Prueba",
            "steps": [
                {"id": "instalar", "kind": "install", "title": "Instalar", "params": {}},
                {"id": "manual", "kind": "manual", "title": "Revisar a mano"},
                {"id": "servicio", "kind": "verify_service", "title": "Servicio"},
                {"id": "reinicio", "kind": "reboot", "title": "Reiniciar"},
            ],
        }
    )
    return service


def _actions(result: ToolResult, step: str) -> list[str]:
    table = result.tables[0]
    row = next(r for r in table.rows if r["id"] == step)
    return [a.label for a in table.row_actions if not a.when or row.get(a.when) is True]


def _continue(result: ToolResult) -> list[str]:
    return [a.label for t in result.tables if t.id == "continuar" for a in t.row_actions]


def test_an_automatic_step_cannot_be_confirmed_by_hand(service: ProcedureService) -> None:
    run = service.begin(service.get("prueba"), "EQUIPO-A")
    with pytest.raises(InvalidProcedureAction, match="automático"):
        service.mark(run.id, "instalar", True, None)
    # Omitirlo sí se puede, y queda dicho que lo omitió el técnico.
    run = service.mark(run.id, "instalar", False, None)
    assert run.record("instalar").state is StepState.SKIPPED
    assert run.record("instalar").by_technician


def test_only_the_next_step_can_be_marked(service: ProcedureService) -> None:
    run = service.begin(service.get("prueba"), None)
    with pytest.raises(InvalidProcedureAction, match="el paso que sigue"):
        service.mark(run.id, "manual", True, None)
    with pytest.raises(InvalidProcedureAction, match="el paso que sigue"):
        service.mark(run.id, "reinicio", True, None)


def test_waiting_for_the_technician_is_never_reported_as_verified(
    service: ProcedureService,
) -> None:
    """PF-005: 0 de 13 esperando al técnico (el caso reportado) no es «Hecho y verificado»."""
    procedure = service.save(
        {
            "slug": "empieza-a-mano",
            "name": "Empieza a mano",
            "steps": [
                {"id": "manual", "kind": "manual", "title": "Conectar el token"},
                *[{"id": f"p{i}", "kind": "verify_file", "title": f"Paso {i}"} for i in range(12)],
            ],
        }
    )
    run = service.advance(service.begin(procedure, None), Executor(), Ctx())  # type: ignore[arg-type]
    assert run.status(procedure) is ProcedureStatus.WAITING
    result = report(procedure, run)
    assert result.outcome is not None
    assert result.outcome.status is CheckStatus.WARN
    assert result.outcome.text.startswith("Espera al técnico en «Conectar el token». 0 de 13")
    assert result.verified is None
    assert result.summary[1].value == "Espera al técnico"


def test_states_through_a_whole_run(service: ProcedureService) -> None:
    procedure = service.get("prueba")
    run = service.begin(procedure, "EQUIPO-A")
    assert run.status(procedure) is ProcedureStatus.PENDING

    run = service.advance(run, Executor(), Ctx(), device="equipo-a")  # type: ignore[arg-type]
    assert run.status(procedure) is ProcedureStatus.WAITING
    result = report(procedure, run)
    assert result.outcome is not None and result.outcome.status is CheckStatus.WARN
    assert "Revisar a mano" in result.outcome.text
    assert _actions(result, "manual") == ["Marcar como hecho", "Omitir"]
    assert _actions(result, "instalar") == []  # hecho: nada que marcar
    assert _actions(result, "servicio") == []  # todavía no le toca
    assert _continue(result) == []  # continuar volvería a detenerse en el paso manual

    service.mark(run.id, "manual", True, None, device="EQUIPO-A")
    run = service.advance(service.run(run.id), Executor(), Ctx(), device="EQUIPO-A")  # type: ignore[arg-type]
    assert run.status(procedure) is ProcedureStatus.REBOOT_PENDING

    run = service.mark(run.id, "reinicio", True, None)
    assert run.finished
    assert run.status(procedure) is ProcedureStatus.FINISHED
    result = report(procedure, run)
    assert result.verified is True
    assert result.outcome is not None and result.outcome.status is CheckStatus.OK
    assert result.outcome.text == (
        "Terminado: 2 comprobados por Honey Support, 2 confirmados por el técnico."
    )
    # PF-004: una ejecución terminada no ofrece marcar, omitir, continuar ni reintentar.
    assert all(_actions(result, s.id) == [] for s in procedure.steps)
    assert _continue(result) == []
    with pytest.raises(InvalidProcedureAction, match="terminó"):
        service.mark(run.id, "reinicio", False, None)
    with pytest.raises(InvalidProcedureAction, match="terminó"):
        service.advance(run, Executor(), Ctx())  # type: ignore[arg-type]


def test_a_failure_offers_retry_and_a_skip_finishes_with_skips(
    service: ProcedureService,
) -> None:
    procedure = service.get("prueba")
    run = service.begin(procedure, None)
    run = service.advance(run, Executor({"instalar": False}), Ctx())  # type: ignore[arg-type]
    assert run.status(procedure) is ProcedureStatus.FAILED
    result = report(procedure, run)
    assert result.verified is False
    assert result.outcome is not None and result.outcome.status is CheckStatus.FAIL
    assert _continue(result) == ["Reintentar lo que falló"]
    assert _actions(result, "instalar") == ["Omitir"]

    service.mark(run.id, "instalar", False, "Se instaló a mano")
    service.mark(run.id, "manual", True, None)
    run = service.advance(service.run(run.id), Executor(), Ctx())  # type: ignore[arg-type]
    run = service.mark(run.id, "reinicio", True, None)
    assert run.status(procedure) is ProcedureStatus.FINISHED_WITH_SKIPS
    result = report(procedure, run)
    assert result.verified is None  # un paso automático omitido no está comprobado
    assert result.outcome is not None and result.outcome.status is CheckStatus.WARN


def test_cancel_keeps_progress_and_resumes_without_repeating(service: ProcedureService) -> None:
    procedure = service.get("prueba")
    run = service.begin(procedure, None)
    service.mark(run.id, "instalar", False, None)
    service.mark(run.id, "manual", True, None)
    executor = Executor(cancel_on="servicio")
    with pytest.raises(CollectionCancelled):
        service.advance(service.run(run.id), executor, Ctx())  # type: ignore[arg-type]
    saved = service.run(run.id)
    assert saved.cancelled
    assert saved.status(procedure) is ProcedureStatus.CANCELLED
    assert saved.record("servicio").state is StepState.PENDING
    assert "a medias" in (saved.record("servicio").detail or "")
    assert _continue(report(procedure, saved)) == ["Continuar el proceso"]

    executor = Executor()
    run = service.advance(saved, executor, Ctx())  # type: ignore[arg-type]
    assert executor.calls == ["servicio"]  # lo hecho no se repite
    assert not run.cancelled
    assert run.status(procedure) is ProcedureStatus.REBOOT_PENDING


def test_resuming_on_another_device_is_refused(service: ProcedureService) -> None:
    run = service.begin(service.get("prueba"), "EQUIPO-A")
    with pytest.raises(InvalidProcedureAction, match="EQUIPO-A"):
        service.advance(run, Executor(), Ctx(), device="EQUIPO-B")  # type: ignore[arg-type]
    with pytest.raises(InvalidProcedureAction, match="EQUIPO-A"):
        service.mark(run.id, "instalar", False, None, device="EQUIPO-B")


def test_a_run_keeps_the_exact_definition_it_started_with(service: ProcedureService) -> None:
    """Fijar versión también para plantillas: una versión guardada después no cambia la ejecución."""
    template = next(t for t in TEMPLATES if t.slug == "oficina")
    run = service.begin(service.get("oficina"), None)
    assert run.version == 0
    service.save(
        {
            "slug": "oficina",
            "name": "Oficina propia",
            "steps": [{"id": "otro", "kind": "manual", "title": "Otro paso"}],
        }
    )
    resumed = service.procedure_of(service.run(run.id))
    assert [s.id for s in resumed.steps] == [s.id for s in template.steps]
    assert resumed.name == template.name


class StoppingCtx(Ctx):
    """El técnico pide «detener después de este paso» mientras corre el primero."""

    def __init__(self, after: int) -> None:
        super().__init__()
        self.after = after
        self.seen = 0

    def stop_requested(self) -> bool:
        return self.seen >= self.after

    def progress(self, *_args: object) -> None:
        self.seen += 1


def test_stop_after_the_current_step_is_clean_and_resumable(service: ProcedureService) -> None:
    """PF-010: detener no corta el paso en curso, no lo marca a medias y se reanuda sin repetir."""
    procedure = service.save(
        {
            "slug": "tres",
            "name": "Tres",
            "steps": [
                {"id": "uno", "kind": "verify_file", "title": "Uno"},
                {"id": "dos", "kind": "verify_file", "title": "Dos"},
                {"id": "tres", "kind": "verify_file", "title": "Tres"},
            ],
        }
    )
    executor = Executor()
    run = service.advance(service.begin(procedure, None), executor, StoppingCtx(after=1))  # type: ignore[arg-type]
    assert executor.calls == ["uno"]
    assert run.record("uno").state is StepState.OK
    assert run.record("dos").state is StepState.PENDING
    assert run.record("dos").detail is None  # no quedó «a medias»: no empezó
    assert not run.cancelled
    assert run.status(procedure) is ProcedureStatus.PENDING
    assert _continue(report(procedure, run)) == ["Continuar el proceso"]

    run = service.advance(run, executor, Ctx())  # type: ignore[arg-type]
    assert executor.calls == ["uno", "dos", "tres"]
    assert run.finished


def test_engine_stop_is_only_for_stoppable_tools(tmp_path: Path) -> None:
    import time

    from honey_support.application.support.engine import SupportEngine
    from honey_support.application.support.ports import SupportEnvironment
    from honey_support.domain.support import Risk, RunStatus
    from honey_support.infrastructure.support.base import SupportTool, step, tool

    def slow(_params: dict[str, object], ctx: object) -> ToolResult:
        for _ in range(200):
            if ctx.stop_requested():  # type: ignore[attr-defined]
                return ToolResult(text="detenido")
            time.sleep(0.01)
        return ToolResult(text="completo")

    tools = [
        SupportTool(
            tool("t.stop", "Prueba", "Detenible", "x", Risk.READ, stoppable=True),
            lambda _p, _e: [step("x")],
            slow,
        ),  # type: ignore[arg-type]
        SupportTool(
            tool("t.plain", "Prueba", "Normal", "x", Risk.READ), lambda _p, _e: [step("x")], slow
        ),  # type: ignore[arg-type]
    ]

    class Journal:
        def save(self, _run: object) -> None: ...
        def load(self, _id: str) -> None: ...
        def recent(self, _limit: int, _tool: str | None = None) -> list[object]:
            return []

    engine = SupportEngine(
        tools, Journal(), lambda: SupportEnvironment(tmp_path, None, False, None)
    )  # type: ignore[arg-type]
    stoppable = engine.start(engine.plan("t.stop", {}).id, confirmed=True)
    plain = engine.start(engine.plan("t.plain", {}).id, confirmed=True)
    assert engine.snapshot(stoppable.id).stoppable
    assert engine.request_stop(stoppable.id)
    assert (
        engine.snapshot(stoppable.id).status is not RunStatus.RUNNING
        or engine.snapshot(stoppable.id).stop_requested
    )
    assert not engine.request_stop(plain.id)
    deadline = time.monotonic() + 10
    while engine.snapshot(stoppable.id).status is RunStatus.RUNNING:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    result = engine.snapshot(stoppable.id).result
    assert result is not None and result.text == "detenido"
    engine.cancel(plain.id)
