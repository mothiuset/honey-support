"""Diagnóstico compartido del Explorador, Windows Search y OneDrive.

Lo usan los dos solucionadores («El Explorador está lento o se bloquea» y «OneDrive no
sincroniza»): ninguno repite la lectura de eventos, del índice, de las extensiones ni del estado
del Shell. Todo aquí es de solo lectura.

Las funciones que hablan con el sistema son de módulo: las pruebas de escenario las reemplazan.
Las que necesitan un programa (`wevtutil`, PowerShell) reciben un `Run`, que en la revisión previa
es el ejecutor del entorno y durante la ejecución es `ctx.command` con su registro.
"""

from __future__ import annotations

import json
import os
import re
import winreg
import xml.etree.ElementTree as ElementTree  # noqa: S405 - XML de wevtutil, sin DTD
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from pathlib import Path

from honey_support.application.ports import CancelToken
from honey_support.application.support.ports import (
    CommandFailed,
    CommandOutput,
    SupportEnvironment,
    ToolContext,
    UserSession,
)
from honey_support.domain.shell import (
    AppEvent,
    ExtensionRef,
    IndexTiming,
    ScopeRule,
    WaitChain,
    blocking_process,
    crash_modules,
    extension_for_module,
    index_queries,
)
from honey_support.domain.support import Check, CheckStatus
from honey_support.infrastructure.windows import shellext, shellprobe
from honey_support.infrastructure.windows.netdiag import tcp_port_open
from honey_support.infrastructure.windows.powershell import ASCII_EMIT
from honey_support.infrastructure.windows.session import current_user_sid

from .runner import tool_path
from .winops import POWERSHELL

WEVTUTIL = tool_path("wevtutil.exe")
Run = Callable[[list[str], float], CommandOutput]
_DAY_MS = 86_400_000


def env_run(env: SupportEnvironment) -> Run:
    """Para la revisión previa: sin registro de ejecución, con su propio límite de tiempo."""
    return lambda args, timeout: env.runner.run(args, timeout_s=timeout, cancel=CancelToken())


def ctx_run(ctx: ToolContext) -> Run:
    """Durante la ejecución: cada comando queda en el registro que ve el técnico."""
    return lambda args, timeout: ctx.command(args, timeout_s=timeout, quiet=True)


def advisory(checks: Sequence[Check]) -> list[Check]:
    """Para la revisión previa: lo que el solucionador corrige o señala no impide empezar (en la
    revisión, rojo significa «resuélvalo antes»). Se muestra como aviso; el resultado dirá cómo
    quedó cada cosa."""
    return [
        c.model_copy(update={"status": CheckStatus.WARN}) if c.status is CheckStatus.FAIL else c
        for c in checks
    ]


def at_start(check: Check, detail: str | None = None) -> Check:
    """Cómo estaba algo que se corrigió: un dato del inicio, no una falla del resultado (el
    resultado es el estado al terminar, en su propia verificación)."""
    return check.model_copy(
        update={
            "label": f"{check.label} al empezar",
            "status": CheckStatus.INFO,
            "detail": detail if detail is not None else check.detail,
            "fix": None,
        }
    )


def _safe(run: Run, args: list[str], timeout: float) -> CommandOutput | None:
    try:
        return run(args, timeout)
    except CommandFailed:
        return None


# --- Eventos --------------------------------------------------------------------------------------

_APP_QUERY = (
    "*[System[((Provider[@Name='Application Error'] and EventID=1000) or "
    "(Provider[@Name='Application Hang'] and EventID=1002)) and "
    "TimeCreated[timediff(@SystemTime) <= {ms}]]]"
)
_SEARCH_QUERY = (
    "*[System[Provider[@Name='Microsoft-Windows-Search'] and (Level=1 or Level=2) and "
    "TimeCreated[timediff(@SystemTime) <= {ms}]]]"
)
_NS = re.compile(r"\{[^}]*\}")


def _events_xml(run: Run, query: str, count: int) -> list[ElementTree.Element]:
    output = _safe(
        run, [WEVTUTIL, "qe", "Application", f"/q:{query}", f"/c:{count}", "/rd:true", "/f:xml"], 60
    )
    if output is None or not output.ok or not output.stdout.strip():
        return []
    try:
        root = ElementTree.fromstring(f"<r>{output.stdout}</r>")  # noqa: S314 - salida de wevtutil
    except ElementTree.ParseError:
        return []
    for element in root.iter():
        element.tag = _NS.sub("", element.tag)
    return list(root.findall("Event"))


def _data(event: ElementTree.Element) -> tuple[dict[str, str], list[str]]:
    named: dict[str, str] = {}
    ordered: list[str] = []
    for item in event.findall("EventData/Data"):
        value = (item.text or "").strip()
        ordered.append(value)
        if item.get("Name"):
            named[item.get("Name") or ""] = value
    return named, ordered


