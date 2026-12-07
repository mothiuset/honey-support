"""«El Explorador está lento o se bloquea»: medir, encontrar la causa y arreglar solo esa causa.

Diagnóstico (solo lectura, con los lectores compartidos de `shelldiag`):
- Ventanas del Explorador que no responden y, si las hay, sus cadenas de espera: qué espera cada
  hilo y qué proceso lo retiene (Wait Chain Traversal, la API de «Analizar la cadena de espera»).
- Fallos y cuelgues del Explorador en el registro de Aplicación, con el módulo culpable, cruzados
  con las extensiones del Shell registradas: una extensión de terceros que lo tumba se señala con
  sus fallos, no por sospecha.
- Windows Search: servicio, catálogo, reglas de alcance y una consulta directa al índice medida
  (prefijo y subcadena) frente al recorrido de la carpeta sin descargar nada: así se distingue un
  índice lento, una carpeta fuera del índice, un disco lento o un Explorador trabado.
- Unidades de red caídas, superposiciones de iconos de más y vistas de carpetas acumuladas.

Arreglos, cada uno solo si su evidencia está y verificado después:
- Bloquear la extensión que hace fallar al Explorador (lista «Blocked» del usuario, con respaldo
  .reg y desbloqueo en un clic).
- Reiniciar el Explorador con el Restart Manager (vuelve con sus ventanas); si no atiende, se
  termina y Winlogon lo reabre con el usuario de la sesión. Nunca se abre un Explorador elevado.
- Vistas de carpetas y caché de miniaturas, solo si el técnico lo elige (con respaldo .reg).
- Windows Search: servicio y reconstrucción del catálogo en herramientas aparte, que piden
  administrador; aquí se ofrecen con su evidencia.
"""

from __future__ import annotations

import os
import shutil
import time
import winreg
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from honey_support.application.support.context import Attempt, first_that_works
from honey_support.application.support.ports import SupportEnvironment, ToolContext, UserSession
from honey_support.domain.shell import (
    IndexTiming,
    SearchCause,
    SearchVerdict,
    WalkTiming,
    describe_chain,
    overlay_order,
    scope_included,
    search_verdict,
    valid_term,
)
from honey_support.domain.support import (
    Check,
    CheckStatus,
    ColumnKind,
    FileRef,
    Risk,
    Tone,
    ToolResult,
)
from honey_support.infrastructure.windows import cloudfiles, launcher, shellext, shellprobe
from honey_support.infrastructure.windows.session import user_registry_key
from honey_support.infrastructure.windows.wintrust import check_signature

from .. import shelldiag
from ..base import (
    Params,
    SupportTool,
    col,
    fact,
    flag,
    link,
    number,
    step,
    table,
    text,
    tool,
)
from ..runner import tool_path
from ..winops import service_state, set_start_mode, start_service, stop_service
from .registry import REG, export_key, refuse_policy, split

CATEGORY = "Explorador y OneDrive"
EXPLORER = str(Path(os.environ.get("SYSTEMROOT") or r"C:\Windows") / "explorer.exe")
CONTROL = tool_path("control.exe")
WPR = tool_path("wpr.exe")
SC = tool_path("sc.exe")
BLOCKED = "HKCU\\" + shellext.BLOCKED_KEY
BAGS = r"HKCU\Software\Classes\Local Settings\Software\Microsoft\Windows\Shell"
_BAGS_LIMIT = 5000  # Windows recuerda 5000 carpetas por omisión; más, y abrir una tarda
_PATH = r"[A-Za-z]:\\[^<>\"|?*\x00]{0,400}"
_TERM = r"[\w .,()\-]{1,80}"
_RESTART_WAIT_S = 20.0
_INDEX_POLL_S = 5.0  # el catálogo tarda unos segundos en aceptar consultas al arrancar
_SAMPLE_S = 4.0  # cada cuánto se toman las cadenas de espera durante una grabación

# --- Lo que se lee del equipo (funciones de módulo: las pruebas las reemplazan) -------------------


def health() -> shelldiag.ShellHealth:
    return shelldiag.shell_health()


def extension_inventory(session: UserSession | None) -> shellext.Inventory:
    return shellext.inventory(session)


def loaded_modules(pid: int | None) -> list[str]:
    return shelldiag.loaded_third_party(pid)


def search_config() -> shelldiag.SearchConfig:
    return shelldiag.search_config()


def network_drives(session: UserSession | None) -> list[shelldiag.NetworkDrive]:
    return shelldiag.network_drives(session)


def walk(folder: str, term: str | None, budget_s: float = 15.0) -> WalkTiming:
    """El mismo nombre buscado recorriendo la carpeta, como el Explorador fuera del índice."""
    scan = cloudfiles.scan(folder, budget_s=budget_s, match=term)
    return WalkTiming(
        scan.items, scan.matches, scan.seconds, scan.complete, scan.folders_not_downloaded
    )


def view_count(session: UserSession | None) -> int:
    hive, sub, _short = split(user_registry_key(BAGS + r"\Bags", session))
    try:
        with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ) as key:
            return int(winreg.QueryInfoKey(key)[0])
    except OSError:
        return 0


def thumbnail_folder(session: UserSession | None) -> Path:
    local = session.local_appdata if session else os.environ.get("LOCALAPPDATA", "")
    return Path(local) / "Microsoft" / "Windows" / "Explorer"


def thumbnail_bytes(session: UserSession | None) -> int:
    total = 0
    try:
        for entry in os.scandir(thumbnail_folder(session)):
            if entry.name.lower().startswith(("thumbcache_", "iconcache_")):
                total += entry.stat().st_size
    except OSError:
        pass
    return total


# --- Diagnóstico ----------------------------------------------------------------------------------


@dataclass
class Diagnosis:
    health: shelldiag.ShellHealth
    events: list[Any]
    inventory: shellext.Inventory
    suspects: list[shelldiag.Suspect]
    search: shelldiag.SearchConfig
    drives: list[shelldiag.NetworkDrive]
    views: int
    folder: str | None = None
    term: str | None = None
    index: shelldiag.IndexProbe | None = None
    walk: WalkTiming | None = None
    verdict: SearchVerdict | None = None
    hangs: int = 0
    crashes: int = 0
    notes: list[str] = field(default_factory=list)

    @property
    def search_running(self) -> bool:
        return self.search.running

    @property
    def search_disabled(self) -> bool:
        return self.search.start == 4

    @property
    def unreachable(self) -> list[shelldiag.NetworkDrive]:
        return [d for d in self.drives if d.reachable is False]

    @property
    def ignored_overlays(self) -> list[str]:
        return overlay_order(self.inventory.overlays)[1]


