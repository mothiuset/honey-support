"""PF-011: limpiar solo lo propio, con vista previa, sin tocar lo activo ni los respaldos."""

from __future__ import annotations

import os
import time
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from honey_support.application.ports import CancelToken
from honey_support.application.support.context import RunContext
from honey_support.application.support.ports import SupportEnvironment
from honey_support.application.support.procedures import ProcedureService
from honey_support.domain.support import Risk, Run, RunStatus, ToolResult
from honey_support.infrastructure.support.journal import FileRunJournal
from honey_support.infrastructure.support.procedure_store import FileProcedureStore
from honey_support.infrastructure.support.tools.housekeeping import cleanup_tools


def _run(run_id: str, days_ago: int, status: RunStatus, tool: str = "disk.analyze") -> Run:
    return Run(
        id=run_id,
        plan_id="p" * 24,
        tool=tool,
        title=f"Acción {run_id}",
        risk=Risk.READ,
        params={},
        status=status,
        started_at=datetime.now(UTC) - timedelta(days=days_ago),
        result=ToolResult(),
    )


def _age(path: Path, days: int) -> None:
    stamp = time.time() - days * 86400
    for item in [path, *path.rglob("*")] if path.is_dir() else [path]:
        os.utime(item, (stamp, stamp))


def _setup(tmp_path: Path) -> tuple[ProcedureService, SupportEnvironment, FileRunJournal]:
    journal = FileRunJournal(lambda: tmp_path)
    journal.save(_run("viejo1", 60, RunStatus.SUCCEEDED))
    journal.save(_run("viejo2", 45, RunStatus.FAILED))
    journal.save(_run("nuevo1", 2, RunStatus.SUCCEEDED))
    service = ProcedureService(FileProcedureStore(lambda: tmp_path))
    # Un proceso sin terminar que todavía instalará «Lector.zip».
    procedure = service.save(
        {
            "slug": "pendiente",
            "name": "Pendiente",
            "steps": [
                {
                    "id": "lector",
                    "kind": "install",
                    "title": "Lector",
                    "params": {"file": "Lector.zip"},
                }
            ],
        }
    )
    service.begin(procedure, None)
    staging = tmp_path / "preparacion"
    for name in ("Lector-0123456789ab", "Viejo-ba9876543210"):
        (staging / name).mkdir(parents=True)
        (staging / name / "setup.exe").write_bytes(b"x" * 1000)
        _age(staging / name, 40)
    (tmp_path / "salidas" / "20260901T000000Z_abcd1234").mkdir(parents=True)
    (tmp_path / "salidas" / "20260901T000000Z_abcd1234" / "captura.etl").write_bytes(b"x")
    _age(tmp_path / "salidas" / "20260901T000000Z_abcd1234", 90)
    (tmp_path / "respaldos").mkdir()
    (tmp_path / "respaldos" / "clave.reg").write_text("respaldo", encoding="utf-8")
    _age(tmp_path / "respaldos", 400)
    env = SupportEnvironment(tmp_path, None, False, None)  # type: ignore[arg-type]
    return service, env, journal


def test_preview_says_what_goes_and_what_is_protected(tmp_path: Path) -> None:
    service, env, _journal = _setup(tmp_path)
    tool = cleanup_tools(service)[0]
    assert tool.review is not None
    summary, checks, needs_admin = tool.review({"days": 30, "outputs": True}, env)
    assert not needs_admin
    assert summary is not None and summary.startswith("Se borran 4 elementos")
    details = {c.label: c.detail for c in checks}
    assert details["Registros de acciones"] == "2 se borran"
    assert details["Preparación de paquetes"] == "1 carpetas se borran"
    assert "Lector" in (details["Se respetan"] or "")
    assert (tmp_path / "preparacion" / "Viejo-ba9876543210").exists()  # la vista previa no borra


def test_cleanup_removes_only_its_own_old_data(tmp_path: Path) -> None:
    service, env, journal = _setup(tmp_path)
    tool = cleanup_tools(service)[0]
    ctx = RunContext(env, CancelToken(), "limpieza", lambda: None)
    result = tool.execute({"days": 30, "outputs": True, "export": True}, ctx)
    assert result.verified
    assert [r.id for r in journal.recent(10)] == ["nuevo1"]
    assert not list((tmp_path / "acciones").glob("*viejo*"))
    assert (tmp_path / "preparacion" / "Lector-0123456789ab").exists()  # proceso pendiente
    assert not (tmp_path / "preparacion" / "Viejo-ba9876543210").exists()
    assert not (tmp_path / "salidas" / "20260901T000000Z_abcd1234").exists()
    assert (tmp_path / "respaldos" / "clave.reg").exists()  # los respaldos nunca
    assert service.runs()[0].finished is False  # el proceso sigue
    exported = next((tmp_path / "salidas").rglob("historial-*.zip"))
    with zipfile.ZipFile(exported) as archive:
        assert len(archive.namelist()) == 2


def test_only_problem_runs_and_nothing_younger(tmp_path: Path) -> None:
    service, env, journal = _setup(tmp_path)
    tool = cleanup_tools(service)[0]
    ctx = RunContext(env, CancelToken(), "limpieza", lambda: None)
    tool.execute({"days": 30, "status": "problems", "staging": False, "export": False}, ctx)
    assert sorted(r.id for r in journal.recent(10)) == ["nuevo1", "viejo1"]
    assert (tmp_path / "preparacion" / "Viejo-ba9876543210").exists()
