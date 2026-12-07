"""«OneDrive no sincroniza»: qué impide sincronizar, arreglar esa causa y comprobarlo con una
subida real (opcional).

Comparte con el solucionador del Explorador los lectores de `shelldiag` (eventos de fallos,
extensiones del Shell y superposiciones de iconos) y el recorrido sin descargar de `cloudfiles`:
la extensión de OneDrive vive dentro del Explorador y los dos problemas se cruzan.

Causas que se revisan, de la más básica a la más fina:
- Cliente instalado y en marcha en la sesión del usuario; cuentas configuradas y su carpeta.
- Raíz de sincronización registrada en Windows y el filtro `CldFlt` (sin él no hay archivos a
  petición).
- Directivas de la empresa que limitan el ancho de banda, con sus unidades (KB/s y Mbps).
- En la carpeta: nombres no admitidos, rutas de más de 400 caracteres, archivos de más de 250 GB,
  vínculos que no se sincronizan, más de 300 000 elementos y documentos de Office abiertos.
- Espacio libre de la unidad y fallos recientes del cliente o de su extensión en el Explorador.

Arreglos: abrir o reiniciar el cliente (siempre como el usuario de la sesión, nunca elevado),
activar el filtro (administrador) y, solo si nada de eso sirve, restablecer OneDrive.
"""

from __future__ import annotations

import shutil
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from honey_support.application.support.context import Attempt, first_that_works
from honey_support.application.support.ports import SupportEnvironment, ToolContext
from honey_support.domain.shell import (
    ITEMS_GUIDANCE,
    PolicyReading,
    SyncScan,
    interpret_policy,
    overlay_order,
)
from honey_support.domain.support import Check, CheckStatus, ColumnKind, Risk, Tone, ToolResult
from honey_support.infrastructure.windows import cloudfiles, launcher, shellprobe

from .. import shelldiag
from ..base import Params, SupportTool, col, fact, flag, link, step, table, tool
from ..runner import tool_path
from ..winops import set_start_mode
from .explorer import CATEGORY, EXPLORER, extension_inventory

FLTMC = tool_path("fltmc.exe")
_MIN_FREE = 1024**3
_SCAN_BUDGET_S = 15.0
_START_WAIT_S = 30.0
_SYNC_WAIT_S = 120.0
_POLL_S = 2.0

# --- Lo que se lee del equipo (funciones de módulo: las pruebas las reemplazan) -------------------


def client(env: SupportEnvironment) -> cloudfiles.Client:
    return cloudfiles.client(env.user)


def accounts(env: SupportEnvironment) -> list[cloudfiles.Account]:
    return cloudfiles.accounts(env.user)


def sync_roots(env: SupportEnvironment) -> list[cloudfiles.SyncRoot]:
    return cloudfiles.sync_roots(env.user)


def cloud_filter() -> cloudfiles.FilterState:
    return cloudfiles.cloud_filter()


def policies(env: SupportEnvironment) -> list[PolicyReading]:
    return [interpret_policy(p) for p in cloudfiles.policies(env.user)]


def running() -> list[int]:
    session = shellprobe.current_session()
    return [
        p.pid
        for p in shellprobe.processes({"OneDrive.exe"})
        if session is None or p.session == session
    ]


def scan(folder: str) -> SyncScan:
    return cloudfiles.scan(folder, budget_s=_SCAN_BUDGET_S)


def free_bytes(folder: str) -> int | None:
    try:
        return shutil.disk_usage(folder).free
    except OSError:
        return None


# --- Diagnóstico ----------------------------------------------------------------------------------


@dataclass
class Diagnosis:
    client: cloudfiles.Client
    running: list[int]
    accounts: list[cloudfiles.Account]
    roots: list[cloudfiles.SyncRoot]
    filter: cloudfiles.FilterState
    policies: list[PolicyReading]
    scans: dict[str, SyncScan] = field(default_factory=dict)
    free: dict[str, int | None] = field(default_factory=dict)
    client_crashes: int = 0
    shell_crashes: int = 0
    hidden_overlays: list[str] = field(default_factory=list)

    @property
    def own_roots(self) -> list[cloudfiles.SyncRoot]:
        return [r for r in self.roots if r.provider.lower() == "onedrive" and r.own_user]

    @property
    def filter_ok(self) -> bool:
        return self.filter.installed and self.filter.start in (0, 1, 2)


