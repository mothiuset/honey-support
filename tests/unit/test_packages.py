"""PF-001: paquetes .zip y .7z autorizados en un proceso de instalación.

Reglas puras y preparación sobre disco real (carpeta temporal). Nada se ejecuta: el comando de
instalación lo recibe un contexto que solo lo anota. La firma se inyecta (la real se prueba en
`tests/windows/test_packages_real.py`).
"""

from __future__ import annotations

import io
import stat
import zipfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest

from honey_support.application.ports import CancelToken, CollectionCancelled, SignatureResult
from honey_support.application.support.ports import CommandOutput, SupportEnvironment
from honey_support.application.support.procedures import ProcedureService
from honey_support.domain.packages import (
    EntryChoiceError,
    PackageEntry,
    choose_entry,
    review,
    unsafe_reason,
)
from honey_support.domain.procedures import StepState
from honey_support.infrastructure.support import packages
from honey_support.infrastructure.support.procedure_store import FileProcedureStore
from honey_support.infrastructure.support.tools.procedures import (
    WindowsStepExecutor,
    inspect_package,
)

# --- Reglas -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "fragment"),
    [
        ("../fuera.exe", ".."),
        ("a/../../fuera.exe", ".."),
        ("..\\fuera.exe", ".."),
        ("/raiz.exe", "absoluta"),
        ("C:/Windows/x.exe", "absoluta"),
        ("setup.exe:oculto", ":"),
        ("carpeta/con.txt", "reservado"),
        ("carpeta/LPT1", "reservado"),
        ("fin. ", "espacio o punto"),
        ("a\x00b", "no admite"),
        ("x" * 250, "larga"),
    ],
)
def test_unsafe_paths_are_named(name: str, fragment: str) -> None:
    reason = unsafe_reason(name)
    assert reason is not None and fragment in reason


@pytest.mark.parametrize(
    "name", ["setup.exe", "Instalador/Datos/es-ES/archivo.cab", "x64\\setup.msi", "dir/"]
)
def test_ordinary_paths_are_safe(name: str) -> None:
    assert unsafe_reason(name) is None


def test_review_flags_links_encryption_duplicates_and_bombs() -> None:
    found = review(
        [
            PackageEntry("setup.exe", 1000, 900),
            PackageEntry("SETUP.EXE", 1000, 900),
            PackageEntry("enlace", 10, is_link=True),
            PackageEntry("secreto.msi", 10, 10, encrypted=True),
            PackageEntry("bomba.bin", 10 * 1024**3, 1024),
            PackageEntry("instalar.cmd", 10, 10),
        ]
    )
    reasons = dict(found.problems)
    assert "dos veces" in reasons["SETUP.EXE"]
    assert "vínculo" in reasons["enlace"]
    assert "cifrado" in reasons["secreto.msi"]
    assert "bomba" in reasons["bomba.bin"]
    assert "GB" in reasons[""]  # 10 GB expandido supera el límite
    assert found.installers == ["setup.exe"]
    assert found.scripts == ["instalar.cmd"]


def test_the_entry_is_never_guessed_among_several() -> None:
    one = review([PackageEntry("x/setup.exe", 1), PackageEntry("x/datos.cab", 1)])
    assert choose_entry(one, None) == "x/setup.exe"
    many = review([PackageEntry("a/setup.exe", 1), PackageEntry("b/Setup.msi", 1)])
    with pytest.raises(EntryChoiceError, match="2 instaladores"):
        choose_entry(many, None)
    assert choose_entry(many, "B\\setup.MSI") == "b/Setup.msi"
    with pytest.raises(EntryChoiceError, match="no trae"):
        choose_entry(many, "c/otro.exe")
    scripts = review([PackageEntry("instalar.ps1", 1)])
    with pytest.raises(EntryChoiceError, match="script"):
        choose_entry(scripts, "instalar.ps1")
    with pytest.raises(EntryChoiceError, match="ningún instalador"):
        choose_entry(scripts, None)