def diagnose(
    env: SupportEnvironment,
    params: Params,
    run: shelldiag.Run,
    stdin: Any,
    *,
    deep: bool,
) -> Diagnosis:
    """Todas las lecturas en paralelo; cada una con su presupuesto (una que se cuelga no frena a
    las demás). `deep` agrega lo que tarda: el índice y el recorrido de la carpeta."""
    session = env.user
    folder = (params.get("folder") or "").strip() or None
    term = (params.get("term") or "").strip() or None
    if term and not valid_term(term):
        raise ValueError(
            "El nombre a buscar solo puede tener letras, números, espacios y . , ( ) -"
        )
    with ThreadPoolExecutor(max_workers=6, thread_name_prefix="explorer") as pool:
        f_health = pool.submit(health)
        f_events = pool.submit(shelldiag.app_events, run)
        f_inventory = pool.submit(extension_inventory, session)
        f_search = pool.submit(search_config)
        f_drives = pool.submit(network_drives, session)
        f_views = pool.submit(view_count, session)
        f_index = (
            pool.submit(shelldiag.query_index, stdin, folder, term) if deep and folder else None
        )
        f_walk = pool.submit(walk, folder, term) if deep and folder else None
        state = f_health.result()
        events = f_events.result()
        inventory = f_inventory.result()
        loaded = loaded_modules(state.shell_pid)
        diagnosis = Diagnosis(
            health=state,
            events=events,
            inventory=inventory,
            suspects=shelldiag.suspects(inventory.extensions, events, loaded),
            search=f_search.result(),
            drives=f_drives.result(),
            views=f_views.result(),
            folder=folder,
            term=term,
            index=f_index.result() if f_index else None,
            walk=f_walk.result() if f_walk else None,
        )
    explorer = [e for e in events if e.app.lower() == "explorer.exe"]
    diagnosis.hangs = sum(e.kind == "hang" for e in explorer)
    diagnosis.crashes = sum(e.kind == "crash" for e in explorer)
    if folder:
        # Las reglas de alcance y el propio catálogo: basta que uno diga que está; si ninguno
        # puede decirlo (índice sin respuesta, ninguna regla la abarca) no se afirma nada.
        rule = scope_included(diagnosis.search.rules, folder)
        probe = diagnosis.index.scope_indexed if diagnosis.index else None
        included: bool | None = None
        if rule is True or probe is True:
            included = True
        elif rule is False or probe is False:
            included = False
        timing: IndexTiming | None = None
        if diagnosis.index is not None:
            timing = diagnosis.index.prefix or (
                IndexTiming(False, error=diagnosis.index.error) if diagnosis.index.error else None
            )
        diagnosis.verdict = search_verdict(
            service_running=diagnosis.search_running,
            included=included,
            index=timing,
            walk=diagnosis.walk,
            ui_hung=state.hung,
        )
    return diagnosis


def _seconds(ms: float | None) -> str:
    return "sin dato" if ms is None else f"{ms / 1000:.2f} s"