def diagnose(env: SupportEnvironment, run: shelldiag.Run, *, deep: bool) -> Diagnosis:
    d = Diagnosis(
        client=client(env),
        running=running(),
        accounts=accounts(env),
        roots=sync_roots(env),
        filter=cloud_filter(),
        policies=policies(env),
    )
    events = shelldiag.app_events(run)
    d.client_crashes = sum(e.kind == "crash" and e.app.lower() == "onedrive.exe" for e in events)
    d.shell_crashes = sum(
        e.kind == "crash"
        and e.app.lower() == "explorer.exe"
        and "filesyncshell" in (e.module or "").lower()
        for e in events
    )
    inventory = extension_inventory(env.user)
    ignored = overlay_order(inventory.overlays)[1]
    d.hidden_overlays = [o for o in ignored if "onedrive" in o.lower() or "filesync" in o.lower()]
    for account in d.accounts:
        if account.folder and account.exists:
            d.free[account.key] = free_bytes(account.folder)
            if deep:
                d.scans[account.key] = scan(account.folder)
    return d


def findings(d: Diagnosis, elevated: bool) -> list[Check]:
    checks: list[Check] = []
    if d.client.path is None:
        checks.append(
            Check(
                label="Cliente de OneDrive",
                status=CheckStatus.FAIL,
                detail="OneDrive no está instalado para este usuario ni para el equipo. Instálelo "
                "desde Microsoft y vuelva a revisar.",
            )
        )
        return checks
    version = f"versión {d.client.version}" if d.client.version else "versión sin dato"
    checks.append(
        Check(
            label="Cliente de OneDrive",
            status=CheckStatus.OK if d.running else CheckStatus.FAIL,
            detail=f"En marcha, {version}"
            if d.running
            else f"Instalado ({version}) pero cerrado: no sincroniza nada. Se abrirá.",
            technical=d.client.path,
        )
    )
    if not d.accounts:
        checks.append(
            Check(
                label="Cuenta",
                status=CheckStatus.FAIL,
                detail="No hay ninguna cuenta configurada en este equipo: abra OneDrive e inicie "
                "sesión con la cuenta del usuario.",
            )
        )
    for account in d.accounts:
        if not account.exists:
            checks.append(
                Check(
                    label=f"Carpeta de OneDrive ({account.kind})",
                    status=CheckStatus.FAIL,
                    detail="La carpeta configurada ya no existe (se movió, se borró o está en un "
                    "disco que no está conectado). OneDrive se detiene hasta que vuelva.",
                    technical=account.folder,
                )
            )
    if d.accounts and not d.own_roots:
        checks.append(
            Check(
                label="Archivos a petición",
                status=CheckStatus.WARN,
                detail="Windows no tiene registrada la carpeta de OneDrive de este usuario: los "
                "iconos de estado y los archivos a petición no funcionan. Reiniciar OneDrive la "
                "registra; si no, restablezca OneDrive.",
                fix=link("onedrive.reset", "Restablecer OneDrive", Tone.BAD),
            )
        )
    if not d.filter_ok:
        state = "no está instalado" if not d.filter.installed else "está deshabilitado"
        checks.append(
            Check(
                label="Filtro de archivos en la nube",
                status=CheckStatus.FAIL,
                detail=f"El controlador CldFlt {state}: sin él OneDrive no puede mostrar ni "
                "descargar archivos a petición.",
                fix=link("onedrive.cloud_filter", "Activar el filtro", Tone.OK),
                technical=f"Start={d.filter.start}",
            )
        )
    for reading in d.policies:
        if reading.limits:
            checks.append(
                Check(
                    label="Directiva de la empresa",
                    status=CheckStatus.WARN,
                    detail=f"{reading.meaning}. La define la empresa (GPO o Intune): pida el cambio "
                    "a quien administra el dominio.",
                    technical=f"{reading.name} = {reading.raw} ({reading.scope})",
                )
            )
    for key, free in d.free.items():
        if free is not None and free < _MIN_FREE:
            checks.append(
                Check(
                    label=f"Espacio libre ({key})",
                    status=CheckStatus.FAIL,
                    detail=f"Quedan {free / 1024**2:.0f} MB en la unidad de OneDrive: deja de "
                    "descargar y puede pausar la sincronización.",
                    fix=link("disk.analyze", "Ver qué ocupa espacio"),
                )
            )
    for key, result in d.scans.items():
        checks.extend(_scan_checks(key, result))
    if d.client_crashes or d.shell_crashes:
        checks.append(
            Check(
                label="Fallos recientes",
                status=CheckStatus.WARN,
                detail=f"OneDrive falló {d.client_crashes} veces y su extensión hizo fallar al "
                f"Explorador {d.shell_crashes} veces en 14 días.",
                fix=link("shell.diagnose", "Revisar el Explorador") if d.shell_crashes else None,
            )
        )
    if d.hidden_overlays:
        checks.append(
            Check(
                label="Iconos de estado",
                status=CheckStatus.WARN,
                detail="Hay más de 15 superposiciones de iconos y Windows ignora las de OneDrive: "
                "la sincronización puede funcionar sin que se vean sus iconos.",
                fix=link("shell.diagnose", "Revisar el Explorador"),
            )
        )
    if elevated:
        checks.append(
            Check(
                label="Sesión",
                status=CheckStatus.INFO,
                detail="Honey Support está como administrador: OneDrive se abre a través del "
                "Explorador, como el usuario de la sesión.",
            )
        )
    return checks


