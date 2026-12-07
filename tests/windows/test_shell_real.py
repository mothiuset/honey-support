"""Lectores del Explorador, Windows Search y OneDrive contra el Windows real, en solo lectura.

No se reinicia el Explorador, no se toca Windows Search ni OneDrive: lo que cambia el equipo se
prueba en la simulación (`test_scenarios_explorer`) y queda como validación pendiente.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path

import pytest

from honey_support.application.ports import CancelToken
from honey_support.domain.shell import valid_term
from honey_support.infrastructure.support import shelldiag
from honey_support.infrastructure.support.runner import SystemCommandRunner
from honey_support.infrastructure.windows import cloudfiles, launcher, shellext, shellprobe
from honey_support.infrastructure.windows.process import ProcessRunner
from honey_support.infrastructure.windows.session import current_session

pytestmark = pytest.mark.windows_real

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
_kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
_kernel32.ReleaseMutex.argtypes = (wintypes.HANDLE,)
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD


def _run() -> shelldiag.Run:
    runner = SystemCommandRunner(ProcessRunner())
    return lambda args, timeout: runner.run(args, timeout_s=timeout, cancel=CancelToken())


def _stdin() -> object:
    runner = SystemCommandRunner(ProcessRunner())
    return lambda args, timeout, data: runner.run(
        args, timeout_s=timeout, cancel=CancelToken(), stdin=data
    )


# --- Procesos, ventanas y cadenas de espera ------------------------------------------------------------


def test_wait_chain_traversal_finds_the_thread_that_holds_a_mutex() -> None:
    """Un hilo espera un mutex que otro retiene: Windows debe nombrar al dueño."""
    mutex = _kernel32.CreateMutexW(None, False, None)
    owner_ready, release = threading.Event(), threading.Event()
    ids: dict[str, int] = {}

    def owner() -> None:
        ids["owner"] = int(_kernel32.GetCurrentThreadId())
        _kernel32.WaitForSingleObject(mutex, 0xFFFFFFFF)
        owner_ready.set()
        release.wait(10)
        _kernel32.ReleaseMutex(mutex)

    def waiter() -> None:
        ids["waiter"] = int(_kernel32.GetCurrentThreadId())
        _kernel32.WaitForSingleObject(mutex, 10_000)
        _kernel32.ReleaseMutex(mutex)

    first = threading.Thread(target=owner, daemon=True)
    first.start()
    owner_ready.wait(5)
    second = threading.Thread(target=waiter, daemon=True)
    second.start()
    time.sleep(0.5)
    try:
        chains = shellprobe.wait_chains(os.getpid(), [ids["waiter"]])
    finally:
        release.set()
        first.join(5)
        second.join(5)
        _kernel32.CloseHandle(mutex)
    assert len(chains) == 1
    chain = chains[0]
    assert chain.blocked
    assert chain.waits_on == "un mutex"
    assert chain.owner is not None
    assert chain.owner.tid == ids["owner"]
    assert chain.owner.pid == os.getpid()


def test_activity_and_modules_of_this_process() -> None:
    me = [p for p in shellprobe.processes() if p.pid == os.getpid()]
    assert me
    assert me[0].threads >= 1
    activity = shellprobe.sample(me, 0.3)[0]
    assert activity.working_set and activity.working_set > 1_000_000
    assert activity.handles and activity.handles > 10
    modules = shellprobe.loaded_modules(os.getpid()) or []
    assert any(Path(m).name.lower() == "kernel32.dll" for m in modules)


def test_explorer_windows_are_probed_without_waiting_on_a_hung_one() -> None:
    shells = shellprobe.shell_processes()
    if not shells:
        pytest.skip("Esta sesión no tiene Explorador")
    started = time.monotonic()
    probes = shellprobe.probe_windows([p.pid for p in shells], timeout_ms=1000)
    # Una ventana por hilo como mucho espera el tiempo límite: con 40 ventanas, segundos.
    assert time.monotonic() - started < 15
    assert all(p.pid in {s.pid for s in shells} for p in probes)


def test_shell_health_is_bounded() -> None:
    started = time.monotonic()
    health = shelldiag.shell_health(sample_s=0.3, timeout_ms=1000)
    assert time.monotonic() - started < 30
    if health.running:
        assert health.shell_pid is not None
        assert health.windows >= 0


# --- Extensiones, eventos y Windows Search -----------------------------------------------------------


def test_shell_extension_inventory_reads_the_registry() -> None:
    started = time.monotonic()
    found = shellext.inventory(current_session())
    assert time.monotonic() - started < 20
    assert found.extensions, "Windows siempre registra extensiones propias"
    assert any(e.system for e in found.extensions)
    for extension in found.extensions:
        assert extension.clsid.startswith("{") and extension.clsid.endswith("}")
        assert extension.kind_label
    assert all(key.startswith("{") for key in found.blocked)


def test_application_events_parse_on_this_machine() -> None:
    events = shelldiag.app_events(_run(), days=30)
    for event in events:
        assert event.kind in ("crash", "hang")
        assert event.app
    errors = shelldiag.search_errors(_run(), days=7)
    assert errors.count >= 0


def test_windows_search_configuration_and_a_direct_index_query() -> None:
    config = shelldiag.search_config()
    if not config.installed or not config.running:
        pytest.skip("Windows Search no está en marcha en este equipo")
    assert config.start in (2, 3)
    assert config.rules, "Windows define reglas de alcance por omisión"
    profile = os.environ["USERPROFILE"]
    assert valid_term("a")
    probe = shelldiag.query_index(_stdin(), profile, "a", timeout_s=60)  # type: ignore[arg-type]
    assert probe.error is None, probe.error
    assert probe.prefix is not None
    assert probe.prefix.ok
    assert probe.prefix.total_ms is not None


def test_network_drives_never_hang() -> None:
    started = time.monotonic()
    drives = shelldiag.network_drives(current_session(), timeout_s=1.0)
    assert time.monotonic() - started < 15
    assert all(d.letter.endswith(":") for d in drives)


# --- Cloud Files: recorrer sin descargar ------------------------------------------------------------


def test_scan_counts_names_and_never_follows_a_junction(tmp_path: Path) -> None:
    root = tmp_path / "OneDrive"
    (root / "Docs").mkdir(parents=True)
    (root / "Docs" / "informe.docx").write_bytes(b"x" * 100)
    (root / "Docs" / "~$informe.docx").write_bytes(b"x")
    # Termina en espacio: Windows lo quita salvo con el prefijo de ruta larga.
    os.mkdir("\\\\?\\" + str(root / "fin "))  # noqa: PTH102
    outside = tmp_path / "fuera"
    outside.mkdir()
    (outside / "no-debe-contarse.txt").write_bytes(b"x")
    subprocess.run(
        ["cmd.exe", "/c", "mklink", "/J", str(root / "union"), str(outside)],
        check=True,
        capture_output=True,
    )
    result = cloudfiles.scan(str(root), budget_s=10)
    assert result.complete
    assert result.files == 2
    assert result.open_documents == 1
    assert result.other_links == 1
    reasons = dict(result.problems)
    assert reasons["fin "] == "Empieza o termina con un espacio"
    assert reasons["union"].startswith("Es un vínculo")
    assert result.local_bytes == 101


def test_a_regular_file_is_not_a_placeholder(tmp_path: Path) -> None:
    file = tmp_path / "local.txt"
    file.write_text("x", encoding="utf-8")
    state = cloudfiles.file_state(str(file))
    assert state in (None, 0)
    assert not cloudfiles.in_sync(state)


def test_onedrive_scan_does_not_download_online_only_files() -> None:
    accounts = [a for a in cloudfiles.accounts(current_session()) if a.exists and a.folder]
    if not accounts:
        pytest.skip("Sin OneDrive configurado en este equipo")
    folder = accounts[0].folder or ""
    before = _online_only(folder)
    result = cloudfiles.scan(folder, budget_s=15)
    assert result.items >= 0
    if not before:
        pytest.skip("No hay archivos solo en la nube para comprobar que no se descargan")
    after = _online_only(folder)
    assert before <= after, "El recorrido descargó archivos que estaban solo en la nube"


def _online_only(folder: str, limit: int = 200) -> set[str]:
    found: set[str] = set()
    with cloudfiles.exposed_placeholders():
        for current, dirs, files in os.walk(folder):
            dirs[:] = [
                d
                for d in dirs
                if not Path(current, d).lstat().st_file_attributes & 0x40000  # RECALL_ON_OPEN
            ]
            for name in files:
                attributes = Path(current, name).lstat().st_file_attributes
                if attributes & 0x400000:  # RECALL_ON_DATA_ACCESS
                    found.add(str(Path(current, name)))
                if len(found) >= limit:
                    return found
    return found


def test_onedrive_configuration_reads_without_personal_data() -> None:
    session = current_session()
    for root in cloudfiles.sync_roots(session):
        assert "@" not in root.kind and "@" not in root.provider
    for account in cloudfiles.accounts(session):
        assert account.kind in ("Personal", "Empresa")
    client = cloudfiles.client(session)
    if client.path:
        assert Path(client.path).name.lower() == "onedrive.exe"
    state = cloudfiles.cloud_filter()
    assert state.installed, "CldFlt viene con Windows 10 1709 y posteriores"


def test_detached_launch_returns_a_pid_of_a_process_that_outlives_the_call() -> None:
    pid = launcher.launch_detached(
        str(Path(os.environ["SYSTEMROOT"]) / "System32" / "cmd.exe"), ["/c", "exit", "0"]
    )
    assert isinstance(pid, int) and pid > 0