def findings(d: Diagnosis) -> list[Check]:
    """Cada lectura en palabras del técnico, con su arreglo cuando lo hay."""
    checks: list[Check] = []
    h = d.health
    if not h.running:
        checks.append(
            Check(
                label="Explorador",
                status=CheckStatus.FAIL,
                detail="No hay un Explorador en esta sesión (sin escritorio ni barra de tareas). "
                "Se abrirá de nuevo.",
            )
        )
    elif h.hung:
        detail = f"{h.unresponsive} de {h.windows} ventanas no responden."
        if h.blocker:
            name = h.names.get(h.blocker, f"proceso {h.blocker}")
            detail += f" Las retiene {name}: el Explorador espera a ese proceso."
        elif h.chains:
            blocked = [c for c in h.chains if c.blocked or c.cycle]
            if blocked:
                detail += " " + describe_chain(blocked[0], h.names)
        checks.append(
            Check(
                label="Ventanas del Explorador",
                status=CheckStatus.FAIL,
                detail=detail + " Se reiniciará el Explorador.",
                technical="; ".join(describe_chain(c, h.names) for c in h.chains if c.blocked)[:600]
                or None,
            )
        )
    else:
        checks.append(
            Check(
                label="Ventanas del Explorador",
                status=CheckStatus.OK,
                detail=f"{h.windows} ventanas responden; la más lenta en {h.slowest_ms:.0f} ms.",
            )
        )
    for suspect in d.suspects:
        ext = suspect.extension
        checks.append(
            Check(
                label=f"Extensión {ext.name}",
                status=CheckStatus.FAIL,
                detail=f"Hizo fallar al Explorador {suspect.crashes} veces en 14 días "
                f"({ext.kind_label}). Se bloqueará para este usuario; se puede desbloquear.",
                technical=f"{ext.clsid} {ext.dll}",
            )
        )
    if d.crashes or d.hangs:
        culprit = "" if d.suspects else " Ningún módulo de terceros se repite como culpable."
        checks.append(
            Check(
                label="Fallos y cuelgues registrados",
                status=CheckStatus.WARN if (d.crashes + d.hangs) >= 3 else CheckStatus.INFO,
                detail=f"{d.crashes} fallos y {d.hangs} cuelgues del Explorador en 14 días.{culprit}",
            )
        )
    s = d.search
    if not s.installed:
        checks.append(
            Check(
                label="Windows Search",
                status=CheckStatus.INFO,
                detail="El servicio no está instalado: el Explorador busca recorriendo carpetas.",
            )
        )
    elif s.start == 4 or not s.running:
        by_policy = " La empresa tiene directivas de Windows Search." if s.policies else ""
        checks.append(
            Check(
                label="Windows Search",
                status=CheckStatus.FAIL,
                detail=(
                    "El servicio está deshabilitado"
                    if s.start == 4
                    else "El servicio está detenido"
                )
                + ": las búsquedas recorren cada carpeta y tardan minutos."
                + by_policy,
                fix=link("shell.search_service", "Activar búsqueda", Tone.OK),
            )
        )
    elif s.setup_completed is False:
        checks.append(
            Check(
                label="Catálogo del índice",
                status=CheckStatus.WARN,
                detail="El índice se está creando o quedó a medias: las búsquedas devuelven "
                "resultados incompletos hasta que termine.",
            )
        )
    if d.verdict is not None:
        v = d.verdict
        status = {
            SearchCause.HEALTHY: CheckStatus.OK,
            SearchCause.SHELL: CheckStatus.FAIL,
            SearchCause.SLOW_DISK: CheckStatus.WARN,
            SearchCause.NOT_INDEXED: CheckStatus.WARN,
        }.get(v.cause, CheckStatus.FAIL)
        fixes = {
            SearchCause.NOT_INDEXED: link("shell.indexing_options", "Opciones de indización"),
            SearchCause.INDEX_UNAVAILABLE: link("shell.search_rebuild", "Reindexar", Tone.BAD)
            if d.search_running
            else link("shell.search_service", "Activar búsqueda", Tone.OK),
            SearchCause.INDEX_SLOW: link("shell.search_rebuild", "Reindexar", Tone.BAD),
            SearchCause.INDEX_INCOMPLETE: link("shell.search_rebuild", "Reindexar", Tone.BAD),
        }
        technical = None
        if d.index and d.index.prefix:
            p, sub = d.index.prefix, d.index.substring
            technical = (
                f"Índice, prefijo: {p.rows} en {_seconds(p.total_ms)} (primero en "
                f"{_seconds(p.first_ms)})"
                + (f"; subcadena: {sub.rows} en {_seconds(sub.total_ms)}" if sub else "")
            )
        if d.walk:
            technical = (technical + "; " if technical else "") + (
                f"Recorrido: {d.walk.entries} entradas en {d.walk.seconds:.1f} s"
                + ("" if d.walk.complete else " (incompleto)")
            )
        checks.append(
            Check(
                label="Búsqueda en la carpeta",
                status=status,
                detail=v.detail,
                fix=fixes.get(v.cause),
                technical=technical,
            )
        )
    for drive in d.unreachable:
        checks.append(
            Check(
                label=f"Unidad {drive.letter}",
                status=CheckStatus.WARN,
                detail=f"{drive.remote} no contesta: el Explorador espera por ella al abrir "
                "«Este equipo» o un cuadro de diálogo. Reconéctela o quite la asignación.",
            )
        )
    if d.ignored_overlays:
        checks.append(
            Check(
                label="Iconos superpuestos",
                status=CheckStatus.WARN,
                detail=f"Hay {len(d.inventory.overlays)} y Windows usa solo 15: "
                f"no se ven {', '.join(o.strip() for o in d.ignored_overlays[:6])}. "
                "Quite un programa de sincronización que no use.",
            )
        )
    if d.views > _BAGS_LIMIT:
        checks.append(
            Check(
                label="Vistas de carpetas",
                status=CheckStatus.WARN,
                detail=f"Windows recuerda {d.views} vistas de carpetas: abrir carpetas se vuelve "
                "lento. Elija «Restablecer las vistas de carpetas».",
            )
        )
    return checks


# --- Arreglos -------------------------------------------------------------------------------------


def _shell_pids() -> list[int]:
    return [p.pid for p in shellprobe.shell_processes()]


def restart_shell(ctx: ToolContext, before_restart: Any = None) -> tuple[bool, str]:
    """Reinicia el Explorador de la sesión. `before_restart` corre con el Explorador cerrado."""
    old = set(_shell_pids())
    elevated = bool(ctx.env.is_elevated)

    def new_shell() -> bool:
        current = set(_shell_pids())
        return bool(current - old) or (not old and bool(current))

    def with_restart_manager() -> bool:
        if elevated or not old:
            return False  # desde un proceso elevado el Explorador volvería como administrador
        ctx.info("Se pide al Explorador que cierre y vuelva con sus ventanas (Restart Manager)")
        ok = launcher.restart_with_restart_manager(sorted(old), before_restart)
        return ok and launcher.wait_until(new_shell, _RESTART_WAIT_S)

    def with_winlogon() -> bool:
        main = health().shell_pid
        if main is None:
            return False
        if before_restart is not None:
            before_restart()  # al terminar, el Explorador no guarda nada: se puede hacer antes
        ctx.info("Se termina el Explorador; Windows lo vuelve a abrir solo (AutoRestartShell)")
        launcher.terminate(main)
        return launcher.wait_until(new_shell, _RESTART_WAIT_S)

    def by_hand() -> bool:
        if elevated:
            return False
        ctx.info("Se abre el Explorador")
        return launcher.launch_detached(EXPLORER) is not None and launcher.wait_until(
            new_shell, _RESTART_WAIT_S
        )

    done = first_that_works(
        ctx,
        [
            Attempt("Restart Manager", with_restart_manager),
            Attempt("terminar el Explorador y esperar a Windows", with_winlogon),
            Attempt("abrir explorer.exe", by_hand),
        ],
    )
    if done:
        return True, done
    if elevated:
        return False, (
            "Honey Support está abierto como administrador y no abre un Explorador así. "
            "Pulse Ctrl+Mayús+Esc, «Ejecutar nueva tarea», escriba explorer y Aceptar."
        )
    return False, "El Explorador no volvió a abrirse"


def _write_blocked(ctx: ToolContext, clsid: str, name: str) -> tuple[bool, FileRef | None]:
    key = user_registry_key(BLOCKED, ctx.env.user)
    hive, sub, short = split(key)
    refuse_policy(short)
    backup = export_key(ctx, short, backup=True) if _key_exists(hive, sub) else None

    def native() -> bool:
        with winreg.CreateKeyEx(hive, sub, 0, winreg.KEY_SET_VALUE) as handle:
            winreg.SetValueEx(handle, clsid, 0, winreg.REG_SZ, name[:200])
        return True

    def with_reg() -> bool:
        args = [REG, "add", short, "/v", clsid, "/t", "REG_SZ", "/d", name[:200], "/f"]
        return ctx.command(args, timeout_s=30).ok

    first_that_works(ctx, [Attempt("API del Registro", native), Attempt("reg add", with_reg)])
    return clsid in shellext.blocked_extensions(ctx.env.user), backup


