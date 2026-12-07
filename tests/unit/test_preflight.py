"""PF-003: lo que impediría cada paso, revisado antes de empezar y sin cambiar nada."""

from __future__ import annotations

import hashlib
import struct
import zipfile
from pathlib import Path

import pytest

from honey_support.application.support.ports import SupportEnvironment
from honey_support.application.support.procedures import ProcedureService
from honey_support.domain.preflight import normalized_machine, pe_machine, runs_on
from honey_support.domain.support import CheckStatus
from honey_support.infrastructure.support.procedure_store import FileProcedureStore
from honey_support.infrastructure.support.tools import procedures as adapter


def _pe(machine: int) -> bytes:
    header = bytearray(b"MZ" + b"\0" * 0x3E)
    struct.pack_into("<I", header, 0x3C, 0x80)
    header += b"\0" * (0x80 - len(header))
    header += b"PE\0\0" + struct.pack("<H", machine) + b"\0" * 64
    return bytes(header)


def test_architecture_is_read_from_the_pe_header() -> None:
    assert pe_machine(_pe(0x014C)) == "x86"
    assert pe_machine(_pe(0x8664)) == "x64"
    assert pe_machine(_pe(0xAA64)) == "arm64"
    assert pe_machine(b"no es un exe") is None
    assert runs_on("x86", "x64") and runs_on("x64", "arm64")
    assert runs_on("x64", "x86") is False and runs_on("arm64", "x64") is False
    assert normalized_machine("x86", "AMD64") == "x64"  # Python de 32 bits en Windows de 64


@pytest.fixture
def setup(tmp_path: Path) -> tuple[ProcedureService, SupportEnvironment, Path]:
    folder = tmp_path / "instaladores"
    folder.mkdir()
    env = SupportEnvironment(tmp_path, None, False, None)  # type: ignore[arg-type]
    return ProcedureService(FileProcedureStore(lambda: tmp_path)), env, folder


def _review(service: ProcedureService, env: SupportEnvironment, steps: list[dict]) -> tuple:
    procedure = service.save({"slug": "previa", "name": "Previa", "steps": steps})
    tool = next(
        t for t in adapter.procedure_tools(service, dict) if t.definition.id == "procedure.run"
    )
    assert tool.review is not None
    summary, checks, needs_admin = tool.review({"procedure": procedure.slug}, env)
    return summary, {c.label: c for c in checks}, needs_admin


def test_each_blocker_names_its_step(
    setup: tuple[ProcedureService, SupportEnvironment, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    service, env, folder = setup
    monkeypatch.setattr(adapter, "this_machine", lambda: "x86")
    (folder / "x64.exe").write_bytes(_pe(0x8664))
    (folder / "ok.exe").write_bytes(_pe(0x014C))
    (folder / "bueno.msi").write_bytes(b"msi")
    with zipfile.ZipFile(folder / "dos.zip", "w") as archive:
        archive.writestr("a/setup.exe", b"x")
        archive.writestr("b/setup.exe", b"x")
    with zipfile.ZipFile(folder / "malo.zip", "w") as archive:
        archive.writestr("../fuera.exe", b"x")
    summary, checks, needs_admin = _review(
        service,
        env,
        [
            {"id": "falta", "kind": "install", "title": "Falta", "params": {"file": "no.exe"}},
            {
                "id": "arq",
                "kind": "install",
                "title": "Arquitectura",
                "params": {"file": "x64.exe"},
            },
            {"id": "ok", "kind": "install", "title": "Correcto", "params": {"file": "ok.exe"}},
            {
                "id": "hash",
                "kind": "install",
                "title": "Huella",
                "params": {"file": "bueno.msi", "sha256": "0" * 64},
            },
            {"id": "varios", "kind": "install", "title": "Varios", "params": {"file": "dos.zip"}},
            {"id": "malo", "kind": "install", "title": "Malo", "params": {"file": "malo.zip"}},
            {"id": "cmd", "kind": "command", "title": "Comando", "params": {"command": "rel.exe"}},
            {"id": "manual", "kind": "manual", "title": "A mano"},
        ],
    )
    assert checks["Falta"].status is CheckStatus.FAIL
    assert "64 bits" in (checks["Arquitectura"].detail or "")
    assert checks["Correcto"].status is CheckStatus.OK
    assert "SHA-256" in (checks["Huella"].detail or "")
    assert "indique cuál" in (checks["Varios"].detail or "")
    assert checks["Malo"].status is CheckStatus.FAIL
    assert checks["Comando"].status is CheckStatus.FAIL
    assert checks["A mano"].status is CheckStatus.INFO
    assert needs_admin  # hay instaladores: Windows pedirá permiso solo para esta ejecución
    assert summary.startswith("6 de 8 pasos no pueden")
    assert list(folder.glob("a")) == []  # nada se extrajo


def test_a_ready_procedure_is_not_blocked(
    setup: tuple[ProcedureService, SupportEnvironment, Path],
) -> None:
    service, env, folder = setup
    data = b"MZ" + b"\0" * 10
    (folder / "app.msi").write_bytes(data)
    summary, checks, needs_admin = _review(
        service,
        env,
        [
            {
                "id": "app",
                "kind": "install",
                "title": "App",
                "params": {"file": "app.msi", "sha256": hashlib.sha256(data).hexdigest()},
            },
            {"id": "archivo", "kind": "verify_file", "title": "Archivo"},
        ],
    )
    assert summary.startswith("Se harán 2 pasos")
    assert all(c.status is not CheckStatus.FAIL for c in checks.values())
    assert needs_admin
    assert checks["Permiso de administrador"].status is CheckStatus.INFO
