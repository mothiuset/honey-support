"""«El Explorador está lento o se bloquea» y «OneDrive no sincroniza» de punta a punta contra un
Explorador, un Windows Search y un OneDrive simulados que cambian cuando un arreglo surte efecto."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from honey_support.application.support.engine import SupportEngine
from honey_support.application.support.ports import SupportEnvironment
from honey_support.domain.support import CheckStatus, Run, RunStatus
from honey_support.infrastructure.support.tools import explorer, onedrive
from honey_support.infrastructure.windows.shellext import ShellExtension
from simulated_windows import SimulatedOneDrive, SimulatedShell

VENDOR = r"C:\Program Files\Vendor\VendorShell64.dll"
SYNC = ShellExtension(
    "context",
    "{11111111-2222-3333-4444-555555555555}",
    "Vendor Sync",
    VENDOR,
    "equipo",
    True,
    False,
)
WINDOWS = ShellExtension(
    "context",
    "{AAAAAAAA-2222-3333-4444-555555555555}",
    "Windows",
    r"C:\Windows\System32\shell32.dll",
    "equipo",
    True,
    True,
)


class _Journal:
    def save(self, run: Run) -> None:
        pass

    def load(self, run_id: str) -> Run | None:
        return None

    def recent(self, limit: int, tool: str | None = None) -> list[Run]:
        return []


def _engine(
    tmp_path: Path, runner: Any, *, elevated: bool = False, tools: list[Any] | None = None
) -> SupportEngine:
    return SupportEngine(
        tools or [*explorer.TOOLS, *onedrive.TOOLS],
        _Journal(),
        lambda: SupportEnvironment(tmp_path, runner, elevated, None),
    )


def _run(engine: SupportEngine, tool: str, params: dict[str, Any] | None = None) -> Run:
    plan = engine.plan(tool, params or {})
    run = engine.start(plan.id, confirmed=True)
    deadline = time.monotonic() + 20
    while (run := engine.snapshot(run.id)).status is RunStatus.RUNNING:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return run


def _check(run: Run, label: str) -> tuple[CheckStatus, str]:
    assert run.result is not None, run.error
    found = next(c for c in run.result.checks if c.label == label)
    return found.status, found.detail or ""


def _labels(run: Run) -> list[str]:
    assert run.result is not None, run.error
    return [c.label for c in run.result.checks]


# --- Explorador -----------------------------------------------------------------------------------


def test_healthy_explorer_changes_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shell = SimulatedShell(extensions=[SYNC, WINDOWS]).install(monkeypatch)
    engine = _engine(tmp_path, shell)
    plan = engine.plan("shell.diagnose", {})
    assert plan.summary is not None
    assert plan.summary.startswith("No hay nada que corregir")
    run = _run(engine, "shell.diagnose")
    assert run.status is RunStatus.SUCCEEDED, run.log
    assert _check(run, "Ventanas del Explorador")[0] is CheckStatus.OK
    assert shell.steps == []
    assert run.result is not None
    rows = run.result.tables[0].rows
    assert [r["name"] for r in rows] == ["Vendor Sync"]  # las de Windows no se listan


def test_hung_explorer_is_restarted_with_restart_manager_and_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(hung=True, blocker=(900, "SearchProtocolHost.exe")).install(monkeypatch)
    engine = _engine(tmp_path, shell)
    plan = engine.plan("shell.diagnose", {})
    status, detail = next(
        (c.status, c.detail) for c in plan.checks if c.label.startswith("Ventanas")
    )
    assert status is CheckStatus.WARN  # en la revisión no bloquea: es lo que se corrige
    assert "Las retiene SearchProtocolHost.exe" in (detail or "")
    run = _run(engine, "shell.diagnose")
    assert shell.steps == ["restart manager"]
    assert _check(run, "Reiniciar el Explorador") == (
        CheckStatus.OK,
        "Hecho mediante Restart Manager",
    )
    assert _check(run, "Explorador después")[0] is CheckStatus.OK
    assert run.result is not None
    assert run.result.verified is True
    assert any(t.id == "chains" for t in run.result.tables)


def test_when_restart_manager_fails_winlogon_reopens_the_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(hung=True, restart_manager=False).install(monkeypatch)
    run = _run(_engine(tmp_path, shell), "shell.diagnose")
    assert shell.steps == ["restart manager", "terminate 4100"]
    assert run.result is not None
    assert run.result.verified is True


def test_elevated_honey_support_never_opens_an_elevated_explorer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(hung=True, winlogon_restarts=False).install(monkeypatch)
    run = _run(_engine(tmp_path, shell, elevated=True), "shell.diagnose")
    assert "restart manager" not in shell.steps
    assert not any(s.startswith("launch explorer") for s in shell.steps)
    status, detail = _check(run, "Reiniciar el Explorador")
    assert status is CheckStatus.FAIL
    assert "Ejecutar nueva tarea" in detail


def test_extension_that_crashes_explorer_is_blocked_and_the_shell_restarted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(
        extensions=[SYNC, WINDOWS],
        loaded=[VENDOR],
        crashes={VENDOR: 3, r"C:\Windows\System32\shell32.dll": 4},
    ).install(monkeypatch)
    engine = _engine(tmp_path, shell)
    plan = engine.plan("shell.diagnose", {})
    assert plan.summary is not None
    assert "bloquear Vendor Sync" in plan.summary
    run = _run(engine, "shell.diagnose")
    assert shell.steps == [f"block {SYNC.clsid}", "restart manager"]
    status, detail = _check(run, f"Bloquear {SYNC.name}")
    assert status is CheckStatus.OK
    assert run.result is not None
    fix = next(c.fix for c in run.result.checks if c.label == f"Bloquear {SYNC.name}")
    assert fix is not None
    assert fix.tool == "shell.unblock_extension"
    # Un DLL de Windows nunca se bloquea por esta vía, aunque aparezca en más fallos.
    assert all("shell32" not in s for s in shell.steps)


def test_a_single_crash_is_not_evidence_enough(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(extensions=[SYNC], crashes={VENDOR: 1}).install(monkeypatch)
    run = _run(_engine(tmp_path, shell), "shell.diagnose")
    assert shell.steps == []
    assert f"Extensión {SYNC.name}" not in _labels(run)


def test_unblock_puts_the_extension_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shell = SimulatedShell(extensions=[SYNC], blocked={SYNC.clsid}).install(monkeypatch)
    run = _run(
        _engine(tmp_path, shell),
        "shell.unblock_extension",
        {"clsid": SYNC.clsid, "name": SYNC.name},
    )
    assert run.status is RunStatus.SUCCEEDED, run.log
    assert SYNC.clsid not in shell.blocked
    assert shell.steps[-1] == "restart manager"


def test_windows_extensions_cannot_be_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(extensions=[WINDOWS]).install(monkeypatch)
    plan = _engine(tmp_path, shell).plan("shell.block_extension", {"clsid": WINDOWS.clsid})
    assert plan.summary == "Es una extensión de Windows: no se bloquea desde aquí."


def test_folder_views_are_reset_while_the_explorer_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(views=9000).install(monkeypatch)
    engine = _engine(tmp_path, shell)
    plan = engine.plan("shell.diagnose", {"reset_views": True, "clear_thumbnails": True})
    assert any(c.label == "Vistas de carpetas" for c in plan.checks)
    run = _run(engine, "shell.diagnose", {"reset_views": True, "clear_thumbnails": True})
    assert shell.steps == ["restart manager", "reset views (closed)", "thumbnails (closed)"]
    assert _check(run, "Restablecer las vistas de carpetas")[0] is CheckStatus.OK


def test_disabled_windows_search_points_to_its_admin_fix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(search_start=4, search_running=False).install(monkeypatch)
    run = _run(
        _engine(tmp_path, shell), "shell.diagnose", {"folder": r"C:\Datos", "term": "factura"}
    )
    status, detail = _check(run, "Windows Search")
    assert status is CheckStatus.FAIL
    assert "deshabilitado" in detail
    status, detail = _check(run, "Búsqueda en la carpeta")
    assert status is CheckStatus.FAIL
    assert "recorre cada carpeta" in detail
    # La herramienta de administrador lo deja en marcha y comprueba que el índice responde.
    fixed = _run(_engine(tmp_path, shell, elevated=True), "shell.search_service")
    assert fixed.status is RunStatus.SUCCEEDED, fixed.log
    assert shell.search_running
    assert _check(fixed, "Índice")[0] is CheckStatus.OK
    assert fixed.result is not None
    assert fixed.result.verified is True


def test_folder_outside_the_index_offers_indexing_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(indexed=False).install(monkeypatch)
    run = _run(_engine(tmp_path, shell), "shell.diagnose", {"folder": r"D:\Proyectos", "term": "x"})
    assert run.result is not None
    check = next(c for c in run.result.checks if c.label == "Búsqueda en la carpeta")
    assert check.status is CheckStatus.WARN
    assert check.fix is not None
    assert check.fix.tool == "shell.indexing_options"


@pytest.mark.parametrize(
    ("index", "rows", "walk_matches", "expected"),
    [
        ("slow", 5, 5, "tarda en responder"),
        ("timeout", 5, 5, "tarda en responder"),
        ("ok", 2, 7, "le faltan elementos"),
        ("broken", 5, 5, "no responde a consultas"),
    ],
)
def test_index_problems_are_measured_and_lead_to_a_rebuild(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    index: str,
    rows: int,
    walk_matches: int,
    expected: str,
) -> None:
    shell = SimulatedShell(index=index, index_rows=rows, walk_matches=walk_matches).install(
        monkeypatch
    )
    run = _run(_engine(tmp_path, shell), "shell.diagnose", {"folder": r"C:\Datos", "term": "acta"})
    assert run.result is not None
    check = next(c for c in run.result.checks if c.label == "Búsqueda en la carpeta")
    assert expected in (check.detail or "")
    assert check.fix is not None
    assert check.fix.tool == "shell.search_rebuild"


def test_rebuild_marks_the_catalog_restarts_the_service_and_checks_it_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(index="broken").install(monkeypatch)
    run = _run(_engine(tmp_path, shell, elevated=True), "shell.search_rebuild")
    assert run.status is RunStatus.SUCCEEDED, run.log
    order = [c for c in shell.calls if c.startswith(("sc.exe stop", "reg.exe add", "sc.exe start"))]
    assert order == [
        "sc.exe stop WSearch",
        "reg.exe add HKLM\\SOFTWARE\\Microsoft\\Windows Search",
        "sc.exe start WSearch",
    ]
    assert _check(run, "Windows Search")[0] is CheckStatus.OK
    assert shell.native_writes == 1  # la API nativa se negó y se usó reg.exe (simulado)


def test_invalid_search_term_is_rejected_before_anything_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell().install(monkeypatch)
    with pytest.raises(ValueError):
        _engine(tmp_path, shell).plan("shell.diagnose", {"folder": r"C:\x", "term": "a' OR 1=1"})


def test_unreachable_network_drive_and_too_many_overlays_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from honey_support.infrastructure.support.shelldiag import NetworkDrive

    shell = SimulatedShell(
        drives=[NetworkDrive("Z:", r"\\servidor\compartido", False)],
        overlays=[f"Sync{i:02}" for i in range(18)],
    ).install(monkeypatch)
    run = _run(_engine(tmp_path, shell), "shell.diagnose")
    assert "no contesta" in _check(run, "Unidad Z:")[1]
    assert "no se ven Sync15, Sync16, Sync17" in _check(run, "Iconos superpuestos")[1]
    assert shell.steps == []  # solo se informa


def test_capture_records_with_wpr_and_stops_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(hung=True).install(monkeypatch)
    monkeypatch.setattr(explorer, "_free_bytes", lambda _p: 10 * 1024**3)
    run = _run(_engine(tmp_path, shell, elevated=True), "shell.capture", {"seconds": 10})
    assert run.status is RunStatus.SUCCEEDED, run.log
    wpr = [c for c in shell.calls if c.startswith("wpr.exe")]
    assert wpr[0] == "wpr.exe -cancel"
    assert wpr[1].startswith("wpr.exe -start GeneralProfile")
    assert wpr[-1].startswith("wpr.exe -stop")
    assert run.result is not None
    labels = [f.label for f in run.result.files]
    assert labels == ["Grabación WPR (.etl)", "Cadenas de espera durante la grabación"]


def test_capture_refuses_without_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shell = SimulatedShell().install(monkeypatch)
    monkeypatch.setattr(explorer, "_free_bytes", lambda _p: 100 * 1024**2)
    run = _run(_engine(tmp_path, shell, elevated=True), "shell.capture", {"seconds": 10})
    assert run.status is RunStatus.FAILED
    assert not any(c.startswith("wpr.exe -start") for c in shell.calls)


def test_procmon_is_used_only_when_microsoft_signed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from honey_support.application.ports import SignatureResult

    folder = tmp_path / "herramientas"
    folder.mkdir()
    (folder / "Procmon64.exe").write_bytes(b"MZ")
    monkeypatch.setattr(explorer, "check_signature", lambda _p: SignatureResult("valid", "CN=Otro"))
    assert explorer.procmon_path(tmp_path) is None
    monkeypatch.setattr(
        explorer,
        "check_signature",
        lambda _p: SignatureResult("valid", "CN=Microsoft Corporation, O=Microsoft Corporation"),
    )
    assert explorer.procmon_path(tmp_path) == str(folder / "Procmon64.exe")


# --- OneDrive -------------------------------------------------------------------------------------


def _onedrive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **state: Any) -> SimulatedOneDrive:
    shell = SimulatedShell().install(monkeypatch)
    return SimulatedOneDrive(tmp_path / "OneDrive - Empresa", shell=shell, **state).install(
        monkeypatch
    )


def test_closed_onedrive_is_opened_as_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = _onedrive(tmp_path, monkeypatch, running=False)
    engine = _engine(tmp_path, drive)
    plan = engine.plan("onedrive.diagnose", {})
    assert plan.summary is not None
    assert plan.summary.startswith("Se va a abrir OneDrive")
    run = _run(engine, "onedrive.diagnose")
    assert drive.steps == ["launch OneDrive.exe /background"]
    assert _check(run, "Abrir OneDrive")[0] is CheckStatus.OK
    assert run.result is not None
    assert run.result.verified is True


def test_elevated_honey_support_opens_onedrive_through_the_explorer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = _onedrive(tmp_path, monkeypatch, running=False)
    from honey_support.infrastructure.windows import shellprobe

    monkeypatch.setattr(shellprobe, "shell_processes", lambda: [object()])
    run = _run(_engine(tmp_path, drive, elevated=True), "onedrive.diagnose")
    assert drive.steps == [f"launch explorer.exe {drive.folder.parent / 'OneDrive.exe'}"]
    assert _check(run, "Abrir OneDrive")[0] is CheckStatus.OK


def test_upload_test_restarts_a_stuck_client_and_measures_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = _onedrive(tmp_path, monkeypatch, stuck_until_restart=True)
    run = _run(_engine(tmp_path, drive), "onedrive.diagnose", {"upload_test": True})
    assert drive.steps == ["launch OneDrive.exe /shutdown", "launch OneDrive.exe /background"]
    assert _check(run, "Prueba de subida")[0] is CheckStatus.OK
    assert list(drive.folder.iterdir()) == []  # el archivo de prueba se borró
    assert run.result is not None
    assert run.result.verified is True


def test_upload_that_never_syncs_offers_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = _onedrive(tmp_path, monkeypatch, syncs=False)
    run = _run(_engine(tmp_path, drive), "onedrive.diagnose", {"upload_test": True})
    assert run.result is not None
    check = next(c for c in run.result.checks if c.label == "Prueba de subida")
    assert check.status is CheckStatus.FAIL
    assert check.fix is not None
    assert check.fix.tool == "onedrive.reset"
    assert run.result.verified is False
    assert list(drive.folder.iterdir()) == []


def test_files_that_cannot_sync_and_company_limits_are_explained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = _onedrive(
        tmp_path,
        monkeypatch,
        problems=[("Contratos\\acta:final.docx", "Tiene un carácter no admitido")],
        policy_values=[("UploadBandwidthLimit", "equipo", 125)],
        items=350_000,
    )
    run = _run(_engine(tmp_path, drive), "onedrive.diagnose")
    assert _check(run, "Archivos que no se suben (Business1)")[0] is CheckStatus.FAIL
    assert "125 KB/s (unos 1.0 Mbps)" in _check(run, "Directiva de la empresa")[1]
    assert _check(run, "Cantidad de elementos (Business1)")[0] is CheckStatus.WARN
    assert run.result is not None
    problems = next(t for t in run.result.tables if t.id == "problems")
    assert problems.rows[0]["path"] == "Contratos\\acta:final.docx"
    assert drive.steps == []  # lo que es de la empresa o del usuario no se toca


def test_missing_cloud_filter_is_enabled_by_the_admin_tool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = _onedrive(tmp_path, monkeypatch, filter_start=4)
    run = _run(_engine(tmp_path, drive), "onedrive.diagnose")
    assert run.result is not None
    check = next(c for c in run.result.checks if c.label == "Filtro de archivos en la nube")
    assert check.fix is not None
    assert check.fix.tool == "onedrive.cloud_filter"
    fixed = _run(_engine(tmp_path, drive, elevated=True), "onedrive.cloud_filter")
    assert fixed.status is RunStatus.SUCCEEDED, fixed.log
    assert drive.filter_start == 2
    assert fixed.result is not None
    assert fixed.result.verified is True


def test_unregistered_sync_root_is_fixed_by_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = _onedrive(tmp_path, monkeypatch, registered=False)
    run = _run(_engine(tmp_path, drive), "onedrive.reset")
    assert drive.steps[0] == "launch OneDrive.exe /reset"
    assert _check(run, "Carpeta registrada en Windows")[0] is CheckStatus.OK


def test_without_client_or_account_nothing_is_attempted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive = _onedrive(tmp_path, monkeypatch, installed=False)
    run = _run(_engine(tmp_path, drive), "onedrive.diagnose", {"upload_test": True})
    assert _check(run, "Cliente de OneDrive")[0] is CheckStatus.FAIL
    assert drive.steps == []
    drive = _onedrive(tmp_path / "b", monkeypatch, account=False)
    run = _run(_engine(tmp_path, drive), "onedrive.diagnose", {"upload_test": True})
    assert _check(run, "Cuenta")[0] is CheckStatus.FAIL
    assert drive.steps == []


def test_explorer_crashes_in_the_onedrive_extension_are_shared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shell = SimulatedShell(
        crashes={r"C:\Program Files\Microsoft OneDrive\26.1\FileSyncShell64.dll": 2}
    ).install(monkeypatch)
    drive = SimulatedOneDrive(tmp_path / "OneDrive", shell=shell).install(monkeypatch)
    run = _run(_engine(tmp_path, drive), "onedrive.diagnose")
    assert run.result is not None
    check = next(c for c in run.result.checks if c.label == "Fallos recientes")
    assert "Explorador 2 veces" in (check.detail or "")
    assert check.fix is not None
    assert check.fix.tool == "shell.diagnose"
