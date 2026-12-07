"""PF-001 contra el Windows real: `tar.exe` lee y extrae `.7z`, WinVerifyTrust comprueba la firma
y el instalador elegido se ejecuta de verdad desde su carpeta.

El «instalador» es una copia de `where.exe` (firmado por Microsoft por catálogo) ejecutado con
`/?`: no cambia nada en el equipo. Todo se escribe en la carpeta temporal de la prueba.
"""

from __future__ import annotations

import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from honey_support.application.ports import CancelToken
from honey_support.application.support.context import RunContext
from honey_support.application.support.ports import SupportEnvironment
from honey_support.domain.procedures import ProcedureStep, StepKind
from honey_support.infrastructure.support import packages
from honey_support.infrastructure.support.runner import SystemCommandRunner, tool_path
from honey_support.infrastructure.support.tools.procedures import WindowsStepExecutor
from honey_support.infrastructure.windows.process import ProcessRunner

pytestmark = pytest.mark.windows_real

WHERE = Path(tool_path("where.exe"))


def _ctx(data: Path) -> RunContext:
    env = SupportEnvironment(data, SystemCommandRunner(ProcessRunner()), False, None)
    return RunContext(env, CancelToken(), "prueba", lambda: None)


def _payload(root: Path) -> Path:
    app = root / "App"
    (app / "datos").mkdir(parents=True)
    shutil.copy2(WHERE, app / "setup.exe")
    (app / "datos" / "léame.txt").write_text("archivo auxiliar", encoding="utf-8")
    return app


def _step(file: str) -> ProcedureStep:
    return ProcedureStep(
        id="instalar", kind=StepKind.INSTALL, title="Instalar", params={"file": file, "args": "/?"}
    )


def test_seven_zip_package_is_listed_extracted_verified_and_run(tmp_path: Path) -> None:
    source = _payload(tmp_path / "origen")
    installers = tmp_path / "datos" / "instaladores"
    installers.mkdir(parents=True)
    package = installers / "App.7z"
    subprocess.run(
        [
            tool_path("tar.exe"),
            "--format",
            "7zip",
            "-cf",
            str(package),
            "-C",
            str(source.parent),
            "App",
        ],
        check=True,
        capture_output=True,
    )
    before = packages.sha256_of(package)
    ctx = _ctx(tmp_path / "datos")
    names = {e.name.rstrip("/") for e in packages.entries_of(ctx, package)}
    assert {"App/setup.exe", "App/datos/léame.txt"} <= names

    prepared = packages.prepare(ctx, package, None)
    assert prepared.entry.name == "setup.exe"
    assert prepared.signature is not None and prepared.signature.status == "valid"
    assert (prepared.entry.parent / "datos" / "léame.txt").read_text(encoding="utf-8")

    ok, detail = WindowsStepExecutor(dict).execute(_step("App.7z"), ctx)
    assert ok, detail
    assert "firma válida" in detail
    assert packages.sha256_of(package) == before
    assert not prepared.folder.exists()  # se borró al terminar bien


def test_zip_package_with_a_signed_installer_runs(tmp_path: Path) -> None:
    source = _payload(tmp_path / "origen")
    installers = tmp_path / "datos" / "instaladores"
    installers.mkdir(parents=True)
    with zipfile.ZipFile(installers / "App.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for path in source.rglob("*"):
            archive.write(path, path.relative_to(source.parent).as_posix())
    ok, detail = WindowsStepExecutor(dict).execute(_step("App.zip"), _ctx(tmp_path / "datos"))
    assert ok, detail


def test_an_unsigned_installer_in_a_package_is_refused(tmp_path: Path) -> None:
    installers = tmp_path / "datos" / "instaladores"
    installers.mkdir(parents=True)
    with zipfile.ZipFile(installers / "SinFirma.zip", "w") as archive:
        archive.writestr("setup.exe", b"MZ" + b"\0" * 512)
    with pytest.raises(packages.PackageError, match="firm"):
        WindowsStepExecutor(dict).execute(_step("SinFirma.zip"), _ctx(tmp_path / "datos"))