def app_events(run: Run, days: int = 14, count: int = 300) -> list[AppEvent]:
    """Fallos (1000) y cuelgues (1002) de aplicaciones: nombre y módulo culpable, sin rutas de
    documentos (solo la del módulo, que es un programa)."""
    found = []
    for event in _events_xml(run, _APP_QUERY.format(ms=days * _DAY_MS), count):
        event_id = (event.findtext("System/EventID") or "").strip()
        created = event.find("System/TimeCreated")
        at = created.get("SystemTime", "") if created is not None else ""
        named, ordered = _data(event)
        app = named.get("AppName") or (ordered[0] if ordered else "")
        if event_id == "1000":
            module = named.get("ModulePath") or (ordered[11] if len(ordered) > 11 else "")
            module = module or named.get("ModuleName") or (ordered[3] if len(ordered) > 3 else "")
            found.append(AppEvent("crash", app, module or None, at))
        elif event_id == "1002":
            found.append(AppEvent("hang", app, None, at))
    return found


@dataclass(frozen=True)
class SearchErrors:
    count: int
    ids: dict[str, int]


def search_errors(run: Run, days: int = 7) -> SearchErrors:
    ids: dict[str, int] = {}
    events = _events_xml(run, _SEARCH_QUERY.format(ms=days * _DAY_MS), 200)
    for event in events:
        event_id = (event.findtext("System/EventID") or "?").strip()
        ids[event_id] = ids.get(event_id, 0) + 1
    return SearchErrors(len(events), ids)


# --- Windows Search -------------------------------------------------------------------------------

_SEARCH = r"SOFTWARE\Microsoft\Windows Search"
_SEARCH_POLICIES = r"SOFTWARE\Policies\Microsoft\Windows\Windows Search"
_WSEARCH = r"SYSTEM\CurrentControlSet\Services\WSearch"
_RULES = r"SOFTWARE\Microsoft\Windows Search\CrawlScopeManager\Windows\SystemIndex"
_VIEW = winreg.KEY_READ | winreg.KEY_WOW64_64KEY


def _values(path: str) -> dict[str, object]:
    found: dict[str, object] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, _VIEW) as key:
            index = 0
            while True:
                try:
                    name, value, _ = winreg.EnumValue(key, index)
                except OSError:
                    break
                found[name] = value
                index += 1
    except OSError:
        pass
    return found


def _subkeys(path: str) -> list[str]:
    found = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path, 0, _VIEW) as key:
            index = 0
            while True:
                try:
                    found.append(winreg.EnumKey(key, index))
                except OSError:
                    break
                index += 1
    except OSError:
        pass
    return found


@dataclass(frozen=True)
class SearchConfig:
    installed: bool
    start: int | None  # 2 automático, 3 manual, 4 deshabilitado
    delayed: bool
    running: bool
    setup_completed: bool | None
    catalog_bytes: int | None
    policies: tuple[str, ...]  # nombres de las directivas de Windows Search (solo se leen)
    rules: tuple[ScopeRule, ...]


def _catalog_size(data_directory: str | None) -> int | None:
    base = Path(
        os.path.expandvars(data_directory)
        if data_directory
        else Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData"))
        / "Microsoft"
        / "Search"
        / "Data"
    )
    total, seen = 0, False
    for folder in (base / "Applications" / "Windows",):
        try:
            for entry in os.scandir(folder):
                if entry.is_file(follow_symlinks=False) and entry.name.lower().startswith(
                    "windows"
                ):
                    total += entry.stat(follow_symlinks=False).st_size
                    seen = True
        except OSError:
            return None
    return total if seen else None


def search_config() -> SearchConfig:
    service = _values(_WSEARCH)
    search = _values(_SEARCH)
    rules = []
    for group in ("WorkingSetRules", "DefaultRules"):
        for key in _subkeys(f"{_RULES}\\{group}"):
            values = _values(f"{_RULES}\\{group}\\{key}")
            url = values.get("URL")
            if isinstance(url, str):
                rules.append(
                    ScopeRule(
                        url,
                        values.get("Include") == 1,
                        group == "DefaultRules" or values.get("Default") == 1,
                        values.get("Policy") == 1,
                    )
                )
    start = service.get("Start")
    completed = search.get("SetupCompletedSuccessfully")
    data = search.get("DataDirectory")
    return SearchConfig(
        installed=bool(service),
        start=start if isinstance(start, int) else None,
        delayed=any(k.lower() == "delayedautostart" and v == 1 for k, v in service.items()),
        running=bool(shellprobe.processes({"SearchIndexer.exe"})),
        setup_completed=None if completed is None else completed == 1,
        catalog_bytes=_catalog_size(data if isinstance(data, str) else None),
        policies=tuple(sorted(_values(_SEARCH_POLICIES))),
        rules=tuple(rules),
    )


