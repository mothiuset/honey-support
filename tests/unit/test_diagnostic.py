"""PF-006: exportar el diagnóstico de una ejecución, sin salir de la carpeta de datos."""

from __future__ import annotations

import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from honey_support.application.support.diagnostic import write_diagnostic
from honey_support.domain.support import (
    FileRef,
    LogEntry,
    LogLevel,
    Risk,
    Run,
    RunStatus,
    ToolResult,
)


def test_zip_has_run_log_and_only_own_attachments(tmp_path: Path) -> None:
    data = tmp_path / "HoneySupport-datos"
    own = data / "salidas" / "20261201T000000Z_abcdef12"
    own.mkdir(parents=True)
    (own / "msi-App.log").write_text("Return value 3", encoding="utf-8")
    outside = tmp_path / "ajeno.txt"
    outside.write_text("no debe viajar", encoding="utf-8")
    run = Run(
        id="abcdef12" + "0" * 16,
        plan_id="p" * 24,
        tool="procedure.run",
        title="Instalar App",
        risk=Risk.CHANGE,
        params={},
        status=RunStatus.FAILED,
        started_at=datetime.now(UTC),
        log=[LogEntry(at=datetime.now(UTC), level=LogLevel.WARN, text="Código de salida 1603")],
        result=ToolResult(files=[FileRef(label="Ajeno", path=str(outside))]),
    )
    target = write_diagnostic(run, data)
    assert target.parent == data / "salidas" / "diagnosticos"
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
        assert json.loads(archive.read("ejecucion.json"))["title"] == "Instalar App"
        assert "1603" in archive.read("registro.txt").decode("utf-8")
    assert any(n.endswith("msi-App.log") for n in names)
    assert not any("ajeno" in n for n in names)