def test_tar_listing_is_parsed_with_links_and_folders() -> None:
    listing = (
        "drwxr-xr-x  0 0      0           0 Dec 07 10:00 App\n"
        "-rw-r--r--  0 0      0      123456 Dec 07  2026 App/setup con espacios.exe\n"
        "lrwxr-xr-x  0 0      0           0 Dec 07 10:00 App/enlace -> /etc/passwd\n"
        "basura sin formato\n"
    )
    entries = packages.parse_tar_listing(listing)
    assert [(e.name, e.size, e.is_dir, e.is_link) for e in entries] == [
        ("App", 0, True, False),
        ("App/setup con espacios.exe", 123456, False, False),
        ("App/enlace", 0, False, True),
    ]


# --- Preparación y paso de instalación -----------------------------------------------------------


class Ctx:
    """Contexto que anota los comandos en lugar de ejecutarlos."""

    def __init__(self, data_root: Path, answer: Callable[[list[str]], CommandOutput]) -> None:
        self.env = SupportEnvironment(data_root, None, False, None)  # type: ignore[arg-type]
        self.cancel = CancelToken()
        self.commands: list[tuple[list[str], Path | None]] = []
        self.log: list[str] = []
        self._answer = answer

    def command(self, args: Sequence[str], **kwargs: Any) -> CommandOutput:
        self.cancel.raise_if_cancelled()
        self.commands.append((list(args), kwargs.get("cwd")))
        return self._answer(list(args))

    def output_path(self, name: str) -> Path:
        folder = self.env.data_root / "salidas" / "20260101T000000Z_prueba0"
        folder.mkdir(parents=True, exist_ok=True)
        return folder / name

    def info(self, text: str) -> None:
        self.log.append(text)

    warn = error = info

    def progress(self, *_args: object) -> None:
        return None


def _ok(_args: list[str]) -> CommandOutput:
    return CommandOutput(0, "", "")


def _zip(path: Path, files: dict[str, bytes], links: Sequence[str] = ()) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            archive.writestr(name, data)
        for name in links:
            info = zipfile.ZipInfo(name)
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(info, "../../fuera")
    return path


@pytest.fixture
def data(tmp_path: Path) -> Path:
    (tmp_path / "instaladores").mkdir()
    return tmp_path