_INDEX_SCRIPT = (
    r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$request = ($input | Out-String) | ConvertFrom-Json
"""
    + ASCII_EMIT
    + r"""
$out = @{}
try {
  $c = New-Object -ComObject ADODB.Connection
  $c.Open("Provider=Search.CollatorDSO;Extended Properties='Application=Windows';")
  foreach ($q in $request) {
    $sw = [Diagnostics.Stopwatch]::StartNew(); $first = $null; $n = 0
    try {
      $r = New-Object -ComObject ADODB.Recordset
      $r.Open($q.sql, $c)
      while (-not $r.EOF) {
        if ($null -eq $first) { $first = $sw.Elapsed.TotalMilliseconds }
        $n++; $r.MoveNext()
      }
      $r.Close()
      $total = $sw.Elapsed.TotalMilliseconds
      $out[$q.key] = @{ ok = $true; rows = $n; first = $first; total = $total }
    } catch {
      $message = "$($_.Exception.Message)"
      $out[$q.key] = @{ ok = $false; error = $message; total = $sw.Elapsed.TotalMilliseconds }
    }
  }
  $c.Close()
} catch {
  $out['connection'] = "$($_.Exception.Message)"
}
Emit $out
"""
)


@dataclass(frozen=True)
class IndexProbe:
    scope_indexed: bool | None  # el catálogo tiene algo de esa carpeta
    prefix: IndexTiming | None
    substring: IndexTiming | None
    error: str | None = None


def query_index(
    command: Callable[[list[str], float, str], CommandOutput],
    folder: str,
    term: str | None,
    timeout_s: float = 45.0,
) -> IndexProbe:
    """Consulta directa al catálogo (SystemIndex) en un proceso aparte: si el índice se cuelga,
    se termina ese proceso y Honey Support sigue. El término se valida antes de armar la
    consulta."""
    queries = index_queries(folder, term or "a", 500)
    wanted = ["scope", "prefix", "substring"] if term else ["scope"]
    payload = json.dumps([{"key": k, "sql": queries[k]} for k in wanted], ensure_ascii=True)
    args = [POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", _INDEX_SCRIPT]
    try:
        output = command(args, timeout_s, payload)
    except CommandFailed:
        timed_out = IndexTiming(False, timed_out=True, error="Sin respuesta del índice")
        return IndexProbe(None, timed_out, None, "El índice no respondió a tiempo")
    try:
        data = json.loads(output.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return IndexProbe(None, None, None, (output.text or "Sin respuesta")[-300:])
    if "connection" in data:
        return IndexProbe(None, None, None, str(data["connection"])[:300])

    def timing(key: str) -> IndexTiming | None:
        item = data.get(key)
        if not isinstance(item, dict):
            return None
        return IndexTiming(
            bool(item.get("ok")),
            int(item.get("rows") or 0),
            item.get("first"),
            item.get("total"),
            item.get("error"),
        )

    scope = timing("scope")
    return IndexProbe(
        None if scope is None or not scope.ok else scope.rows > 0,
        timing("prefix"),
        timing("substring"),
    )


def env_stdin(env: SupportEnvironment) -> Callable[[list[str], float, str], CommandOutput]:
    return lambda args, timeout, data: env.runner.run(
        args, timeout_s=timeout, cancel=CancelToken(), stdin=data
    )


def ctx_stdin(ctx: ToolContext) -> Callable[[list[str], float, str], CommandOutput]:
    return lambda args, timeout, data: ctx.command(args, timeout_s=timeout, stdin=data, quiet=True)


# --- Unidades de red ------------------------------------------------------------------------------


@dataclass(frozen=True)
class NetworkDrive:
    letter: str
    remote: str
    reachable: bool | None


def _mapped(session: UserSession | None) -> list[tuple[str, str]]:
    hive, prefix = winreg.HKEY_CURRENT_USER, ""
    if session is not None and current_user_sid() != session.sid:
        hive, prefix = winreg.HKEY_USERS, session.sid + "\\"
    found = []
    try:
        with winreg.OpenKey(hive, prefix + "Network", 0, _VIEW) as key:
            index = 0
            while True:
                try:
                    letter = winreg.EnumKey(key, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(key, letter) as drive:
                        remote, _ = winreg.QueryValueEx(drive, "RemotePath")
                    found.append((letter.upper() + ":", str(remote)))
                except OSError:
                    continue
    except OSError:
        pass
    return found


def network_drives(session: UserSession | None, timeout_s: float = 1.5) -> list[NetworkDrive]:
    """Unidades asignadas y si su servidor contesta en el puerto 445. Una unidad caída hace que
    el Explorador espere al abrir «Este equipo» o un cuadro de diálogo."""
    drives = _mapped(session)
    if not drives:
        return []

    def reach(remote: str) -> bool | None:
        host = remote.lstrip("\\").split("\\", 1)[0]
        return tcp_port_open(host, 445, timeout_s) if host else None

    with ThreadPoolExecutor(max_workers=min(8, len(drives))) as pool:
        futures = [pool.submit(reach, remote) for _, remote in drives]
        results = []
        for (letter, remote), future in zip(drives, futures, strict=True):
            try:
                results.append(NetworkDrive(letter, remote, future.result(timeout=timeout_s + 2)))
            except FutureTimeout:
                results.append(NetworkDrive(letter, remote, False))
    return results


# --- Estado del Explorador ahora ------------------------------------------------------------------


@dataclass
class ShellHealth:
    running: bool
    shell_pid: int | None
    windows: int = 0
    unresponsive: int = 0
    slowest_ms: float = 0.0
    chains: list[WaitChain] = field(default_factory=list)
    blocker: int | None = None  # proceso ajeno que retiene al Explorador
    names: dict[int, str] = field(default_factory=dict)
    cpu_percent: float | None = None
    handles: int | None = None
    working_set: int | None = None

    @property
    def hung(self) -> bool:
        return self.unresponsive > 0


def shell_health(sample_s: float = 1.0, timeout_ms: int = 2000) -> ShellHealth:
    """Ventanas del Explorador que no responden y, si las hay, a qué esperan sus hilos."""
    shells = shellprobe.shell_processes()
    if not shells:
        return ShellHealth(False, None)
    main = max(shells, key=lambda p: p.threads)
    probes = shellprobe.probe_windows([p.pid for p in shells], timeout_ms=timeout_ms)
    stuck = [p for p in probes if not p.responded or p.hung]
    health = ShellHealth(
        True,
        main.pid,
        windows=len(probes),
        unresponsive=len(stuck),
        slowest_ms=max((p.ms for p in probes), default=0.0),
    )
    if stuck:
        # Primero los hilos dueños de las ventanas colgadas; después el resto del proceso.
        for pid in {p.pid for p in stuck}:
            first = [p.tid for p in stuck if p.pid == pid]
            health.chains.extend(shellprobe.wait_chains(pid, first + shellprobe.threads_of(pid)))
        health.names = shellprobe.process_names()
        health.blocker = blocking_process(health.chains)
    activity = shellprobe.sample([main], sample_s)
    if activity:
        health.cpu_percent = activity[0].cpu_percent
        health.handles = activity[0].handles
        health.working_set = activity[0].working_set
    return health


def loaded_third_party(pid: int | None) -> list[str]:
    """DLL de terceros cargados en el Explorador (fuera de la carpeta de Windows)."""
    if pid is None:
        return []
    modules = shellprobe.loaded_modules(pid) or []
    system = os.path.normcase(os.environ.get("SYSTEMROOT") or r"C:\Windows")
    return [m for m in modules if not os.path.normcase(m).startswith(system)]


# --- Extensiones con evidencia --------------------------------------------------------------------


@dataclass(frozen=True)
class Suspect:
    extension: shellext.ShellExtension
    crashes: int
    loaded: bool


def suspects(
    extensions: Sequence[shellext.ShellExtension],
    events: Sequence[AppEvent],
    loaded: Sequence[str],
    *,
    app: str = "explorer.exe",
    minimum: int = 2,
) -> list[Suspect]:
    """Extensiones de terceros que los eventos señalan como culpables de fallos del Explorador.
    Solo cuenta la evidencia: un DLL de Windows nunca es sospechoso por esta vía."""
    refs = [ExtensionRef(e.clsid, e.name, e.dll, e.system) for e in extensions if e.dll]
    by_clsid = {(e.clsid, e.dll): e for e in extensions}
    loaded_names = {Path(m).name.lower() for m in loaded}
    counts: dict[tuple[str, str | None], int] = {}
    for module, times in crash_modules(events, app).items():
        ref = extension_for_module(module, refs)
        if ref is None or ref.system:
            continue
        counts[(ref.clsid, ref.dll)] = counts.get((ref.clsid, ref.dll), 0) + times
    found = []
    for key, times in counts.items():
        extension = by_clsid.get(key)
        if extension is None or times < minimum or extension.blocked:
            continue
        loaded_now = bool(extension.dll) and Path(extension.dll or "").name.lower() in loaded_names
        found.append(Suspect(extension, times, loaded_now))
    return sorted(found, key=lambda s: -s.crashes)
