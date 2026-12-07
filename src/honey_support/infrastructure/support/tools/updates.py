"""«Windows Update no actualiza»: causa por servicio, directiva, reinicio pendiente, espacio o el
código de error que dejó Windows Update; arreglo solo de esa causa; verificación buscando
actualizaciones de verdad.

La revisión previa es rápida (servicios, directivas, reinicio, espacio, errores recientes del
registro de eventos). Al ejecutar se corrige lo encontrado y se busca actualizaciones con la API de
Windows Update: si la búsqueda falla, su código decide el arreglo siguiente (caché dañada →
renovarla; almacén de componentes → DISM) y se vuelve a buscar. Las directivas de la empresa
(WSUS, acceso bloqueado) se muestran y nunca se cambian.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import time
import winreg
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from honey_support.application.ports import CancelToken
from honey_support.application.support.ports import CommandOutput, SupportEnvironment, ToolContext
from honey_support.domain.support import (
    ActionLink,
    Check,
    CheckStatus,
    FileRef,
    Risk,
    Tone,
    ToolResult,
)
from honey_support.domain.update_policies import (
    AREA_LABELS,
    ORIGIN_GUIDANCE,
    ORIGIN_LABELS,
    Area,
    Origin,
    Restriction,
    editable,
)
from honey_support.infrastructure.windows.netdiag import tcp_port_open

from .. import wupolicy, wupolicy_write
from ..base import (
    Params,
    SupportTool,
    choice,
    col,
    fact,
    link,
    number,
    step,
    table,
    text,
    tool,
)
from ..runner import tool_path
from ..winops import powershell

SC = tool_path("sc.exe")
DISM = tool_path("dism.exe")
WEVTUTIL = tool_path("wevtutil.exe")
_CORE = ("wuauserv", "bits", "cryptsvc")
_RESET = ("wuauserv", "bits", "cryptsvc", "msiserver")
_MIN_FREE = 10 * 1024**3
_SEARCH_TIMEOUT_S = 240
_EVENT_NS = {"e": "http://schemas.microsoft.com/win/2004/08/events/event"}

# Código de error de Windows Update → (qué significa, arreglo o None si no depende del equipo).
_CODES: dict[int, tuple[str, str | None]] = {
    0x80070422: ("Un servicio de Windows Update está deshabilitado", "services"),
    0x80070002: ("Faltan archivos de la caché de Windows Update", "cache"),
    0x80070003: ("Faltan archivos de la caché de Windows Update", "cache"),
    0x8007000D: ("La caché de Windows Update está dañada", "cache"),
    0x80248007: ("La base de datos de Windows Update está dañada", "cache"),
    0x8024A105: ("La caché de Windows Update está dañada", "cache"),
    0x80240034: ("La descarga quedó incompleta", "cache"),
    0x80246007: ("La descarga quedó incompleta", "cache"),
    0x80246008: ("BITS no pudo descargar la actualización", "cache"),
    0x80073712: ("El almacén de componentes de Windows está dañado", "dism"),
    0x800F081F: ("Faltan archivos de origen en el almacén de componentes", "dism"),
    0x800F0831: ("Falta un paquete previo en el almacén de componentes", "dism"),
    0x80070070: ("No hay espacio suficiente en el disco", None),
    0x80070112: ("No hay espacio suficiente en el disco", None),
    0x800F0922: ("La partición reservada del sistema está llena o falló .NET", None),
    0x8024402C: ("No se pudo conectar: proxy o red", None),
    0x80072EE2: ("Se agotó el tiempo al conectar con Windows Update", None),
    0x80072EFD: ("No se pudo conectar con Windows Update", None),
    0x80072F8F: ("La hora del equipo está mal o falló la conexión segura", None),
    0x80244022: ("El servidor de actualizaciones está ocupado; reintente más tarde", None),
    0x8024401C: ("El servidor de actualizaciones no respondió a tiempo", None),
    0x80070643: ("Falló el instalador de la actualización (MSI o .NET)", "cache"),
    0x8024002E: ("Una directiva de la empresa deshabilita Windows Update en este equipo", None),
    0x80240025: ("Una directiva de la empresa quita el acceso a Windows Update", None),
    0x80073D02: ("Una aplicación de la Tienda no se actualizó porque estaba abierta", None),
    0x80073CF9: ("Una aplicación de la Tienda no se pudo instalar", None),
}
# Las aplicaciones de la Tienda se identifican así («9NKSQGP7F2NH-…»): no son de Windows Update.
_STORE_APP = re.compile(r"^9[A-Z0-9]{11}-")


def _count(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def explain(code: int) -> tuple[str, str | None]:
    """Un código desconocido no dispara ningún arreglo: se muestra tal cual."""
    return _CODES.get(
        code, ("Windows Update devolvió un error que Honey Support no reconoce", None)
    )


# --- Lo que se lee del equipo (funciones de módulo: las pruebas las simulan) -------------------


def _run(env: SupportEnvironment, args: list[str], timeout_s: float = 20) -> CommandOutput:
    return env.runner.run(args, timeout_s=timeout_s, cancel=CancelToken())


@dataclass(frozen=True)
class Service:
    name: str
    running: bool
    disabled: bool


_STATE = re.compile(r"(\d)\s+(RUNNING|STOPPED|START_PENDING|STOP_PENDING|PAUSED)")


def start_type(name: str) -> int | None:
    """Tipo de inicio desde el Registro (4 = deshabilitado): no depende del idioma de Windows."""
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, rf"SYSTEM\CurrentControlSet\Services\{name}"
        ) as key:
            return int(winreg.QueryValueEx(key, "Start")[0])
    except (OSError, ValueError):
        return None


def service(env: SupportEnvironment, name: str) -> Service:
    match = _STATE.search(_run(env, [SC, "query", name]).stdout)
    return Service(
        name=name,
        running=bool(match and match.group(2) == "RUNNING"),
        disabled=start_type(name) == 4,
    )


@dataclass(frozen=True)
class UpdatePolicy:
    wsus: str | None = None
    user_access_blocked: bool = False
    automatic_disabled: bool = False


def update_policy() -> UpdatePolicy:
    base = r"SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate"

    def value(sub: str, name: str) -> object:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub) as key:
                return winreg.QueryValueEx(key, name)[0]
        except OSError:
            return None

    wsus = value(base, "WUServer") if value(base + r"\AU", "UseWUServer") == 1 else None
    return UpdatePolicy(
        wsus=str(wsus) if wsus else None,
        user_access_blocked=value(base, "DisableWindowsUpdateAccess") == 1,
        automatic_disabled=value(base + r"\AU", "NoAutoUpdate") == 1,
    )


def pending_reboot() -> list[str]:
    reasons = []
    for sub, why in (
        (
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending",
            "actualizaciones de Windows",
        ),
        (
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired",
            "Windows Update",
        ),
    ):
        try:
            winreg.CloseKey(winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, sub))
            reasons.append(why)
        except OSError:
            continue
    return reasons


def system_free_bytes() -> int:
    return shutil.disk_usage(os.environ.get("SYSTEMDRIVE", "C:") + "\\").free


@dataclass(frozen=True)
class UpdateError:
    code: int
    title: str
    at: datetime


def update_errors(env: SupportEnvironment, days: int = 7) -> list[UpdateError]:
    query = (
        "*[System[Provider[@Name='Microsoft-Windows-WindowsUpdateClient'] and Level=2 and "
        f"TimeCreated[timediff(@SystemTime) <= {days * 86_400_000}]]]"
    )
    output = _run(env, [WEVTUTIL, "qe", "System", f"/q:{query}", "/c:10", "/rd:true", "/f:xml"], 20)
    if not output.ok or not output.stdout.strip():
        return []
    try:
        root = ElementTree.fromstring(f"<eventos>{output.stdout}</eventos>")  # noqa: S314 - salida local de wevtutil
    except ElementTree.ParseError:
        return []
    errors = []
    for event in root.findall("e:Event", _EVENT_NS):
        data = {
            item.get("Name"): (item.text or "")
            for item in event.findall("e:EventData/e:Data", _EVENT_NS)
        }
        code = data.get("errorCode") or ""
        if not code.lower().startswith("0x"):
            continue
        created = event.find("e:System/e:TimeCreated", _EVENT_NS)
        stamp = created.get("SystemTime", "") if created is not None else ""
        try:
            at = datetime.fromisoformat(stamp[:19]).replace(tzinfo=UTC)
        except ValueError:
            at = datetime.now(UTC)
        errors.append(UpdateError(int(code, 16), data.get("updateTitle") or "", at))
    return errors


def endpoint_reachable(policy: UpdatePolicy) -> tuple[str, bool]:
    if policy.wsus:
        url = urlparse(policy.wsus)
        host = url.hostname or policy.wsus
        port = url.port or (443 if url.scheme == "https" else 8530)
        return f"{host}:{port}", tcp_port_open(host, port, 3.0)
    for host in ("download.windowsupdate.com", "fe2.update.microsoft.com"):
        if tcp_port_open(host, 443, 3.0):
            return host, True
    return "servidores de Microsoft", False


_SEARCH = (
    "$ErrorActionPreference='Stop'; try { "
    "$s = (New-Object -ComObject Microsoft.Update.Session).CreateUpdateSearcher(); "
    "$r = $s.Search('IsInstalled=0 and IsHidden=0'); "
    "@{ok=($r.ResultCode -eq 2); count=$r.Updates.Count; code=0} | ConvertTo-Json -Compress "
    "} catch { @{ok=$false; count=0; code=$_.Exception.HResult} | ConvertTo-Json -Compress }"
)


def search_updates(ctx: ToolContext) -> tuple[bool, int, int]:
    """Busca de verdad con la API de Windows Update: (funcionó, pendientes, código de error)."""
    ctx.progress(0, 0, "Buscando actualizaciones con Windows Update (hasta 4 minutos)")
    output = powershell(ctx, _SEARCH, timeout_s=_SEARCH_TIMEOUT_S)
    try:
        data = json.loads(output.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return False, 0, 0
    return (
        bool(data.get("ok")),
        int(data.get("count") or 0),
        int(data.get("code") or 0) & 0xFFFFFFFF,
    )


# --- Diagnóstico -------------------------------------------------------------------------------


@dataclass
class Finding:
    key: str
    label: str
    status: CheckStatus
    detail: str
    fix: str | None = None
    technical: str | None = None
    action: ActionLink | None = None

    def check(self) -> Check:
        return Check(
            label=self.label,
            status=self.status,
            detail=self.detail,
            technical=self.technical,
            fix=self.action,
        )


@dataclass
class Diagnosis:
    findings: list[Finding] = field(default_factory=list)
    policy: UpdatePolicy = field(default_factory=UpdatePolicy)

    @property
    def fixes(self) -> list[str]:
        return list(dict.fromkeys(f.fix for f in self.findings if f.fix))

    @property
    def blocking(self) -> list[Finding]:
        return [f for f in self.findings if f.status is CheckStatus.FAIL and not f.fix]


def diagnose(env: SupportEnvironment) -> Diagnosis:
    found = Diagnosis(policy=update_policy())
    add = found.findings.append
    policy = found.policy

    disabled = [s for s in (service(env, name) for name in _CORE) if s.disabled]
    if disabled:
        names = ", ".join(s.name for s in disabled)
        if policy.automatic_disabled:
            add(
                Finding(
                    "services",
                    "Servicios deshabilitados",
                    CheckStatus.FAIL,
                    f"{names} deshabilitado por una directiva de la empresa: no se cambia.",
                )
            )
        else:
            add(
                Finding(
                    "services",
                    "Servicios deshabilitados",
                    CheckStatus.WARN,
                    f"{names} está deshabilitado y Windows Update no puede funcionar. Se "
                    "vuelve a habilitar (inicio manual, como viene Windows).",
                    fix="services",
                )
            )
    else:
        add(
            Finding(
                "services",
                "Servicios",
                CheckStatus.OK,
                "Windows Update, BITS y criptografía habilitados",
            )
        )

    if policy.wsus:
        add(
            Finding(
                "policy",
                "Servidor de la empresa (WSUS)",
                CheckStatus.INFO,
                f"Las actualizaciones vienen de {policy.wsus}, no de Microsoft.",
            )
        )
    reading = read_policies(env)
    see = link("updates.policies", "Ver restricciones y su origen", Tone.NEUTRAL)
    for area in (Area.ACCESS, Area.AUTOMATIC):
        found_here = [r for r in reading.restrictions if r.area is area]
        if not found_here:
            continue
        first = found_here[0]
        origin = _origin_text(first)
        blocking = any(r.blocks for r in found_here)
        add(
            Finding(
                area.value,
                f"{AREA_LABELS[area]}: restringido por directiva",
                CheckStatus.WARN if blocking else CheckStatus.INFO,
                f"{first.meaning} ({origin}). Es una decisión administrativa: Honey Support no "
                "la cambia ni la rodea; renovar la caché o reparar componentes no la resuelve.",
                technical=", ".join(f"{r.name}={r.value}" for r in found_here),
                action=see,
            )
        )
    if reading.unreadable:
        add(
            Finding(
                "origin",
                "Origen de las directivas",
                CheckStatus.INFO,
                "No se pudo leer " + ", ".join(reading.unreadable) + ": su origen queda como "
                "desconocido, no como ausente.",
            )
        )

    target, reachable = endpoint_reachable(policy)
    if reachable:
        add(Finding("network", "Conexión", CheckStatus.OK, f"Responde {target}"))
    else:
        add(
            Finding(
                "network",
                "Conexión",
                CheckStatus.FAIL,
                f"No responde {target}: sin internet, proxy o firewall. Revise la red primero.",
            )
        )

    reboot = pending_reboot()
    if reboot:
        add(
            Finding(
                "reboot",
                "Reinicio pendiente",
                CheckStatus.WARN,
                f"Windows espera un reinicio ({', '.join(reboot)}) y no instala más hasta "
                "entonces. Reinicie después de esto.",
            )
        )

    free = system_free_bytes()
    if free < _MIN_FREE:
        add(
            Finding(
                "space",
                "Poco espacio",
                CheckStatus.FAIL,
                f"Quedan {free / 1024**3:.1f} GiB en el disco del sistema; las actualizaciones "
                "grandes necesitan unos 10. Libere espacio primero.",
            )
        )

    all_errors = update_errors(env)
    store = [e for e in all_errors if _STORE_APP.match(e.title)]
    errors = [e for e in all_errors if not _STORE_APP.match(e.title)]
    if store:
        add(
            Finding(
                "store",
                "Aplicaciones de la Tienda",
                CheckStatus.INFO,
                f"{_count(len(store), 'actualización', 'actualizaciones')} de aplicaciones de la "
                f"Tienda {'falló' if len(store) == 1 else 'fallaron'}. No es "
                "Windows Update: se reintentan solas cuando la aplicación está cerrada.",
                technical=", ".join(f"0x{e.code:08X} {e.title}" for e in store[:3]),
            )
        )
    if errors:
        newest = errors[0]
        meaning, fix = explain(newest.code)
        add(
            Finding(
                "errors",
                f"Error 0x{newest.code:08X}",
                CheckStatus.WARN,
                f"{meaning} ({newest.at.astimezone():%d/%m %H:%M}"
                + (f", «{newest.title[:60]}»" if newest.title else "")
                + ")."
                + (" Se corrige." if fix else ""),
                fix=fix,
                technical=f"0x{newest.code:08X} {newest.title}",
            )
        )
    else:
        add(
            Finding(
                "errors", "Errores recientes", CheckStatus.OK, "Sin errores en los últimos 7 días"
            )
        )
    return found


def read_policies(env: SupportEnvironment) -> wupolicy.PolicyReading:
    try:
        return wupolicy.read(env.user)
    except OSError as error:  # una lectura que falla no es «sin restricciones»
        return wupolicy.PolicyReading(unreadable=[f"las directivas ({error})"])


def _origin_text(item: Restriction) -> str:
    if item.origin is Origin.DOMAIN and item.source:
        return f"GPO de dominio «{item.source}»"
    return ORIGIN_LABELS[item.origin].lower() if item.origin is not Origin.MDM else "MDM"


def _policies(_params: Params, ctx: ToolContext) -> ToolResult:
    reading = read_policies(ctx.env)
    found = reading.restrictions
    rows = [
        {
            "id": f"{r.scope}-{r.name}",
            "area": AREA_LABELS[r.area],
            "label": r.label,
            "meaning": r.meaning,
            "value": str(r.value),
            "scope": r.scope,
            "origin": _origin_text(r),
            "link": r.link or "",
            "manage": ORIGIN_GUIDANCE[r.origin],
            # Lo que no se cambia aquí se pide a quien lo administra (entrega 2).
            "requestable": r.origin in (Origin.DOMAIN, Origin.MDM),
            # Lo que viene solo de la directiva local del equipo se puede quitar aquí (entrega 3).
            "name": r.name,
            "local_editable": r.origin is Origin.LOCAL
            and r.scope == "Equipo"
            and editable(r.key, r.name) is not None,
        }
        for r in found
    ]
    blocking = [r for r in found if r.blocks]
    checks = [
        Check(
            label="Buscar actualizaciones",
            status=CheckStatus.FAIL if blocking else CheckStatus.OK,
            detail=(
                "; ".join(f"{r.meaning} ({_origin_text(r)})" for r in blocking)
                if blocking
                else "Ninguna directiva impide buscar e instalar como administrador"
            ),
        ),
        *[
            Check(
                label=AREA_LABELS[area],
                status=CheckStatus.WARN if any(r.area is area for r in found) else CheckStatus.OK,
                detail="; ".join(r.meaning for r in found if r.area is area)
                or "Sin directivas que lo cambien",
            )
            for area in (Area.ACCESS, Area.AUTOMATIC, Area.SOURCE, Area.DRIVERS)
        ],
    ]
    if reading.unreadable:
        checks.append(
            Check(
                label="Origen",
                status=CheckStatus.WARN,
                detail="No se pudo leer "
                + ", ".join(reading.unreadable)
                + ": esas directivas quedan como de origen desconocido.",
            )
        )
    return ToolResult(
        summary=[
            fact("Directivas que cambian algo", str(len(found))),
            fact(
                "Impiden actualizar",
                str(len(blocking)),
                Tone.BAD if blocking else Tone.OK,
            ),
            fact("Fuentes leídas", str(reading.sources)),
        ],
        checks=checks,
        tables=[
            table(
                "restricciones",
                "Directivas de Windows Update",
                [
                    col("label", "Directiva"),
                    col("meaning", "Qué hace"),
                    col("origin", "Origen"),
                    col("area", "Área", priority=2),
                    col("value", "Valor", priority=2),
                    col("scope", "Ámbito", priority=3),
                    col("link", "Vínculo de la GPO", priority=3),
                    col("manage", "Cómo se cambia", priority=2),
                ],
                rows,
                "id",
                actions=[
                    ActionLink(
                        tool="updates.policy_request",
                        label="Pedir excepción",
                        params={"policy": "{id}"},
                        when="requestable",
                    ),
                    ActionLink(
                        tool="updates.policy_set",
                        label="Quitar de la directiva local",
                        params={"policy": "{name}", "state": "not_configured"},
                        tone=Tone.WARN,
                        when="local_editable",
                    ),
                ],
            )
        ],
        text=(
            "Honey Support no escribe directivas. Para cambiarlas, el administrador las ajusta en "
            "su origen (GPMC, gpedit.msc o la consola MDM) y después se vuelve a revisar aquí."
        ),
    )


# --- Revisión y arreglos -------------------------------------------------------------------------

_VERBS = {
    "services": "habilitar los servicios",
    "cache": "renovar la caché de Windows Update",
    "dism": "reparar el almacén de componentes con DISM (puede tardar 15 minutos)",
}


def _review(_params: Params, env: SupportEnvironment) -> tuple[str, list[Check], bool]:
    found = diagnose(env)
    checks = [f.check() for f in found.findings]
    if found.blocking:
        return f"{found.blocking[0].detail.split(':')[0]}. Resuélvalo primero.", checks, False
    if found.fixes:
        verbs = [_VERBS[f] for f in found.fixes]
        what = verbs[0] if len(verbs) == 1 else f"{', '.join(verbs[:-1])} y {verbs[-1]}"
        return (
            f"Se va a {what}. Después se buscan actualizaciones para comprobar que funciona.",
            checks,
            True,
        )
    return (
        "No se ve una causa en el equipo. Se buscan actualizaciones de verdad; si falla, su código "
        "dice qué corregir y se corrige.",
        checks,
        True,
    )


def _wait_state(env: SupportEnvironment, name: str, running: bool, timeout_s: float = 30) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if service(env, name).running is running:
            return True
        _pause(1)
    return False


def _pause(seconds: float) -> None:
    time.sleep(seconds)


def _fix_services(ctx: ToolContext) -> Check:
    changed = []
    for name in _CORE:
        if service(ctx.env, name).disabled:
            ctx.command([SC, "config", name, "start=", "demand"], timeout_s=30)
            changed.append(name)
    ok = all(not service(ctx.env, name).disabled for name in _CORE)
    return Check(
        label="Habilitar servicios",
        status=CheckStatus.OK if ok else CheckStatus.FAIL,
        detail=f"{', '.join(changed)} con inicio manual"
        if ok
        else "Windows no permitió cambiarlos",
        technical="Antes: deshabilitado (sc config <servicio> start= disabled para volver)",
    )


def _fix_cache(ctx: ToolContext) -> Check:
    windows = Path(os.environ.get("SYSTEMROOT") or r"C:\Windows")
    for name in _RESET:
        ctx.command([SC, "stop", name], timeout_s=30, quiet=True)
    stopped = all(_wait_state(ctx.env, name, False) for name in ("wuauserv", "bits"))
    stamp = datetime.now(UTC).strftime("%Y%m%d%H%M%S")
    renamed = []
    try:
        for folder in (windows / "SoftwareDistribution", windows / "System32" / "catroot2"):
            if folder.exists():
                target = folder.with_name(f"{folder.name}.old-{stamp}")
                try:
                    folder.rename(target)
                    renamed.append(target.name)
                except OSError as error:
                    ctx.warn(f"No se pudo renombrar {folder.name}: {error.strerror}")
    finally:
        for name in ("cryptsvc", "bits", "wuauserv"):
            ctx.command([SC, "start", name], timeout_s=30, quiet=True)
    ok = stopped and len(renamed) == 2
    return Check(
        label="Renovar la caché de Windows Update",
        status=CheckStatus.OK if ok else CheckStatus.FAIL,
        detail="SoftwareDistribution y catroot2 renovadas; las anteriores quedan renombradas"
        if ok
        else "Algún servicio no se detuvo o una carpeta siguió en uso",
        technical=", ".join(renamed) or None,
    )


def _fix_dism(ctx: ToolContext) -> Check:
    ctx.progress(0, 0, "Reparando el almacén de componentes (DISM, hasta 30 minutos)")
    output = ctx.command(
        [DISM, "/Online", "/Cleanup-Image", "/RestoreHealth", "/NoRestart"], timeout_s=3600
    )
    return Check(
        label="Reparar el almacén de componentes",
        status=CheckStatus.OK if output.ok else CheckStatus.FAIL,
        detail="DISM terminó sin errores" if output.ok else "DISM no pudo repararlo",
        technical=None if output.ok else output.text[-300:],
    )


_FIXERS = {"services": _fix_services, "cache": _fix_cache, "dism": _fix_dism}


def _updates(_params: Params, ctx: ToolContext) -> ToolResult:
    found = diagnose(ctx.env)
    if found.blocking:
        raise ValueError(found.blocking[0].detail)
    applied: list[Check] = []
    done: set[str] = set()
    pending = list(found.fixes)
    ok, count, code = False, 0, 0
    # Arreglar lo visto, buscar; si la búsqueda falla, su código decide el siguiente arreglo.
    for _round in range(3):
        for key in pending:
            if key in done:
                continue
            done.add(key)
            ctx.info(f"Corrigiendo: {_VERBS[key]}")
            applied.append(_FIXERS[key](ctx))
        ok, count, code = search_updates(ctx)
        if ok:
            break
        meaning, fix = explain(code)
        ctx.warn(f"La búsqueda falló: {meaning} (0x{code:08X})")
        if not fix or fix in done:
            break
        pending = [fix]
    checks = [*applied]
    if ok:
        checks.append(
            Check(
                label="Windows Update responde",
                status=CheckStatus.OK,
                detail=f"La búsqueda funcionó: {count} actualizaciones pendientes"
                if count
                else "La búsqueda funcionó: el equipo está al día",
            )
        )
    else:
        meaning, _fix = explain(code)
        checks.append(
            Check(
                label="Windows Update responde",
                status=CheckStatus.FAIL,
                detail=f"La búsqueda sigue fallando: {meaning}.",
                technical=f"0x{code:08X}" if code else None,
                fix=link("network.connectivity", "Revisar la red")
                if code in (0x8024402C, 0x80072EE2, 0x80072EFD)
                else None,
            )
        )
    reboot = pending_reboot()
    return ToolResult(
        summary=[
            fact("Pendientes", count if ok else None),
            *([fact("Reinicio", "Pendiente: reinicie para terminar")] if reboot else []),
        ],
        checks=checks,
        verified=ok,
    )


updates = SupportTool(
    tool(
        "system.updates",
        "Sistema",
        "Windows Update no actualiza",
        "Encuentra la causa (servicios, directivas, conexión, reinicio, espacio o el código de "
        "error de Windows Update), corrige solo esa y comprueba buscando actualizaciones.",
        Risk.CHANGE,
        admin=True,
        network=True,
        action="Corregir Windows Update",
    ),
    lambda _p, _e: [
        step("Servicios y su tipo de inicio", "sc qc wuauserv"),
        step(
            "Directivas de la empresa (solo lectura)",
            r"reg query HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate",
        ),
        step(
            "Errores recientes", "Get-WinEvent -ProviderName Microsoft-Windows-WindowsUpdateClient"
        ),
        step(
            "Corregir: servicios, caché (SoftwareDistribution y catroot2) o DISM",
            "DISM /Online /Cleanup-Image /RestoreHealth",
        ),
        step("Buscar actualizaciones con la API de Windows Update para comprobar"),
    ],
    _updates,
    review=_review,
)


def _policies_state(_params: Params, env: SupportEnvironment) -> str:
    """Huella de lo que leyó la revisión: si cambia una directiva o su origen, quedó atrás."""
    found = read_policies(env).restrictions
    text = "|".join(
        sorted(f"{r.key}\\{r.name}={r.value}@{r.origin.value}:{r.source}" for r in found)
    )
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def exception_request(item: Restriction, device: str, reason: str) -> dict[str, object]:
    """La solicitud para el administrador: qué directiva, de dónde viene y qué se pide."""
    return {
        "equipo": device,
        "fecha": datetime.now(UTC).isoformat(timespec="seconds"),
        "directiva": item.label,
        "clave": f"{'HKCU' if item.scope == 'Usuario' else 'HKLM'}\\{item.key}\\{item.name}",
        "valor_actual": item.value,
        "efecto": item.meaning,
        "origen": _origin_text(item),
        "gpo": item.source,
        "vinculo": item.link,
        "pedido": "Que esta directiva deje de aplicarse a este equipo (no configurada) o una "
        "excepción para él",
        "motivo": reason or None,
    }


def _request_text(request: dict[str, object]) -> str:
    labels = {
        "equipo": "Equipo",
        "fecha": "Fecha",
        "directiva": "Directiva",
        "clave": "Clave",
        "valor_actual": "Valor actual",
        "efecto": "Qué hace",
        "origen": "Origen",
        "gpo": "GPO",
        "vinculo": "Vínculo",
        "pedido": "Se pide",
        "motivo": "Motivo",
    }
    lines = ["Solicitud de excepción de Windows Update", ""]
    lines += [f"{labels[k]}: {v}" for k, v in request.items() if v not in (None, "")]
    lines += ["", "Generado por Honey Support. No se envió a ningún lado."]
    return "\n".join(lines)


def _policy_request(params: Params, ctx: ToolContext) -> ToolResult:
    found = {f"{r.scope}-{r.name}": r for r in read_policies(ctx.env).restrictions}
    item = found.get(str(params["policy"]))
    if item is None:
        raise ValueError("Esa directiva ya no se aplica: vuelva a revisar las restricciones")
    if item.origin not in (Origin.DOMAIN, Origin.MDM):
        raise ValueError("Solo se pide excepción de lo que administra el dominio o MDM")
    request = exception_request(item, socket.gethostname(), str(params.get("reason") or ""))
    stem = f"excepcion-wu-{re.sub(r'[^A-Za-z0-9]+', '-', item.name)}"
    text_path = ctx.output_path(f"{stem}.txt")
    json_path = ctx.output_path(f"{stem}.json")
    text_path.write_text(_request_text(request), encoding="utf-8")
    json_path.write_text(json.dumps(request, ensure_ascii=False, indent=2), encoding="utf-8")
    return ToolResult(
        summary=[fact("Directiva", item.label), fact("Origen", _origin_text(item))],
        checks=[
            Check(
                label="Solicitud lista",
                status=CheckStatus.OK,
                detail="Entréguela a quien administra la GPO o MDM; Honey Support no la envía "
                "ni cambia la directiva",
            )
        ],
        files=[
            FileRef(label="Solicitud (texto)", path=str(text_path)),
            FileRef(label="Solicitud (JSON)", path=str(json_path)),
        ],
        verified=text_path.is_file() and json_path.is_file(),
    )


def _wanted(params: Params) -> int | None:
    if params.get("state") == "value":
        return int(params.get("value") or 0)
    return None


def _set_review(params: Params, env: SupportEnvironment) -> tuple[str | None, list[Check], bool]:
    target = wupolicy_write.local_policy()
    try:
        proposal = wupolicy_write.propose(target, env, str(params["policy"]), _wanted(params))
    except wupolicy_write.PolicyEditRefused as error:
        return (
            "No se cambia aquí.",
            [Check(label="Directiva local", status=CheckStatus.FAIL, detail=str(error))],
            True,
        )
    before = "no configurada" if proposal.before is None else "configurada en la directiva local"
    after = "no configurada" if proposal.value is None else f"valor {proposal.value}"
    return (
        f"«{proposal.label}» pasa de {before} a {after}, solo en la directiva local de este "
        "equipo. Se respalda antes y se puede revertir.",
        [
            Check(
                label="Origen",
                status=CheckStatus.OK,
                detail="Solo la directiva local; ninguna GPO de dominio ni MDM la gobierna",
            )
        ],
        True,
    )


def _policy_set(params: Params, ctx: ToolContext) -> ToolResult:
    target = wupolicy_write.local_policy()
    proposal = wupolicy_write.propose(target, ctx.env, str(params["policy"]), _wanted(params))
    record = wupolicy_write.apply_change(target, ctx, proposal)
    ctx.info(f"Directiva local cambiada; registro del cambio {record['id']}")
    refreshed = wupolicy_write.refresh(ctx)
    return _policy_result(
        target, ctx, proposal.key, proposal.name, proposal.value, refreshed, record
    )


def _policy_result(
    target: wupolicy_write.LocalPolicy,
    ctx: ToolContext,
    key: str,
    name: str,
    expected: int | None,
    refreshed: bool,
    record: dict[str, object] | None,
) -> ToolResult:
    effective = target.registry.get(key, name)
    value = None if effective is None else effective[1]
    matches = value == expected
    governed = [
        r
        for r in (target.reading or (lambda e: read_policies(e)))(ctx.env).restrictions
        if r.name == name and r.origin in (Origin.DOMAIN, Origin.MDM)
    ]
    checks = [
        Check(
            label="Valor efectivo",
            status=CheckStatus.OK if matches else CheckStatus.FAIL,
            detail=("No configurada" if value is None else f"Valor {value}")
            + (
                ""
                if matches
                else f"; se esperaba {expected if expected is not None else 'ninguno'}"
            ),
        ),
        Check(
            label="Directiva aplicada de nuevo",
            status=CheckStatus.OK if refreshed else CheckStatus.WARN,
            detail="gpupdate terminó bien"
            if refreshed
            else "gpupdate no terminó bien: el cambio se aplica en el próximo ciclo o al reiniciar",
        ),
    ]
    if governed:
        checks.append(
            Check(
                label="Dominio o MDM",
                status=CheckStatus.WARN,
                detail=f"Ahora la aplica {_origin_text(governed[0])}: no se reintenta",
            )
        )
    if record is not None:
        checks.append(
            Check(
                label="Se puede revertir",
                status=CheckStatus.INFO,
                detail="El estado anterior quedó registrado y respaldado",
                fix=ActionLink(
                    tool="updates.policy_revert",
                    label="Revertir este cambio",
                    params={"change": str(record["id"])},
                    tone=Tone.WARN,
                ),
            )
        )
    return ToolResult(
        summary=[
            fact("Directiva", name),
            fact("Ahora", "No configurada" if value is None else str(value)),
        ],
        checks=checks,
        verified=matches and not governed,
    )


def _revert_review(params: Params, env: SupportEnvironment) -> tuple[str | None, list[Check], bool]:
    try:
        record = wupolicy_write.change_record(env, str(params["change"]))
    except ValueError as error:
        return None, [Check(label="Cambio", status=CheckStatus.FAIL, detail=str(error))], True
    return (
        f"«{record['label']}» vuelve a como estaba antes del cambio del {record['at']}, si nadie "
        "la cambió después.",
        [],
        True,
    )


def _policy_revert(params: Params, ctx: ToolContext) -> ToolResult:
    target = wupolicy_write.local_policy()
    record = wupolicy_write.change_record(ctx.env, str(params["change"]))
    wupolicy_write.revert_change(target, ctx, record)
    refreshed = wupolicy_write.refresh(ctx)
    before = record["before"]
    registry = before["registry"]
    expected = None if registry is None else int(registry[1])
    return _policy_result(
        target, ctx, str(record["key"]), str(record["name"]), expected, refreshed, None
    )


policy_set_tool = SupportTool(
    tool(
        "updates.policy_set",
        "Sistema",
        "Cambiar una directiva local de Windows Update",
        "Quita (o fija) una directiva de Windows Update que viene solo de la directiva local de "
        "este equipo. Nunca toca GPO de dominio ni MDM. Respalda antes y se puede revertir.",
        Risk.CHANGE,
        admin=True,
        hidden=True,
        params=[
            text("policy", "Directiva", required=True, pattern=r"[A-Za-z0-9]{1,80}"),
            choice(
                "state",
                "Estado",
                [("not_configured", "No configurada"), ("value", "Fijar un valor")],
            ),
            number("value", "Valor", default=0),
        ],
    ),
    lambda p, _e: [
        step(
            "Respaldar el archivo de la directiva local, gpt.ini y el valor efectivo",
            r"copy %SystemRoot%\System32\GroupPolicy\Machine respaldos",
        ),
        step(
            f"Quitar {p['policy']} de la directiva local"
            if p.get("state", "not_configured") == "not_configured"
            else f"Fijar {p['policy']} = {p.get('value', 0)} en la directiva local",
            r"Directiva local y HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate: "
            + str(p["policy"]),
        ),
        step("Aplicar la directiva de equipo", "gpupdate /target:computer /force"),
        step("Comprobar el valor efectivo y su origen"),
    ],
    _policy_set,
    review=_set_review,
    backup="La directiva local, gpt.ini y el valor anterior se guardan en respaldos; se puede revertir.",
)

policy_revert_tool = SupportTool(
    tool(
        "updates.policy_revert",
        "Sistema",
        "Revertir un cambio de directiva local de Windows Update",
        "Devuelve la directiva a como estaba antes de un cambio hecho con Honey Support, solo si "
        "nadie la cambió después.",
        Risk.CHANGE,
        admin=True,
        hidden=True,
        params=[text("change", "Cambio", required=True, pattern=r"[a-f0-9]{16}")],
    ),
    lambda _p, _e: [
        step("Comprobar que la directiva sigue como la dejó el cambio"),
        step("Restaurar la entrada y el valor anteriores", "gpupdate /target:computer /force"),
        step("Comprobar el valor efectivo"),
    ],
    _policy_revert,
    review=_revert_review,
)

policy_request_tool = SupportTool(
    tool(
        "updates.policy_request",
        "Sistema",
        "Pedir excepción de una directiva de Windows Update",
        "Prepara para el administrador una solicitud con la directiva, su valor, la GPO o MDM que "
        "la aplica y qué se pide. No envía nada ni cambia la directiva.",
        Risk.READ,
        params=[
            text("policy", "Directiva", required=True, pattern=r"[A-Za-z0-9 _.-]{1,120}"),
            text("reason", "Motivo (opcional)", pattern=r"[^<>]{0,300}"),
        ],
        hidden=True,
        instant=True,
    ),
    lambda p, _e: [step(f"Escribir la solicitud de {p['policy']} en salidas")],
    _policy_request,
)

policies_tool = SupportTool(
    tool(
        "updates.policies",
        "Sistema",
        "Restricciones de Windows Update",
        "Qué directivas cambian Windows Update en este equipo (acceso, automáticas, origen, "
        "controladores, aplazamientos y pausas), qué hacen y de dónde vienen: GPO de dominio con "
        "su nombre, directiva local o MDM. Solo lectura: no cambia ninguna.",
        Risk.READ,
    ),
    lambda _p, _e: [
        step(
            "Directivas efectivas del equipo y del usuario",
            r"reg query HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate /s",
        ),
        step(
            "Origen: lo que guardó la directiva local, cada GPO aplicada y MDM (solo lectura)",
            "gpresult /h informe.html",
        ),
    ],
    _policies,
    state=_policies_state,
)

TOOLS = [updates, policies_tool, policy_request_tool, policy_set_tool, policy_revert_tool]