@pytest.fixture
def signed(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    checked: list[str] = []

    def check(path: str) -> SignatureResult:
        checked.append(path)
        return SignatureResult("valid", "CN=Fabricante Ficticio")

    monkeypatch.setattr(packages, "_signature", lambda path, _check: check(str(path)))
    return checked


def _executor() -> WindowsStepExecutor:
    return WindowsStepExecutor(dict)


def _step(**params: Any) -> Any:
    from honey_support.domain.procedures import ProcedureStep

    return ProcedureStep(id="instalar", kind="install", title="Instalar", params=params)  # type: ignore[arg-type]


def test_a_legitimate_zip_installs_its_entry_from_its_own_folder(
    data: Path, signed: list[str]
) -> None:
    package = _zip(
        data / "instaladores" / "Lector.zip",
        {"Lector/setup.exe": b"MZ" + b"\0" * 100, "Lector/datos/es.cab": b"cab"},
    )
    before = package.read_bytes()
    ctx = Ctx(data, _ok)
    ok, detail = _executor().execute(_step(file="Lector.zip", args="/sAll /rs"), ctx)  # type: ignore[arg-type]
    assert ok, detail
    ((args, cwd),) = ctx.commands
    assert Path(args[0]).name == "setup.exe" and args[1:] == ["/sAll", "/rs"]
    assert (
        cwd is not None and cwd.name == "Lector" and (cwd / "datos" / "es.cab").is_file() is False
    )
    assert "firma válida (CN=Fabricante Ficticio)" in detail
    assert "SHA-256" in detail
    assert package.read_bytes() == before  # el original no se toca
    assert not any((data / "preparacion").iterdir())  # lo propio se borra al terminar bien
    assert signed


def test_a_failed_install_keeps_the_extracted_files_as_evidence(
    data: Path, signed: list[str]
) -> None:
    _zip(data / "instaladores" / "App.zip", {"setup.msi": b"msi"})
    ctx = Ctx(data, lambda _a: CommandOutput(1603, "", ""))
    ok, detail = _executor().execute(_step(file="App.zip"), ctx)  # type: ignore[arg-type]
    assert not ok
    assert "1603" in detail and "quedó en" in detail
    assert ctx.commands[0][0][:2] == [ctx.commands[0][0][0], "/i"]  # msiexec /i
    log_at = ctx.commands[0][0].index("/l*v")  # registro detallado: lo único que explica un 1603
    assert ctx.commands[0][0][log_at + 1].endswith("msi-setup.log")
    assert len(list((data / "preparacion").iterdir())) == 1


def test_malicious_and_damaged_packages_never_extract(data: Path, signed: list[str]) -> None:
    folder = data / "instaladores"
    _zip(folder / "slip.zip", {"../../fuera.exe": b"x", "setup.exe": b"x"})
    _zip(folder / "enlace.zip", {"setup.exe": b"x"}, links=["setup2.exe"])
    (folder / "roto.zip").write_bytes(b"PK\x03\x04 esto no es un zip")
    executor = _executor()
    for name, fragment in (
        ("slip.zip", "fuera de la carpeta"),
        ("enlace.zip", "vínculo"),
        ("roto.zip", "dañado"),
    ):
        ctx = Ctx(data, _ok)
        with pytest.raises(packages.PackageError, match=fragment):
            executor.execute(_step(file=name), ctx)  # type: ignore[arg-type]
        assert ctx.commands == []
    assert not (data / "fuera.exe").exists()
    assert not (data / "preparacion").exists()


def test_integrity_signature_and_ambiguity_are_checked_before_running(
    data: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _zip(data / "instaladores" / "Dos.zip", {"a/setup.exe": b"a", "b/setup.exe": b"b"})
    executor = _executor()
    ctx = Ctx(data, _ok)
    with pytest.raises(packages.PackageError, match="SHA-256"):
        executor.execute(_step(file="Dos.zip", sha256="0" * 64), ctx)  # type: ignore[arg-type]
    with pytest.raises(EntryChoiceError, match="indique cuál"):
        executor.execute(_step(file="Dos.zip"), ctx)  # type: ignore[arg-type]

    results = {"status": "not_signed"}
    monkeypatch.setattr(
        packages, "_signature", lambda _p, _c: SignatureResult(results["status"], None)
    )
    with pytest.raises(packages.PackageError, match="no está firmado"):
        executor.execute(_step(file="Dos.zip", entry="a/setup.exe"), ctx)  # type: ignore[arg-type]
    results["status"] = "hash_mismatch"
    with pytest.raises(packages.PackageError, match="alterado"):
        executor.execute(_step(file="Dos.zip", entry="a/setup.exe", signature="optional"), ctx)  # type: ignore[arg-type]
    assert ctx.commands == []
    results["status"] = "not_signed"
    ok, _detail = executor.execute(
        _step(file="Dos.zip", entry="a/setup.exe", signature="optional"),
        ctx,  # type: ignore[arg-type]
    )
    assert ok and Path(ctx.commands[0][0][0]).parent.name == "a"


def test_quarantine_stops_and_is_explained(
    data: Path, signed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """El antivirus quita el ejecutable al extraerlo (caso de Adobe Reader): se detiene."""
    _zip(data / "instaladores" / "Lector.zip", {"setup.exe": b"MZ"})
    real = packages._extract_zip  # noqa: SLF001

    def extract_then_quarantine(package: Path, folder: Path, cancel: CancelToken) -> None:
        real(package, folder, cancel)
        (folder / "setup.exe").unlink()

    monkeypatch.setattr(packages, "_extract_zip", extract_then_quarantine)
    ctx = Ctx(data, _ok)
    with pytest.raises(packages.SecurityBlocked, match="cuarentena") as caught:
        _executor().execute(_step(file="Lector.zip"), ctx)  # type: ignore[arg-type]
    assert "no lo reintentará" in str(caught.value)
    assert ctx.commands == []


def test_a_blocked_launch_stops_the_procedure_even_if_optional(
    data: Path, signed: list[str]
) -> None:
    _zip(data / "instaladores" / "Lector.zip", {"setup.exe": b"MZ"})

    def refuse(_args: list[str]) -> CommandOutput:
        error = OSError("bloqueado")
        error.winerror = 4551  # type: ignore[attr-defined]
        raise error

    service = ProcedureService(FileProcedureStore(lambda: data))
    procedure = service.save(
        {
            "slug": "lector",
            "name": "Lector",
            "steps": [
                {
                    "id": "lector",
                    "kind": "install",
                    "title": "Lector",
                    "optional": True,
                    "params": {"file": "Lector.zip"},
                },
                {"id": "despues", "kind": "verify_file", "title": "Después"},
            ],
        }
    )
    ctx = Ctx(data, refuse)
    run = service.advance(service.begin(procedure, None), _executor(), ctx)  # type: ignore[arg-type]
    record = run.record("lector")
    assert record.state is StepState.FAILED  # opcional, pero un bloqueo no se omite
    assert "WDAC" in (record.detail or "")
    assert run.record("despues").state is StepState.PENDING


def test_resuming_reuses_the_prepared_folder(data: Path, signed: list[str]) -> None:
    _zip(data / "instaladores" / "App.zip", {"setup.exe": b"MZ"})
    ctx = Ctx(data, _ok)
    first = packages.prepare(ctx, data / "instaladores" / "App.zip", None)  # type: ignore[arg-type]
    again = packages.prepare(ctx, data / "instaladores" / "App.zip", None)  # type: ignore[arg-type]
    assert not first.reused and again.reused
    assert first.folder == again.folder


def test_cancel_during_extraction_leaves_no_command(data: Path, signed: list[str]) -> None:
    _zip(data / "instaladores" / "Grande.zip", {f"f{i}.bin": b"x" * 10 for i in range(50)})
    ctx = Ctx(data, _ok)
    ctx.cancel.cancel()
    with pytest.raises(CollectionCancelled):
        packages.prepare(ctx, data / "instaladores" / "Grande.zip", None)  # type: ignore[arg-type]
    assert ctx.commands == []


def test_not_enough_space_is_said_before_extracting(
    data: Path, signed: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _zip(data / "instaladores" / "App.zip", {"setup.exe": b"MZ"})
    monkeypatch.setattr(packages.shutil, "disk_usage", lambda _p: type("U", (), {"free": 1024})())
    with pytest.raises(packages.PackageError, match="Falta espacio"):
        packages.prepare(Ctx(data, _ok), data / "instaladores" / "App.zip", None)  # type: ignore[arg-type]


def test_inspection_lists_candidates_and_a_ready_step(data: Path) -> None:
    _zip(
        data / "instaladores" / "Oficina.zip",
        {"odt/setup.exe": b"x", "odt/configuration.xml": b"<x/>", "odt/instalar.cmd": b"@echo"},
    )
    result = inspect_package({"file": "Oficina.zip"}, Ctx(data, _ok))  # type: ignore[arg-type]
    rows = result.tables[0].rows
    assert {r["name"] for r in rows} == {"odt/setup.exe", "odt/instalar.cmd"}
    assert result.text is not None and '"entry": "odt/setup.exe"' in result.text
    assert '"sha256":' in result.text
    assert not list((data / "instaladores").glob("odt*"))  # no extrae nada
    with pytest.raises(ValueError, match="dentro de"):
        inspect_package({"file": "../fuera.zip"}, Ctx(data, _ok))  # type: ignore[arg-type]


def test_plain_installers_keep_working_and_run_from_their_folder(data: Path) -> None:
    (data / "instaladores" / "VLC").mkdir()
    (data / "instaladores" / "VLC" / "vlc.exe").write_bytes(b"MZ")
    ctx = Ctx(data, _ok)
    ok, detail = _executor().execute(_step(file="VLC/vlc.exe", args="/S"), ctx)  # type: ignore[arg-type]
    assert ok and detail == "Código de salida 0"
    ((args, cwd),) = ctx.commands
    assert args[1:] == ["/S"] and cwd is not None and cwd.name == "VLC"


def test_zip_member_larger_than_declared_is_refused(data: Path, signed: list[str]) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        archive.writestr("setup.exe", b"MZ" + b"\0" * 1000)
    raw = bytearray(buffer.getvalue())
    # Falsea el tamaño expandido del directorio central (offset 24 de la entrada «PK\1\2»).
    central = raw.index(b"PK\x01\x02")
    raw[central + 24 : central + 28] = (10).to_bytes(4, "little")
    (data / "instaladores" / "Miente.zip").write_bytes(bytes(raw))
    with pytest.raises((packages.PackageError, zipfile.BadZipFile)):
        packages.prepare(Ctx(data, _ok), data / "instaladores" / "Miente.zip", None)  # type: ignore[arg-type]