def _remove_blocked(ctx: ToolContext, clsid: str) -> tuple[bool, FileRef | None]:
    key = user_registry_key(BLOCKED, ctx.env.user)
    hive, sub, short = split(key)
    refuse_policy(short)
    if not _key_exists(hive, sub):
        return True, None
    backup = export_key(ctx, short, backup=True)

    def native() -> bool:
        with winreg.OpenKey(hive, sub, 0, winreg.KEY_SET_VALUE) as handle:
            for candidate in (clsid, clsid.lower()):
                try:
                    winreg.DeleteValue(handle, candidate)
                except FileNotFoundError:
                    continue
        return True

    def with_reg() -> bool:
        return ctx.command([REG, "delete", short, "/v", clsid, "/f"], timeout_s=30).ok

    first_that_works(ctx, [Attempt("API del Registro", native), Attempt("reg delete", with_reg)])
    return clsid not in shellext.blocked_extensions(ctx.env.user), backup


def _key_exists(hive: int, sub: str) -> bool:
    try:
        with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ):
            return True
    except OSError:
        return False


def _reset_views(ctx: ToolContext) -> tuple[list[FileRef], bool]:
    """Respalda y borra las vistas que el Explorador recuerda (se recrean al abrir carpetas)."""
    files: list[FileRef] = []
    ok = True
    for name in ("Bags", "BagMRU"):
        key = user_registry_key(f"{BAGS}\\{name}", ctx.env.user)
        hive, sub, short = split(key)
        refuse_policy(short)
        if not _key_exists(hive, sub):
            continue
        backup = export_key(ctx, short, backup=True)
        if backup is None:
            ctx.warn(f"Sin respaldo de {name}: no se borra")
            ok = False
            continue
        files.append(backup)
        ctx.command([REG, "delete", short, "/f"], timeout_s=60)
        ok = ok and not _key_exists(hive, sub)
    return files, ok


def _clear_thumbnails(ctx: ToolContext) -> tuple[int, int]:
    """Borra la caché de miniaturas e iconos (se regenera). Devuelve (bytes, archivos en uso)."""
    freed, busy = 0, 0
    folder = thumbnail_folder(ctx.env.user)
    try:
        entries = [
            e
            for e in os.scandir(folder)
            if e.name.lower().startswith(("thumbcache_", "iconcache_"))
        ]
    except OSError:
        return 0, 0
    for entry in entries:
        try:
            size = entry.stat().st_size
            Path(entry.path).unlink()
            freed += size
        except OSError:
            busy += 1
    ctx.info(f"Caché de miniaturas: {freed // 1024} KB borrados, {busy} archivos en uso")
    return freed, busy


# --- Revisión previa y ejecución ------------------------------------------------------------------


def _review(params: Params, env: SupportEnvironment) -> tuple[str, list[Check], bool]:
    d = diagnose(env, params, shelldiag.env_run(env), shelldiag.env_stdin(env), deep=False)
    checks = shelldiag.advisory(findings(d))
    actions = []
    if d.suspects:
        actions.append("bloquear " + ", ".join(s.extension.name for s in d.suspects[:3]))
    if params.get("reset_views"):
        actions.append("restablecer las vistas de carpetas")
    if params.get("clear_thumbnails"):
        actions.append("borrar la caché de miniaturas")
    if d.health.hung or not d.health.running or actions:
        actions.append("reiniciar el Explorador (vuelve con sus ventanas)")
    measure = f" Se medirá la búsqueda en {d.folder} con el índice y sin él." if d.folder else ""
    if actions:
        summary = "Se va a " + ", ".join(actions) + "." + measure + " Después se verifica."
    else:
        summary = "No hay nada que corregir con la evidencia de ahora." + measure
    return summary, checks, False


def _run(params: Params, ctx: ToolContext) -> ToolResult:
    run, stdin = shelldiag.ctx_run(ctx), shelldiag.ctx_stdin(ctx)
    ctx.progress(1, 5, "Midiendo el Explorador, el índice y las extensiones")
    d = diagnose(ctx.env, params, run, stdin, deep=True)
    before = d.health
    checks = findings(d)
    files: list[FileRef] = []
    results: list[Check] = []
    restart_needed = before.hung or not before.running

    ctx.progress(2, 5, "Corrigiendo lo que la evidencia señala")
    for suspect in d.suspects:
        ext = suspect.extension
        blocked, backup = _write_blocked(ctx, ext.clsid, ext.name)
        files.extend([backup] if backup else [])
        results.append(
            Check(
                label=f"Bloquear {ext.name}",
                status=CheckStatus.OK if blocked else CheckStatus.FAIL,
                detail="Bloqueada para este usuario"
                if blocked
                else "No se pudo escribir la lista de bloqueo",
                fix=link("shell.unblock_extension", "Desbloquear", clsid=ext.clsid, name=ext.name)
                if blocked
                else None,
            )
        )
        restart_needed = restart_needed or (blocked and suspect.loaded)

    views_reset: list[bool] = []

    def while_closed() -> None:
        if params.get("reset_views"):
            saved, ok = _reset_views(ctx)
            files.extend(saved)
            views_reset.append(ok)
        if params.get("clear_thumbnails"):
            _clear_thumbnails(ctx)

    wants_closed = bool(params.get("reset_views") or params.get("clear_thumbnails"))
    restarted: tuple[bool, str] | None = None
    if restart_needed or wants_closed:
        ctx.progress(3, 5, "Reiniciando el Explorador")
        restarted = restart_shell(ctx, while_closed if wants_closed else None)
        if wants_closed and not views_reset and params.get("reset_views"):
            while_closed()  # el Explorador no se pudo cerrar: se intenta igual
        results.append(
            Check(
                label="Reiniciar el Explorador",
                status=CheckStatus.OK if restarted[0] else CheckStatus.FAIL,
                detail=f"Hecho mediante {restarted[1]}" if restarted[0] else restarted[1],
            )
        )
    if params.get("reset_views"):
        results.append(
            Check(
                label="Restablecer las vistas de carpetas",
                status=CheckStatus.OK if views_reset and views_reset[0] else CheckStatus.FAIL,
                detail="Restablecidas; cada carpeta vuelve a su vista de Windows"
                if views_reset and views_reset[0]
                else "No se pudieron restablecer",
            )
        )

    ctx.progress(4, 5, "Verificando")
    after = health() if restarted else before
    verified: bool | None = None
    if restarted or before.hung:
        verified = after.running and not after.hung
        results.append(
            Check(
                label="Explorador después",
                status=CheckStatus.OK if verified else CheckStatus.FAIL,
                detail=f"{after.windows} ventanas responden; la más lenta en "
                f"{after.slowest_ms:.0f} ms."
                if verified
                else "Sigue sin responder: use «Grabar un bloqueo del Explorador» para "
                "capturar la causa.",
                fix=None if verified else link("shell.capture", "Grabar un bloqueo"),
            )
        )
    elif d.suspects:
        verified = all(r.status is CheckStatus.OK for r in results)
    ctx.progress(5, 5, "Listo")
    blocked_now = {r.label.removeprefix("Bloquear ") for r in results if r.status is CheckStatus.OK}
    shown: list[Check] = []
    for item in checks:
        if (
            item.label.startswith("Extensión ")
            and item.label.removeprefix("Extensión ") in blocked_now
        ):
            continue  # «Bloquear …» dice cómo quedó
        if restarted is not None and item.label in ("Ventanas del Explorador", "Explorador"):
            item = shelldiag.at_start(
                item,
                (item.detail or "")
                .replace(" Se reiniciará el Explorador.", "")
                .replace(" Se abrirá de nuevo.", ""),
            )
        shown.append(item)
    return ToolResult(
        summary=_summary(d, before, after if restarted else None),
        checks=[*shown, *results],
        tables=_tables(d),
        files=files,
        verified=verified,
    )