def _scan_checks(key: str, scan: SyncScan) -> list[Check]:
    checks = []
    note = "" if scan.complete else " (recorrido parcial: la carpeta es muy grande)"
    if scan.problem_count:
        checks.append(
            Check(
                label=f"Archivos que no se suben ({key})",
                status=CheckStatus.FAIL,
                detail=f"{scan.problem_count} elementos con nombre, ruta o tamaño que OneDrive no "
                f"admite{note}. Cámbielos; la lista está abajo.",
            )
        )
    if scan.items > ITEMS_GUIDANCE:
        checks.append(
            Check(
                label=f"Cantidad de elementos ({key})",
                status=CheckStatus.WARN,
                detail=f"{scan.items} elementos: por encima de 300 000 OneDrive se vuelve lento al "
                "sincronizar. Deje de sincronizar las carpetas que no use en este equipo.",
            )
        )
    if scan.open_documents:
        checks.append(
            Check(
                label=f"Documentos de Office abiertos ({key})",
                status=CheckStatus.INFO,
                detail=f"{scan.open_documents} archivos «~$…»: documentos abiertos o que se "
                "cerraron mal. Un documento abierto se sube al cerrarlo.",
            )
        )
    if not checks:
        checks.append(
            Check(
                label=f"Carpeta ({key})",
                status=CheckStatus.OK,
                detail=f"{scan.items} elementos revisados sin problemas{note}; "
                f"{scan.online_only} solo en la nube.",
            )
        )
    return checks


# --- Arreglos -------------------------------------------------------------------------------------


def start_client(ctx: ToolContext, path: str) -> bool:
    """Abre OneDrive como el usuario de la sesión. Desde un proceso elevado se le pide al
    Explorador que lo abra: así OneDrive nunca corre como administrador."""
    before = set(running())

    def opened() -> bool:
        return bool(set(running()) - before) or bool(before and running())

    def direct() -> bool:
        if ctx.env.is_elevated:
            return False
        return launcher.launch_detached(path, ["/background"]) is not None and launcher.wait_until(
            opened, _START_WAIT_S
        )

    def through_explorer() -> bool:
        if not shellprobe.shell_processes():
            return False
        return launcher.launch_detached(EXPLORER, [path]) is not None and launcher.wait_until(
            opened, _START_WAIT_S
        )

    return (
        first_that_works(
            ctx,
            [
                Attempt("abrir OneDrive.exe", direct),
                Attempt("abrir desde el Explorador", through_explorer),
            ],
        )
        is not None
    )