def _summary(
    d: Diagnosis, before: shelldiag.ShellHealth, after: shelldiag.ShellHealth | None
) -> list[Any]:
    facts = [
        fact(
            "Ventanas sin responder",
            f"{before.unresponsive} de {before.windows}"
            + (f" → {after.unresponsive}" if after else ""),
            Tone.BAD if before.hung and (after is None or after.hung) else Tone.NEUTRAL,
        ),
        fact("Fallos en 14 días", d.crashes + d.hangs),
        fact(
            "Extensiones de terceros",
            sum(not e.system for e in d.inventory.extensions),
        ),
    ]
    if d.index and d.index.prefix and d.index.prefix.total_ms is not None:
        facts.append(fact("Índice", _seconds(d.index.prefix.total_ms)))
    if d.walk:
        facts.append(fact("Recorriendo la carpeta", f"{d.walk.seconds:.1f} s"))
    return facts


def _tables(d: Diagnosis) -> list[Any]:
    third = [e for e in d.inventory.extensions if not e.system and not e.blocked]
    suspect_ids = {s.extension.clsid for s in d.suspects}
    rows = [
        {
            "clsid": e.clsid,
            "kind": e.kind_label,
            "name": e.name,
            "dll": e.dll or "",
            "state": "Hace fallar al Explorador"
            if e.clsid in suspect_ids
            else ("Falta el archivo" if not e.exists else ""),
        }
        for e in third
    ]
    tables = [
        table(
            "extensions",
            "Extensiones del Shell de terceros",
            [
                col("kind", "Tipo"),
                col("name", "Nombre"),
                col("state", "Estado"),
                col("dll", "Archivo", ColumnKind.PATH, priority=2),
            ],
            rows,
            "clsid",
            actions=[
                link("shell.block_extension", "Bloquear", Tone.BAD, clsid="{clsid}", name="{name}")
            ],
        )
    ]
    blocked = [e for e in d.inventory.extensions if e.blocked]
    if blocked:
        tables.append(
            table(
                "blocked",
                "Extensiones bloqueadas",
                [
                    col("kind", "Tipo"),
                    col("name", "Nombre"),
                    col("dll", "Archivo", ColumnKind.PATH),
                ],
                [
                    {"clsid": e.clsid, "kind": e.kind_label, "name": e.name, "dll": e.dll or ""}
                    for e in blocked
                ],
                "clsid",
                actions=[
                    link("shell.unblock_extension", "Desbloquear", clsid="{clsid}", name="{name}")
                ],
            )
        )
    chains = [c for c in d.health.chains if c.blocked or c.cycle]
    if chains:
        tables.append(
            table(
                "chains",
                "Hilos del Explorador que esperan",
                [col("thread", "Hilo", ColumnKind.NUMBER), col("waits", "A qué espera")],
                [
                    {"thread": c.tid, "waits": describe_chain(c, d.health.names)}
                    for c in chains[:200]
                ],
                "thread",
            )
        )
    return tables


diagnose_tool = SupportTool(
    tool(
        "shell.diagnose",
        CATEGORY,
        "El Explorador está lento o se bloquea",
        "Mide las ventanas del Explorador y a qué esperan, cruza sus fallos con las extensiones "
        "del Shell y compara el índice de Windows Search con recorrer la carpeta; corrige solo "
        "la causa encontrada y verifica.",
        Risk.CHANGE,
        params=[
            text(
                "folder",
                "Carpeta que tarda (opcional)",
                pattern=_PATH,
                browse="folder",
                help="Donde la búsqueda o la apertura es lenta: se mide con el índice y sin él",
            ),
            text(
                "term",
                "Nombre que busca (opcional)",
                pattern=_TERM,
                help="Parte del nombre de un archivo, como lo escribe en el cuadro de búsqueda",
            ),
            flag(
                "reset_views",
                "Restablecer las vistas de carpetas",
                help="Con respaldo .reg; cada carpeta vuelve a la vista de Windows",
            ),
            flag("clear_thumbnails", "Borrar la caché de miniaturas", help="Se vuelve a crear"),
        ],
        action="Diagnosticar y corregir",
    ),
    lambda p, _e: [
        step("Probar si las ventanas del Explorador responden", "SendMessageTimeout(WM_NULL)"),
        step("Si no responden: cadenas de espera de sus hilos", "GetThreadWaitChain"),
        step(
            "Fallos y cuelgues del Explorador",
            'wevtutil qe Application /q:"*[System[(EventID=1000 or EventID=1002)]]"',
        ),
        step("Extensiones del Shell registradas y cargadas"),
        *(
            [
                step("Consultar el índice", "SELECT … FROM SYSTEMINDEX WHERE SCOPE=…"),
                step("Recorrer la carpeta sin descargar nada"),
            ]
            if p.get("folder")
            else []
        ),
        step("Bloquear la extensión culpable, si la hay", f'reg add "{BLOCKED}" /v {{CLSID}}'),
        step("Reiniciar el Explorador si hace falta", "Restart Manager (RmShutdown, RmRestart)"),
        step("Verificar que las ventanas responden"),
    ],
    _run,
    review=_review,
    backup="Archivos .reg en HoneySupport-datos\\respaldos",
)

# --- Extensiones: bloquear y desbloquear ----------------------------------------------------------

_CLSID_PATTERN = r"\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}"


def _extension_named(clsid: str, session: UserSession | None) -> shellext.ShellExtension | None:
    for extension in extension_inventory(session).extensions:
        if extension.clsid == clsid.upper():
            return extension
    return None


def _block_review(params: Params, env: SupportEnvironment) -> tuple[str, list[Check], bool]:
    extension = _extension_named(params["clsid"], env.user)
    if extension is None:
        return "Esa extensión ya no está registrada.", [], False
    if extension.system:
        return (
            "Es una extensión de Windows: no se bloquea desde aquí.",
            [Check(label=extension.name, status=CheckStatus.FAIL, detail=extension.dll)],
            False,
        )
    return (
        f"Se bloqueará {extension.name} para este usuario y se reiniciará el Explorador. Se "
        "puede desbloquear después.",
        [Check(label=extension.name, status=CheckStatus.INFO, detail=extension.kind_label)],
        False,
    )


def _block(params: Params, ctx: ToolContext) -> ToolResult:
    extension = _extension_named(params["clsid"], ctx.env.user)
    if extension is None or extension.system:
        raise ValueError("Esa extensión no se puede bloquear desde aquí")
    blocked, backup = _write_blocked(ctx, extension.clsid, extension.name)
    checks = [
        Check(
            label=f"Bloquear {extension.name}",
            status=CheckStatus.OK if blocked else CheckStatus.FAIL,
            detail="Bloqueada para este usuario" if blocked else "No se pudo bloquear",
        )
    ]
    if blocked:
        ok, how = restart_shell(ctx)
        checks.append(
            Check(
                label="Reiniciar el Explorador",
                status=CheckStatus.OK if ok else CheckStatus.WARN,
                detail=f"Hecho mediante {how}" if ok else how,
            )
        )
    return ToolResult(checks=checks, files=[backup] if backup else [], verified=blocked)


block_extension = SupportTool(
    tool(
        "shell.block_extension",
        CATEGORY,
        "Bloquear una extensión del Shell",
        "Agrega la extensión a la lista de bloqueo del usuario, con respaldo .reg, y reinicia el "
        "Explorador.",
        Risk.CHANGE,
        params=[
            text("clsid", "Identificador", required=True, pattern=_CLSID_PATTERN),
            text("name", "Nombre"),
        ],
        hidden=True,
        action="Bloquear",
    ),
    lambda p, _e: [
        step("Respaldar la lista de bloqueo", f'reg export "{BLOCKED}" respaldo.reg'),
        step("Bloquear", f'reg add "{BLOCKED}" /v {p["clsid"]} /t REG_SZ /d "{p.get("name", "")}"'),
        step("Reiniciar el Explorador", "Restart Manager"),
    ],
    _block,
    review=_block_review,
)


def _unblock(params: Params, ctx: ToolContext) -> ToolResult:
    clsid = params["clsid"].upper()
    removed, backup = _remove_blocked(ctx, clsid)
    checks = [
        Check(
            label=f"Desbloquear {params.get('name') or clsid}",
            status=CheckStatus.OK if removed else CheckStatus.FAIL,
            detail="Vuelve a cargarse" if removed else "No se pudo quitar de la lista",
        )
    ]
    if removed:
        ok, how = restart_shell(ctx)
        checks.append(
            Check(
                label="Reiniciar el Explorador",
                status=CheckStatus.OK if ok else CheckStatus.WARN,
                detail=f"Hecho mediante {how}" if ok else how,
            )
        )
    return ToolResult(checks=checks, files=[backup] if backup else [], verified=removed)


unblock_extension = SupportTool(
    tool(
        "shell.unblock_extension",
        CATEGORY,
        "Desbloquear una extensión del Shell",
        "Quita la extensión de la lista de bloqueo del usuario y reinicia el Explorador.",
        Risk.CHANGE,
        params=[
            text("clsid", "Identificador", required=True, pattern=_CLSID_PATTERN),
            text("name", "Nombre"),
        ],
        hidden=True,
        action="Desbloquear",
    ),
    lambda p, _e: [
        step("Respaldar la lista de bloqueo", f'reg export "{BLOCKED}" respaldo.reg'),
        step("Desbloquear", f'reg delete "{BLOCKED}" /v {p["clsid"]} /f'),
        step("Reiniciar el Explorador", "Restart Manager"),
    ],
    _unblock,
)

# --- Windows Search: servicio y catálogo (administrador) ------------------------------------------


def _index_answers(ctx: ToolContext) -> bool:
    folder = ctx.env.user.profile if ctx.env.user else os.environ.get("USERPROFILE", "C:\\")
    probe = shelldiag.query_index(shelldiag.ctx_stdin(ctx), folder, None, timeout_s=60)
    return probe.error is None