def stop_client(ctx: ToolContext, path: str) -> bool:
    """Cierre ordenado: OneDrive termina lo que está escribiendo antes de salir."""
    if not running():
        return True
    ctx.info("Se pide a OneDrive que cierre (/shutdown)")
    launcher.launch_detached(path, ["/shutdown"])
    return launcher.wait_until(lambda: not running(), 60)


TEST_PREFIX = "Honey Support - prueba de sincronizacion"


def upload_test(ctx: ToolContext, folder: str) -> tuple[bool, float | None]:
    """Escribe un archivo pequeño en la carpeta de OneDrive y mide cuánto tarda en quedar
    sincronizado. Después lo borra (queda en la Papelera de OneDrive unos días)."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = Path(folder) / f"{TEST_PREFIX} {stamp}.txt"
    path.write_text("Archivo de prueba de Honey Support. Se borra solo.\n", encoding="utf-8")
    started = time.monotonic()
    try:
        while (elapsed := time.monotonic() - started) < _SYNC_WAIT_S:
            ctx.cancel.raise_if_cancelled()
            ctx.progress(int(elapsed), int(_SYNC_WAIT_S), "Esperando a que OneDrive suba la prueba")
            if cloudfiles.in_sync(cloudfiles.file_state(str(path))):
                return True, time.monotonic() - started
            time.sleep(_POLL_S)
        return False, None
    finally:
        try:
            path.unlink()
        except OSError:
            ctx.warn(f"No se pudo borrar el archivo de prueba: {path.name}")


# --- Revisión previa y ejecución ------------------------------------------------------------------


def _review(params: Params, env: SupportEnvironment) -> tuple[str, list[Check], bool]:
    d = diagnose(env, shelldiag.env_run(env), deep=False)
    checks = shelldiag.advisory(findings(d, bool(env.is_elevated)))
    actions = []
    if d.client.path and not d.running:
        actions.append("abrir OneDrive")
    if params.get("upload_test") and d.accounts:
        actions.append(
            "subir un archivo de prueba pequeño, medir cuánto tarda y borrarlo "
            "(si no sube, se reinicia OneDrive y se repite)"
        )
    summary = (
        ("Se va a " + " y ".join(actions) + ". ") if actions else ""
    ) + "Se recorren las carpetas de OneDrive sin descargar nada y se verifica al final."
    return summary, checks, False


def _run(params: Params, ctx: ToolContext) -> ToolResult:
    ctx.progress(1, 4, "Revisando OneDrive y recorriendo sus carpetas sin descargar nada")
    d = diagnose(ctx.env, shelldiag.ctx_run(ctx), deep=True)
    checks = findings(d, bool(ctx.env.is_elevated))
    results: list[Check] = []
    verified: bool | None = None
    path = d.client.path
    if path and not d.running:
        ctx.progress(2, 4, "Abriendo OneDrive")
        opened = start_client(ctx, path)
        results.append(
            Check(
                label="Abrir OneDrive",
                status=CheckStatus.OK if opened else CheckStatus.FAIL,
                detail="En marcha" if opened else "No se pudo abrir: ábralo desde el menú Inicio",
            )
        )
        verified = opened
    target = next((a for a in d.accounts if a.exists and a.folder), None)
    seconds: float | None = None
    if params.get("upload_test") and path and target and running():
        ctx.progress(3, 4, "Probando una subida")
        synced, seconds = upload_test(ctx, target.folder or "")
        if not synced:
            ctx.info("La prueba no subió: se reinicia OneDrive y se repite")
            restarted = stop_client(ctx, path) and start_client(ctx, path)
            results.append(
                Check(
                    label="Reiniciar OneDrive",
                    status=CheckStatus.OK if restarted else CheckStatus.FAIL,
                    detail="Cerrado y abierto de nuevo" if restarted else "No se pudo reiniciar",
                )
            )
            if restarted:
                synced, seconds = upload_test(ctx, target.folder or "")
        results.append(
            Check(
                label="Prueba de subida",
                status=CheckStatus.OK if synced else CheckStatus.FAIL,
                detail=f"Subió en {seconds:.0f} s"
                if synced and seconds is not None
                else "No subió en 2 minutos: revise las causas de arriba; si no hay ninguna, "
                "restablezca OneDrive.",
                fix=None if synced else link("onedrive.reset", "Restablecer OneDrive", Tone.BAD),
            )
        )
        verified = synced
    elif verified is None:
        verified = bool(d.running) and not any(c.status is CheckStatus.FAIL for c in checks)
    ctx.progress(4, 4, "Listo")
    opened = any(r.label == "Abrir OneDrive" and r.status is CheckStatus.OK for r in results)
    shown = [
        shelldiag.at_start(c, "Estaba cerrado: no sincronizaba nada.")
        if opened and c.label == "Cliente de OneDrive"
        else c
        for c in checks
    ]
    return ToolResult(
        summary=_summary(d, seconds),
        checks=[*shown, *results],
        tables=_tables(d),
        verified=verified,
    )


def _summary(d: Diagnosis, seconds: float | None) -> list[Any]:
    items = sum(s.items for s in d.scans.values())
    problems = sum(s.problem_count for s in d.scans.values())
    facts = [
        fact("Cuentas", len(d.accounts)),
        fact("Elementos revisados", items),
        fact("Sin poder subir", problems, Tone.BAD if problems else Tone.NEUTRAL),
    ]
    online = sum(s.online_only for s in d.scans.values())
    facts.append(fact("Solo en la nube", online))
    if seconds is not None:
        facts.append(fact("Prueba de subida", f"{seconds:.0f} s", Tone.OK))
    return facts


def _tables(d: Diagnosis) -> list[Any]:
    tables = []
    rows = [
        {"key": f"{key}:{i}", "account": key, "path": relative, "reason": reason}
        for key, result in d.scans.items()
        for i, (relative, reason) in enumerate(result.problems)
    ]
    if rows:
        tables.append(
            table(
                "problems",
                "Elementos que OneDrive no sube",
                [
                    col("path", "Ruta dentro de OneDrive", ColumnKind.PATH),
                    col("reason", "Motivo"),
                    col("account", "Cuenta", priority=3),
                ],
                rows,
                "key",
            )
        )
    if d.policies:
        tables.append(
            table(
                "policies",
                "Directivas de OneDrive",
                [
                    col("name", "Directiva"),
                    col("meaning", "Qué hace"),
                    col("raw", "Valor"),
                    col("scope", "Ámbito", priority=3),
                ],
                [
                    {"name": p.name, "meaning": p.meaning, "raw": p.raw, "scope": p.scope}
                    for p in d.policies
                ],
                "name",
            )
        )
    return tables


diagnose_tool = SupportTool(
    tool(
        "onedrive.diagnose",
        CATEGORY,
        "OneDrive no sincroniza",
        "Revisa el cliente, la cuenta, los archivos a petición, las directivas de la empresa y las "
        "carpetas sin descargar nada; abre o reinicia OneDrive si hace falta y, si lo elige, "
        "comprueba con una subida real.",
        Risk.CHANGE,
        params=[
            flag(
                "upload_test",
                "Probar una subida real",
                help="Escribe un archivo pequeño en OneDrive, mide cuánto tarda en subir y lo borra",
            )
        ],
        action="Diagnosticar y corregir",
    ),
    lambda p, _e: [
        step("Cliente, cuentas y raíces de sincronización"),
        step("Filtro de archivos en la nube", "fltmc filters"),
        step(
            "Directivas de OneDrive (solo lectura)",
            r"reg query HKLM\SOFTWARE\Policies\Microsoft\OneDrive",
        ),
        step("Recorrer las carpetas sin descargar nada"),
        step("Abrir OneDrive si está cerrado", "OneDrive.exe /background"),
        *([step("Subir un archivo de prueba y medir")] if p.get("upload_test") else []),
    ],
    _run,
    review=_review,
)

# --- Filtro de archivos en la nube (administrador) ------------------------------------------------


def _filter_loaded(ctx: ToolContext) -> bool:
    output = ctx.command([FLTMC, "filters"], timeout_s=30, quiet=True)
    return output.ok and "cldflt" in output.stdout.lower()


def _filter(_params: Params, ctx: ToolContext) -> ToolResult:
    configured = set_start_mode(ctx, "CldFlt", "auto")
    loaded = _filter_loaded(ctx) or (
        ctx.command([FLTMC, "load", "CldFlt"], timeout_s=60).ok and _filter_loaded(ctx)
    )
    return ToolResult(
        checks=[
            Check(
                label="Inicio del filtro",
                status=CheckStatus.OK if configured else CheckStatus.FAIL,
                detail="Automático" if configured else "No se pudo configurar",
            ),
            Check(
                label="Filtro cargado",
                status=CheckStatus.OK if loaded else CheckStatus.WARN,
                detail="Cargado ahora" if loaded else "Se carga al reiniciar el equipo",
            ),
        ],
        summary=[] if loaded else [fact("Siguiente paso", "Reinicie el equipo")],
        verified=configured and loaded,
    )


cloud_filter_tool = SupportTool(
    tool(
        "onedrive.cloud_filter",
        CATEGORY,
        "Activar el filtro de archivos en la nube",
        "Configura el controlador CldFlt en inicio automático y lo carga; sin él no hay archivos "
        "a petición.",
        Risk.CHANGE,
        admin=True,
        hidden=True,
        action="Activar el filtro",
    ),
    lambda _p, _e: [
        step("Inicio automático", "sc config CldFlt start= auto"),
        step("Cargar el filtro", "fltmc load CldFlt"),
        step("Comprobar", "fltmc filters"),
    ],
    _filter,
)

# --- Restablecer OneDrive -------------------------------------------------------------------------


def _reset_review(_params: Params, env: SupportEnvironment) -> tuple[str, list[Check], bool]:
    current = client(env)
    checks: list[Check] = []
    if current.path is None:
        return "OneDrive no está instalado.", checks, False
    checks.append(
        Check(
            label="Qué pasa",
            status=CheckStatus.WARN,
            detail="OneDrive vuelve a comparar todos los archivos con la nube: con muchos "
            "archivos tarda horas. Los archivos no se borran; las carpetas que no se "
            "sincronizaban pueden volver a descargarse.",
        )
    )
    return (
        "Se restablece OneDrive (OneDrive.exe /reset), se vuelve a abrir y se verifica que la "
        "carpeta queda registrada.",
        checks,
        False,
    )


def _reset(_params: Params, ctx: ToolContext) -> ToolResult:
    current = client(ctx.env)
    if current.path is None:
        raise RuntimeError("OneDrive no está instalado")
    ctx.info("OneDrive.exe /reset")
    launcher.launch_detached(current.path, ["/reset"])
    launcher.wait_until(lambda: not running(), 120)
    # Microsoft: si no vuelve a abrirse en unos minutos, se abre a mano.
    reopened = launcher.wait_until(lambda: bool(running()), 90) or start_client(ctx, current.path)
    registered = launcher.wait_until(
        lambda: any(r.provider.lower() == "onedrive" and r.own_user for r in sync_roots(ctx.env)),
        120,
    )
    return ToolResult(
        checks=[
            Check(
                label="OneDrive",
                status=CheckStatus.OK if reopened else CheckStatus.FAIL,
                detail="Restablecido y abierto" if reopened else "No volvió a abrirse",
            ),
            Check(
                label="Carpeta registrada en Windows",
                status=CheckStatus.OK if registered else CheckStatus.WARN,
                detail="Sí"
                if registered
                else "Todavía no: si OneDrive pide iniciar sesión, hágalo",
            ),
        ],
        verified=reopened and registered,
    )


reset = SupportTool(
    tool(
        "onedrive.reset",
        CATEGORY,
        "Restablecer OneDrive",
        "Restablece el cliente de OneDrive cuando reiniciarlo no basta; no borra archivos.",
        Risk.CHANGE,
        hidden=True,
        action="Restablecer OneDrive",
    ),
    lambda _p, _e: [
        step("Restablecer", "OneDrive.exe /reset"),
        step("Abrir de nuevo si no vuelve solo", "OneDrive.exe /background"),
        step("Comprobar que la carpeta queda registrada"),
    ],
    _reset,
    review=_reset_review,
)

TOOLS = [diagnose_tool, cloud_filter_tool, reset]