def _wait_index(ctx: ToolContext, timeout_s: float = 90.0) -> bool:
    """El catálogo tarda unos segundos en aceptar consultas después de arrancar."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        ctx.cancel.raise_if_cancelled()
        if _index_answers(ctx):
            return True
        time.sleep(_INDEX_POLL_S)
    return False


def _service_review(_params: Params, _env: SupportEnvironment) -> tuple[str, list[Check], bool]:
    s = search_config()
    checks = []
    if s.policies:
        checks.append(
            Check(
                label="Directivas de Windows Search",
                status=CheckStatus.WARN,
                detail="La empresa define directivas de búsqueda; si el servicio vuelve a "
                "deshabilitarse, lo hace una directiva y hay que pedir el cambio.",
                technical=", ".join(s.policies),
            )
        )
    if not s.installed:
        return "Windows Search no está instalado en este equipo.", checks, True
    return (
        "Se configura Windows Search en inicio automático (retrasado), se inicia y se comprueba "
        "que el índice responde.",
        checks,
        True,
    )


def _service(_params: Params, ctx: ToolContext) -> ToolResult:
    checks = []
    delayed = [SC, "config", "WSearch", "start=", "delayed-auto"]
    configured = (
        first_that_works(
            ctx,
            [
                Attempt(
                    "sc config start= delayed-auto", lambda: ctx.command(delayed, timeout_s=30).ok
                ),
                Attempt("inicio automático", lambda: set_start_mode(ctx, "WSearch", "auto")),
            ],
        )
        is not None
    )
    checks.append(
        Check(
            label="Inicio automático",
            status=CheckStatus.OK if configured else CheckStatus.FAIL,
            detail="Inicio automático (retrasado)" if configured else "No se pudo configurar",
        )
    )
    started = start_service(ctx, "WSearch", timeout_s=90)
    answers = started and _wait_index(ctx)
    checks.append(
        Check(
            label="Índice",
            status=CheckStatus.OK if answers else CheckStatus.FAIL,
            detail="El servicio está en marcha y el índice responde"
            if answers
            else "El servicio no inició o el índice no responde: reconstruya el índice.",
            fix=None if answers else link("shell.search_rebuild", "Reindexar", Tone.BAD),
        )
    )
    return ToolResult(checks=checks, verified=answers)


search_service = SupportTool(
    tool(
        "shell.search_service",
        CATEGORY,
        "Activar Windows Search",
        "Configura el servicio de búsqueda en inicio automático, lo inicia y comprueba que el "
        "índice responde.",
        Risk.CHANGE,
        admin=True,
        hidden=True,
        action="Activar Windows Search",
    ),
    lambda _p, _e: [
        step("Inicio automático retrasado", "sc config WSearch start= delayed-auto"),
        step("Iniciar el servicio", "sc start WSearch"),
        step("Comprobar que el índice responde", "SELECT … FROM SYSTEMINDEX"),
    ],
    _service,
    review=_service_review,
)

_SEARCH_KEY = r"HKLM\SOFTWARE\Microsoft\Windows Search"


def _rebuild_review(_params: Params, _env: SupportEnvironment) -> tuple[str, list[Check], bool]:
    s = search_config()
    size = f"{s.catalog_bytes / 1024**2:.0f} MB" if s.catalog_bytes else "sin dato"
    return (
        "Se borra el catálogo y Windows Search lo vuelve a crear. Las búsquedas quedan "
        "incompletas mientras reindexa (de minutos a horas, según cuántos archivos haya).",
        [Check(label="Catálogo actual", status=CheckStatus.INFO, detail=size)],
        True,
    )


def _rebuild(_params: Params, ctx: ToolContext) -> ToolResult:
    hive, sub, short = split(_SEARCH_KEY)
    refuse_policy(short)
    backup = export_key(ctx, short, backup=True)
    if not stop_service(ctx, "WSearch", timeout_s=120):
        raise RuntimeError("Windows Search no se detuvo: no se puede reconstruir el índice")

    def native() -> bool:
        with winreg.OpenKey(hive, sub, 0, winreg.KEY_SET_VALUE | winreg.KEY_WOW64_64KEY) as key:
            winreg.SetValueEx(key, "SetupCompletedSuccessfully", 0, winreg.REG_DWORD, 0)
        return True

    def with_reg() -> bool:
        args = [REG, "add", short, "/v", "SetupCompletedSuccessfully", "/t", "REG_DWORD"]
        return ctx.command([*args, "/d", "0", "/f", "/reg:64"], timeout_s=30).ok

    marked = first_that_works(
        ctx, [Attempt("API del Registro", native), Attempt("reg add", with_reg)]
    )
    started = start_service(ctx, "WSearch", timeout_s=120)
    answers = started and _wait_index(ctx, 180)
    return ToolResult(
        summary=[fact("Estado", "Reindexando" if answers else "Sin responder")],
        checks=[
            Check(
                label="Catálogo",
                status=CheckStatus.OK if marked else CheckStatus.FAIL,
                detail="Marcado para volver a crearse" if marked else "No se pudo marcar",
            ),
            Check(
                label="Windows Search",
                status=CheckStatus.OK if answers else CheckStatus.FAIL,
                detail="En marcha y reindexando: el índice se completa en segundo plano"
                if answers
                else f"No responde ({service_state(ctx, 'WSearch') or 'estado desconocido'})",
            ),
        ],
        files=[backup] if backup else [],
        verified=answers,
    )


search_rebuild = SupportTool(
    tool(
        "shell.search_rebuild",
        CATEGORY,
        "Reconstruir el índice de búsqueda",
        "Detiene Windows Search, marca el catálogo para crearse de nuevo, lo inicia y comprueba "
        "que responde.",
        Risk.CHANGE,
        admin=True,
        hidden=True,
        action="Reconstruir el índice",
    ),
    lambda _p, _e: [
        step("Respaldar la configuración", f'reg export "{_SEARCH_KEY}" respaldo.reg'),
        step("Detener Windows Search", "sc stop WSearch"),
        step(
            "Marcar el catálogo para recrearse",
            f'reg add "{_SEARCH_KEY}" /v SetupCompletedSuccessfully /t REG_DWORD /d 0 /f',
        ),
        step("Iniciar Windows Search", "sc start WSearch"),
        step("Comprobar que el índice responde"),
    ],
    _rebuild,
    review=_rebuild_review,
    backup="Archivo .reg en HoneySupport-datos\\respaldos",
)


def _indexing_options(_params: Params, ctx: ToolContext) -> ToolResult:
    ctx.command([CONTROL, "srchadmin.dll"], timeout_s=30)
    return ToolResult(
        text="Se abrieron las Opciones de indización: agregue la carpeta con «Modificar»."
    )


indexing_options = SupportTool(
    tool(
        "shell.indexing_options",
        CATEGORY,
        "Opciones de indización",
        "Abre las Opciones de indización de Windows para agregar carpetas al índice.",
        Risk.READ,
        hidden=True,
        instant=True,
        action="Abrir",
    ),
    lambda _p, _e: [step("Abrir las Opciones de indización", "control.exe srchadmin.dll")],
    _indexing_options,
)

# --- Grabar un bloqueo (WPR y Process Monitor) ----------------------------------------------------

_CAPTURE_MIN_FREE = 2 * 1024**3
_PROCMON = ("Procmon64.exe", "Procmon.exe")


def procmon_path(data_root: Path) -> str | None:
    """Process Monitor solo si el técnico lo puso en HoneySupport-datos\\herramientas y es el
    firmado por Microsoft (Honey Support no lo descarga ni lo incluye)."""
    for name in _PROCMON:
        candidate = data_root / "herramientas" / name
        if candidate.is_file():
            signature = check_signature(str(candidate))
            if signature.status == "valid" and "microsoft" in (signature.signer or "").lower():
                return str(candidate)
    return None


def _capture_review(params: Params, env: SupportEnvironment) -> tuple[str, list[Check], bool]:
    seconds = max(10, min(int(params.get("seconds") or 30), 120))
    free = _free_bytes(env.data_root)
    checks = [
        Check(
            label="Espacio para la grabación",
            status=CheckStatus.OK if free >= _CAPTURE_MIN_FREE else CheckStatus.FAIL,
            detail=f"{free / 1024**3:.1f} GiB libres en la unidad de HoneySupport-datos",
        )
    ]
    procmon = procmon_path(env.data_root)
    checks.append(
        Check(
            label="Process Monitor",
            status=CheckStatus.OK if procmon else CheckStatus.INFO,
            detail="Se graba también con Process Monitor"
            if procmon
            else "Opcional: copie Procmon64.exe de Microsoft en HoneySupport-datos\\herramientas",
        )
    )
    return (
        f"Se graba la actividad del equipo durante {seconds} s con WPR. Reproduzca el bloqueo "
        "mientras tanto (abra la carpeta, busque). La grabación queda en salidas para abrirla "
        "con Windows Performance Analyzer.",
        checks,
        True,
    )


def _free_bytes(path: Path) -> int:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def _capture(params: Params, ctx: ToolContext) -> ToolResult:
    seconds = max(10, min(int(params.get("seconds") or 30), 120))
    if _free_bytes(ctx.env.data_root) < _CAPTURE_MIN_FREE:
        raise RuntimeError("Hacen falta 2 GiB libres para grabar")
    etl = ctx.output_path("explorador.etl")
    ctx.command([WPR, "-cancel"], timeout_s=60, quiet=True)  # una grabación anterior colgada
    start = [WPR, "-start", "GeneralProfile", "-start", "CPU", "-start", "DiskIO"]
    started = ctx.command([*start, "-start", "FileIO", "-filemode"], timeout_s=120)
    if not started.ok:
        raise RuntimeError("WPR no pudo empezar a grabar (¿otra grabación en curso?)")
    procmon = procmon_path(ctx.env.data_root)
    pml = ctx.output_path("explorador.pml") if procmon else None
    samples: list[str] = []
    stopped = False
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        monitor = (
            pool.submit(
                ctx.command,
                [
                    procmon,
                    "/AcceptEula",
                    "/Quiet",
                    "/Minimized",
                    "/Runtime",
                    str(seconds),
                    "/BackingFile",
                    str(pml),
                ],
                timeout_s=seconds + 90,
            )
            if procmon and pml
            else None
        )
        started_at = time.monotonic()
        while (elapsed := time.monotonic() - started_at) < seconds:
            ctx.cancel.raise_if_cancelled()
            ctx.progress(int(elapsed), seconds, "Grabando: reproduzca el bloqueo ahora")
            state = health()
            if state.hung:
                for chain in state.chains:
                    if chain.blocked or chain.cycle:
                        samples.append(
                            f"{int(elapsed):>3} s  hilo {chain.tid}: "
                            f"{describe_chain(chain, state.names)}"
                        )
            time.sleep(_SAMPLE_S)
        ctx.progress(seconds, seconds, "Guardando la grabación (puede tardar unos minutos)")
        saved = ctx.command([WPR, "-stop", str(etl)], timeout_s=900)
        stopped = True
        if monitor is not None:
            monitor.result(timeout=seconds + 120)
    finally:
        if not stopped:
            ctx.command([WPR, "-cancel"], timeout_s=120, quiet=True)
        if procmon:
            ctx.command([procmon, "/Terminate"], timeout_s=60, quiet=True)
        pool.shutdown(wait=False, cancel_futures=True)
    files = (
        [FileRef(label="Grabación WPR (.etl)", path=str(etl))] if saved.ok and etl.is_file() else []
    )
    if pml and pml.is_file():
        files.append(FileRef(label="Process Monitor (.pml)", path=str(pml)))
    if samples:
        report = ctx.output_path("cadenas-de-espera.txt")
        report.write_text("\n".join(samples), encoding="utf-8")
        files.append(FileRef(label="Cadenas de espera durante la grabación", path=str(report)))
    return ToolResult(
        summary=[
            fact("Duración", f"{seconds} s"),
            fact("Muestras con el Explorador colgado", len({s[:4] for s in samples})),
        ],
        checks=[
            Check(
                label="Grabación",
                status=CheckStatus.OK if files else CheckStatus.FAIL,
                detail="Ábrala con Windows Performance Analyzer: «Wait Analysis» y «CPU Usage "
                "(Precise)» del proceso explorer.exe muestran qué lo frenó."
                if files
                else "WPR no guardó la grabación",
                technical=None if saved.ok else saved.text[-300:],
            )
        ],
        files=files,
        verified=bool(files),
    )


capture = SupportTool(
    tool(
        "shell.capture",
        CATEGORY,
        "Grabar un bloqueo del Explorador",
        "Graba con WPR (ETW) la actividad de CPU, disco y archivos mientras se reproduce el "
        "bloqueo, toma las cadenas de espera del Explorador cada pocos segundos y, si está en "
        "herramientas, también Process Monitor.",
        Risk.READ,
        admin=True,
        params=[number("seconds", "Segundos", default=30, help="Entre 10 y 120")],
        action="Grabar",
    ),
    lambda p, _e: [
        step(
            "Empezar a grabar",
            "wpr -start GeneralProfile -start CPU -start DiskIO -start FileIO -filemode",
        ),
        step(f"Reproducir el bloqueo durante {p.get('seconds') or 30} s"),
        step("Guardar la grabación", "wpr -stop explorador.etl"),
    ],
    _capture,
    review=_capture_review,
)

TOOLS = [
    diagnose_tool,
    block_extension,
    unblock_extension,
    search_service,
    search_rebuild,
    indexing_options,
    capture,
]
