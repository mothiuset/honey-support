"""Adaptador de los procesos de instalación: cómo se cumple cada paso en Windows y su definición
como herramienta. La secuencia y los estados los decide ProcedureService (aplicación)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import winreg
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from honey_support.application.support.params import validate
from honey_support.application.support.ports import SupportEnvironment, Tool, ToolContext
from honey_support.application.support.procedures import ProcedureService
from honey_support.domain.installer_profiles import IF_INSTALLED, installed_decision
from honey_support.domain.packages import EntryChoiceError, choose_entry, review
from honey_support.domain.preflight import ARCH_LABELS, normalized_machine, pe_machine, runs_on
from honey_support.domain.procedures import (
    MANUAL_KINDS,
    Procedure,
    ProcedureRun,
    ProcedureStatus,
    ProcedureStep,
    StepKind,
    StepRecord,
    StepState,
)
from honey_support.domain.support import (
    ActionLink,
    Check,
    CheckStatus,
    Outcome,
    PlanStep,
    Risk,
    Tone,
    ToolResult,
)
from honey_support.infrastructure.windows.crypt32 import StoreLocation, list_certificates

from .. import packages
from ..base import (
    Params,
    SupportTool,
    check,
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
from ..winops import service_state, split_command_line
from .discover import discover, installer_rows

MSIEXEC = tool_path("msiexec.exe")
_OK_EXIT = (0, 1641, 3010)
_UNINSTALL = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"


def installed_programs() -> list[tuple[str, str]]:
    """Nombre y versión de lo registrado para desinstalar (lectura directa, sin inventario)."""
    found = []
    views = (
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
        (winreg.HKEY_CURRENT_USER, 0),
    )
    for hive, view in views:
        try:
            with winreg.OpenKey(hive, _UNINSTALL, 0, winreg.KEY_READ | view) as root:
                for index in range(winreg.QueryInfoKey(root)[0]):
                    try:
                        with winreg.OpenKey(root, winreg.EnumKey(root, index)) as key:
                            name = winreg.QueryValueEx(key, "DisplayName")[0]
                            try:
                                version = str(winreg.QueryValueEx(key, "DisplayVersion")[0])
                            except OSError:
                                version = ""
                            found.append((str(name), version))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def version_tuple(text_value: str) -> tuple[int, ...]:
    digits = "".join(c if c.isdigit() or c == "." else " " for c in text_value).split()
    return tuple(int(p) for p in digits[0].split(".") if p) if digits else ()


class WindowsStepExecutor:
    """Implementa StepExecutor: instaladores, comprobaciones y herramientas de soporte."""

    def __init__(self, tools: Callable[[], Mapping[str, Tool]]) -> None:
        self._tools = tools

    @staticmethod
    def _installer(env: SupportEnvironment, file: str) -> Path:
        base = (env.data_root / "instaladores").resolve()
        path = (base / file).resolve()
        if base not in path.parents:
            raise ValueError("El instalador debe estar dentro de HoneySupport-datos\\instaladores")
        return path

    def execute(self, item: ProcedureStep, ctx: ToolContext) -> tuple[bool, str]:
        params = item.params
        handler = {
            StepKind.INSTALL: self._install,
            StepKind.VERIFY_PROGRAM: self._program,
            StepKind.VERIFY_CERTIFICATE: self._certificate,
            StepKind.VERIFY_SERVICE: self._service,
            StepKind.VERIFY_FILE: self._file,
            StepKind.TOOL: self._tool,
            StepKind.COMMAND: self._command,
        }.get(item.kind)
        if handler is None:
            return False, "Este paso lo hace el técnico"
        return handler(params, ctx)

    def _install(self, params: Mapping[str, Any], ctx: ToolContext) -> tuple[bool, str]:
        path = self._installer(ctx.env, str(params.get("file") or ""))
        if not path.is_file():
            return False, f"No está el instalador {path}"
        policy = str(params.get("if_installed") or "install")
        detect = str(params.get("detect") or "").lower()
        if policy != "install" and detect:
            found = [
                (f"{n} {v}".strip(), version_tuple(v))
                for n, v in installed_programs()
                if detect in n.lower()
            ]
            minimum = version_tuple(str(params.get("min_version") or ""))
            skipped = installed_decision(policy, found, minimum)
            if skipped is not None:
                ctx.info(skipped[1])
                return True, skipped[1]
        prepared = None
        provenance = ""
        if packages.is_package(path):
            # Un paquete autorizado: se revisa, se extrae aparte y se ejecuta solo su instalador.
            prepared = packages.prepare(
                ctx,
                path,
                str(params.get("entry") or "") or None,
                expected_sha256=str(params.get("sha256") or "") or None,
                signature=str(params.get("signature") or "required"),
            )
            provenance = f"; {packages.describe(prepared)}"
            path = prepared.entry
        args = split_command_line(str(params["args"])) if params.get("args") else []
        msi_log: Path | None = None
        if path.suffix.lower() == ".msi":
            command = [MSIEXEC, "/i", str(path), "/qn", "/norestart", *args]
            if not any(a.lower().startswith(("/l", "-l", "/log")) for a in args):
                # Registro detallado de Windows Installer: lo único que explica un 1603.
                msi_log = ctx.output_path(f"msi-{path.stem}.log")
                command += ["/l*v", str(msi_log)]
        else:
            command = [str(path), *args]
        try:
            # Su propia carpeta: muchos instaladores buscan ahí sus archivos auxiliares.
            output = ctx.command(command, timeout_s=3600, cwd=path.parent)
        except OSError as error:
            reason = packages.security_reason(error)
            if reason:
                raise packages.SecurityBlocked(
                    packages.blocked_message(path.name, reason)
                ) from error
            raise
        extra = params.get("ok_codes") or []
        ok = output.exit_code in _OK_EXIT or output.exit_code in {
            int(c) for c in extra if str(c).lstrip("-").isdigit()
        }
        reboot = " (requiere reiniciar)" if output.exit_code in (1641, 3010) else ""
        if prepared is not None:
            if ok:
                packages.discard(prepared)
            else:
                provenance += f"; lo extraído quedó en {prepared.folder}"
        if msi_log is not None and msi_log.is_file():
            ctx.info(f"Registro del instalador: {msi_log}")
            provenance += f"; registro del instalador en {msi_log}"
        return ok, f"Código de salida {output.exit_code}{reboot}{provenance}"

    @staticmethod
    def _program(params: Mapping[str, Any], _ctx: ToolContext) -> tuple[bool, str]:
        wanted = str(params.get("name") or "").lower()
        minimum = version_tuple(str(params.get("min_version") or ""))
        matches = [(n, v) for n, v in installed_programs() if wanted and wanted in n.lower()]
        good = [m for m in matches if not minimum or version_tuple(m[1]) >= minimum]
        return bool(good), ", ".join(
            f"{n} {v}" for n, v in (good or matches)[:3]
        ) or "No está instalado"

    @staticmethod
    def _certificate(params: Mapping[str, Any], _ctx: ToolContext) -> tuple[bool, str]:
        wanted = str(params.get("text") or "").lower()
        for location in (StoreLocation.CURRENT_USER, StoreLocation.LOCAL_MACHINE):
            for cert in list_certificates(location, "My"):
                if wanted and wanted in f"{cert.subject} {cert.issuer}".lower():
                    valid = cert.not_after > datetime.now(UTC)
                    return valid, f"{cert.subject} (vence {cert.not_after:%Y-%m-%d})"
        return False, "No se encontró un certificado con ese texto"

    @staticmethod
    def _service(params: Mapping[str, Any], ctx: ToolContext) -> tuple[bool, str]:
        state = service_state(ctx, str(params.get("name") or ""))
        wanted = str(params.get("state") or "Running")
        return state == wanted, f"Estado: {state or 'no existe'}"

    @staticmethod
    def _file(params: Mapping[str, Any], _ctx: ToolContext) -> tuple[bool, str]:
        path = Path(str(params.get("path") or ""))
        return path.exists(), str(path)

    def _tool(self, params: Mapping[str, Any], ctx: ToolContext) -> tuple[bool, str]:
        target = self._tools().get(str(params.get("tool") or ""))
        if target is None:
            return False, f"Herramienta desconocida: {params.get('tool')}"
        if target.definition.requires_admin and not ctx.env.is_elevated:
            return False, "Requiere ejecutar Honey Support como administrador"
        values = validate(target.definition, dict(params.get("tool_params") or {}))
        result = target.execute(values, ctx)
        failed = [c.label for c in result.checks if c.status.value == "fail"]
        return result.verified is not False and not failed, "; ".join(
            failed
        ) or target.definition.title

    @staticmethod
    def _command(params: Mapping[str, Any], ctx: ToolContext) -> tuple[bool, str]:
        args = split_command_line(str(params.get("command") or ""))
        if not args or not Path(args[0]).is_absolute():
            return False, "El comando debe empezar con la ruta completa del programa"
        output = ctx.command(args, timeout_s=float(params.get("timeout") or 600))
        accepted = params.get("exit_codes") or [0]
        return output.exit_code in accepted, f"Código de salida {output.exit_code}"


# --- Definición como herramientas ------------------------------------------------------------------

_KIND_LABELS = {
    StepKind.INSTALL: "Instalador",
    StepKind.VERIFY_PROGRAM: "Comprobar programa",
    StepKind.VERIFY_CERTIFICATE: "Comprobar certificado",
    StepKind.VERIFY_SERVICE: "Comprobar servicio",
    StepKind.VERIFY_FILE: "Comprobar archivo",
    StepKind.TOOL: "Herramienta",
    StepKind.COMMAND: "Programa",
    StepKind.MANUAL: "Lo hace el técnico",
    StepKind.REBOOT: "Reinicio (el técnico)",
}

_STATUS_TEXT = {
    ProcedureStatus.PENDING: "Sin terminar",
    ProcedureStatus.WAITING: "Espera al técnico",
    ProcedureStatus.REBOOT_PENDING: "Falta reiniciar",
    ProcedureStatus.FAILED: "Detenido por un fallo",
    ProcedureStatus.CANCELLED: "Cancelado",
    ProcedureStatus.FINISHED_WITH_SKIPS: "Terminado con pasos omitidos",
    ProcedureStatus.FINISHED: "Terminado",
}


def _state_label(record: StepRecord, kind: StepKind) -> str:
    if record.state is StepState.OK:
        if record.by_technician:
            return "Hecho (lo confirmó el técnico)"
        return "Hecho" if kind in MANUAL_KINDS else "Hecho y comprobado"
    if record.state is StepState.SKIPPED:
        return "Omitido por el técnico" if record.by_technician else "Omitido (opcional que falló)"
    return {
        StepState.PENDING: "Pendiente",
        StepState.FAILED: "Falló",
        StepState.WAITING: "Espera al técnico",
    }[record.state]


def _outcome(procedure: Procedure, run: ProcedureRun, status: ProcedureStatus) -> Outcome:
    total = len(run.steps)
    done = sum(1 for r in run.steps if r.state in (StepState.OK, StepState.SKIPPED))
    current = run.current()
    title = next(
        (s.title for s in procedure.steps if current and s.id == current.step), "el paso siguiente"
    )
    progress = f"{done} de {total} pasos."
    if status is ProcedureStatus.FINISHED:
        checked = sum(1 for r in run.steps if r.state is StepState.OK and not r.by_technician)
        confirmed = total - checked
        tail = f", {confirmed} confirmados por el técnico" if confirmed else ""
        return Outcome(
            status=CheckStatus.OK,
            text=f"Terminado: {checked} comprobados por Honey Support{tail}.",
        )
    if status is ProcedureStatus.FINISHED_WITH_SKIPS:
        skipped = sum(1 for r in run.steps if r.state is StepState.SKIPPED)
        return Outcome(
            status=CheckStatus.WARN,
            text=f"Terminado con {skipped} omitidos: revise si hacen falta.",
        )
    if status is ProcedureStatus.WAITING:
        return Outcome(
            status=CheckStatus.WARN,
            text=f"Espera al técnico en «{title}». {progress} Hágalo, márquelo y continúe.",
        )
    if status is ProcedureStatus.REBOOT_PENDING:
        return Outcome(
            status=CheckStatus.WARN,
            text=f"Falta reiniciar el equipo. {progress} Después márquelo y continúe.",
        )
    if status is ProcedureStatus.FAILED:
        return Outcome(
            status=CheckStatus.FAIL,
            text=f"Se detuvo: «{title}» falló. {progress} Corríjalo y reintente, u omítalo.",
        )
    if status is ProcedureStatus.CANCELLED:
        return Outcome(
            status=CheckStatus.SKIPPED,
            text=f"Se canceló en «{title}». {progress} Lo hecho quedó guardado.",
        )
    return Outcome(status=CheckStatus.INFO, text=f"Sin terminar: {progress} Puede continuar.")


def report(procedure: Procedure, run: ProcedureRun) -> ToolResult:
    """Estado de la ejecución en el formato de resultado que la interfaz sabe mostrar.

    Cada fila y el resultado ofrecen solo las acciones válidas en ese estado: nada si terminó,
    marcar como hecho solo el paso manual que sigue, reintentar solo si algo falló.
    """
    status = run.status(procedure)
    current = run.current()
    open_run = not run.finished
    rows = []
    for item in procedure.steps:
        record = run.record(item.id)
        is_current = open_run and current is not None and current.step == item.id
        rows.append(
            {
                "id": item.id,
                "run": run.id,
                "title": item.title,
                "kind": _KIND_LABELS.get(item.kind, item.kind.value),
                "state": _state_label(record, item.kind),
                "detail": record.detail or (item.help or ""),
                "canConfirm": is_current and item.kind in MANUAL_KINDS,
                "canSkip": is_current,
            }
        )
    done = sum(1 for r in run.steps if r.state in (StepState.OK, StepState.SKIPPED))
    finished = status in (ProcedureStatus.FINISHED, ProcedureStatus.FINISHED_WITH_SKIPS)
    tone = {
        ProcedureStatus.FINISHED: Tone.OK,
        ProcedureStatus.FAILED: Tone.BAD,
    }.get(status, Tone.WARN)
    title = f"{procedure.name} (v{procedure.version})" if procedure.version else procedure.name
    tables = [
        table(
            "pasos",
            "Pasos",
            [
                col("title", "Paso"),
                col("state", "Estado"),
                col("detail", "Detalle", priority=2),
                col("kind", "Tipo", priority=3),
            ],
            rows,
            "id",
            actions=[
                ActionLink(
                    tool="procedure.mark",
                    label="Marcar como hecho",
                    tone=Tone.OK,
                    params={"run": "{run}", "step": "{id}", "state": "ok"},
                    when="canConfirm",
                ),
                ActionLink(
                    tool="procedure.mark",
                    label="Omitir",
                    params={"run": "{run}", "step": "{id}", "state": "skip"},
                    when="canSkip",
                ),
            ],
        )
    ]
    if status in (ProcedureStatus.PENDING, ProcedureStatus.CANCELLED, ProcedureStatus.FAILED):
        actions = []
        if status is not ProcedureStatus.FAILED:
            actions.append(link("procedure.run", "Continuar el proceso", run="{run}"))
        else:
            actions.append(
                link(
                    "procedure.run",
                    "Reintentar lo que falló",
                    Tone.WARN,
                    run="{run}",
                    retry_failed="yes",
                )
            )
        tables.append(
            table(
                "continuar",
                "Continuar",
                [col("run", "Ejecución")],
                [{"run": run.id}],
                "run",
                actions=actions,
            )
        )
    automatic_ok = all(
        r.state is StepState.OK and not r.by_technician
        for r, s in zip(run.steps, procedure.steps, strict=False)
        if s.kind not in MANUAL_KINDS
    )
    return ToolResult(
        summary=[
            fact("Proceso", title),
            fact("Estado", _STATUS_TEXT[status], tone),
            fact("Avance", f"{done} de {len(run.steps)} pasos", tone),
            fact("Ejecución", run.id),
            fact("Equipo", run.device),
        ],
        tables=tables,
        verified=(
            True
            if finished and automatic_ok
            else (False if status is ProcedureStatus.FAILED else None)
        ),
        outcome=_outcome(procedure, run, status),
    )


def _equivalent(item: ProcedureStep) -> str | None:
    params: dict[str, Any] = item.params
    if item.kind is StepKind.INSTALL:
        file, args = str(params.get("file", "")), str(params.get("args", ""))
        if file.lower().endswith(".msi"):
            return f'msiexec /i "instaladores\\{file}" /qn /norestart {args}'.strip()
        return f'"instaladores\\{file}" {args}'.strip()
    if item.kind is StepKind.TOOL:
        return f"Herramienta {params.get('tool')}"
    if item.kind is StepKind.COMMAND:
        return str(params.get("command"))
    if item.kind is StepKind.VERIFY_SERVICE:
        return f"sc query {params.get('name')}"
    return None


def inspect_package(params: Params, ctx: ToolContext) -> ToolResult:
    """Lo que trae un paquete, sin extraerlo ni ejecutarlo, y el paso listo para copiar."""
    path = WindowsStepExecutor._installer(ctx.env, str(params["file"]))  # noqa: SLF001
    if not path.is_file():
        raise ValueError(f"No está {path.name} en HoneySupport-datos\\instaladores")
    if not packages.is_package(path):
        raise ValueError("Elija un paquete .zip o .7z")
    digest = packages.sha256_of(path, ctx.cancel)
    found = review(packages.entries_of(ctx, path))
    try:
        entry: str | None = choose_entry(found, None)
        choice_detail = f"Se ejecutará «{entry}»"
        choice_ok: bool | None = True
    except EntryChoiceError as error:
        entry, choice_detail, choice_ok = None, str(error), False
    origin = packages.origin(path)
    example = {
        "id": "instalar",
        "kind": "install",
        "title": f"Instalar {path.stem}",
        "params": {
            "file": params["file"],
            **({"entry": entry} if entry else {"entry": "<elija uno de la tabla>"}),
            "args": "",
            "sha256": digest,
        },
    }
    return ToolResult(
        summary=[
            fact("Paquete", path.name),
            fact("Tamaño", f"{path.stat().st_size / 1024**2:.1f} MB"),
            fact("Expandido", f"{found.total_bytes / 1024**2:.1f} MB"),
            fact("Entradas", str(found.entries)),
            fact("SHA-256", digest),
            fact("Origen", f"Descargado de {origin}" if origin else "Sin marca de descarga"),
        ],
        checks=[
            check(
                "Rutas seguras para extraer",
                found.safe,
                None
                if found.safe
                else "; ".join(f"{n or 'paquete'}: {r}" for n, r in found.problems[:5]),
            ),
            check("Instalador a ejecutar", choice_ok, choice_detail, warn=True),
            check(
                "Firma del instalador",
                None,
                "Se comprueba al prepararlo, antes de ejecutarlo: sin firma válida no se ejecuta "
                "salvo que el paso diga «signature»: «optional»",
            ),
        ],
        tables=[
            table(
                "candidatos",
                "Instaladores y scripts del paquete",
                [col("name", "Entrada"), col("kind", "Tipo")],
                [{"name": n, "kind": "Instalador"} for n in found.installers]
                + [{"name": n, "kind": "Script (paso «command»)"} for n in found.scripts],
                "name",
            ),
            table(
                "problemas",
                "Lo que impide extraerlo",
                [col("name", "Entrada"), col("reason", "Motivo")],
                [{"name": n or "(paquete)", "reason": r} for n, r in found.problems],
                "name",
            ),
        ],
        text="Paso para el proceso:\n" + json.dumps(example, ensure_ascii=False, indent=2),
    )


_HASH_UP_TO = 2 * 1024**3  # más grande, el SHA-256 se comprueba al prepararlo


def this_machine() -> str:
    return normalized_machine(
        os.environ.get("PROCESSOR_ARCHITECTURE", ""), os.environ.get("PROCESSOR_ARCHITEW6432")
    )


def _architecture(path: Path) -> str | None:
    try:
        with path.open("rb") as handle:
            return pe_machine(handle.read(4096))
    except OSError:
        return None


def preflight(
    procedure: Procedure,
    pending: list[ProcedureStep],
    env: SupportEnvironment,
    tools: Mapping[str, Tool],
) -> tuple[list[Check], bool]:
    """Lo que impediría cada paso pendiente, sin cambiar nada (PF-003). Devuelve las
    verificaciones y si esta ejecución necesita administrador."""
    checks: list[Check] = []
    needs_admin = False
    machine = this_machine()
    package_bytes = 0

    def flag(item: ProcedureStep, status: CheckStatus, detail: str) -> None:
        checks.append(Check(label=item.title, status=status, detail=detail))

    for item in pending:
        params = item.params
        if item.kind is StepKind.INSTALL:
            needs_admin = True  # un instalador escribe en Program Files y en HKLM
            policy = str(params.get("if_installed") or "install")
            if policy not in IF_INSTALLED:
                flag(item, CheckStatus.FAIL, f"«if_installed» debe ser {', '.join(IF_INSTALLED)}")
                continue
            if policy != "install" and not params.get("detect"):
                flag(
                    item,
                    CheckStatus.FAIL,
                    "Con «if_installed» hace falta «detect»: el nombre del programa instalado",
                )
                continue
            if policy == "update" and not params.get("min_version"):
                flag(item, CheckStatus.FAIL, "Con «update» hace falta «min_version»")
                continue
            try:
                path = WindowsStepExecutor._installer(env, str(params.get("file") or ""))  # noqa: SLF001
            except ValueError as error:
                flag(item, CheckStatus.FAIL, str(error))
                continue
            if not path.is_file():
                flag(item, CheckStatus.FAIL, f"Falta {path.name} en la carpeta de instaladores")
                continue
            expected = str(params.get("sha256") or "").strip().lower()
            if (
                expected
                and path.stat().st_size <= _HASH_UP_TO
                and packages.sha256_of(path) != expected
            ):
                flag(
                    item,
                    CheckStatus.FAIL,
                    "Su SHA-256 no es el del proceso: no es el archivo autorizado o está dañado",
                )
                continue
            if packages.is_package(path):
                if path.suffix.lower() == ".zip":
                    try:
                        found = review(packages._zip_entries(path))  # noqa: SLF001
                    except packages.PackageError as error:
                        flag(item, CheckStatus.FAIL, str(error))
                        continue
                    if not found.safe:
                        name, reason = found.problems[0]
                        flag(item, CheckStatus.FAIL, f"El paquete no se extrae: {name} {reason}")
                        continue
                    try:
                        choose_entry(found, str(params.get("entry") or "") or None)
                    except EntryChoiceError as error:
                        flag(item, CheckStatus.FAIL, str(error))
                        continue
                    package_bytes += found.total_bytes
                else:
                    package_bytes += path.stat().st_size * 3
                flag(item, CheckStatus.OK, f"{path.name}: paquete listo para revisar y extraer")
                continue
            if path.suffix.lower() == ".exe":
                arch = _architecture(path)
                fits = runs_on(arch, machine) if arch else None
                if fits is False:
                    flag(
                        item,
                        CheckStatus.FAIL,
                        f"{path.name} es de {ARCH_LABELS.get(arch or '', arch)} y este equipo es "
                        f"{ARCH_LABELS.get(machine, machine)}",
                    )
                    continue
            flag(item, CheckStatus.OK, f"{path.name} está y corre en este equipo")
        elif item.kind is StepKind.TOOL:
            target = tools.get(str(params.get("tool") or ""))
            if target is None:
                flag(item, CheckStatus.FAIL, f"Herramienta desconocida: {params.get('tool')}")
            elif target.definition.requires_admin:
                needs_admin = True
        elif item.kind is StepKind.COMMAND:
            args = split_command_line(str(params.get("command") or ""))
            if not args or not Path(args[0]).is_absolute():
                flag(item, CheckStatus.FAIL, "El comando debe empezar con la ruta completa")
            elif not Path(args[0]).is_file():
                flag(item, CheckStatus.FAIL, f"No existe {args[0]}")
        elif item.kind in MANUAL_KINDS:
            flag(item, CheckStatus.INFO, "Lo hace usted: el proceso se detiene aquí")
    if package_bytes:
        root = env.data_root
        try:
            free = shutil.disk_usage(root if root.exists() else root.anchor).free
        except OSError:
            free = None
        needed = int(package_bytes * 1.1) + 256 * 1024**2
        if free is not None and free < needed:
            checks.append(
                Check(
                    label="Espacio para extraer",
                    status=CheckStatus.FAIL,
                    detail=f"Hacen falta {needed // 1024**2} MB y quedan {free // 1024**2} MB",
                )
            )
    if needs_admin and env.is_elevated is False:
        checks.append(
            Check(
                label="Permiso de administrador",
                status=CheckStatus.INFO,
                detail="Windows pedirá permiso para esta ejecución; el resto de Honey Support "
                "sigue sin elevar",
            )
        )
    return checks, needs_admin


def procedure_tools(
    service: ProcedureService, tools: Callable[[], Mapping[str, Tool]]
) -> list[SupportTool]:
    executor = WindowsStepExecutor(tools)

    def review_run(params: Params, env: SupportEnvironment) -> tuple[str | None, list[Check], bool]:
        run = service.run(params["run"]) if params.get("run") else None
        procedure = (
            service.procedure_of(run)
            if run
            else service.get(params["procedure"], int(params.get("version") or 0) or None)
        )
        pending = service.pending_steps(procedure, run)
        checks, needs_admin = preflight(procedure, pending, env, tools())
        blocked = [c for c in checks if c.status is CheckStatus.FAIL]
        if blocked:
            summary = (
                f"{len(blocked)} de {len(pending)} pasos no pueden hacerse así: resuelva lo "
                "marcado en rojo antes de empezar."
            )
        else:
            summary = f"Se harán {len(pending)} pasos en orden; se detiene en cada paso manual."
        return summary, checks, needs_admin

    def describe(procedure: Procedure, steps: list[ProcedureStep]) -> list[PlanStep]:
        return [
            step(
                f"{s.title}{' (opcional)' if s.optional else ''}",
                _equivalent(s),
                "Lo hace el técnico" if s.kind in (StepKind.MANUAL, StepKind.REBOOT) else None,
            )
            for s in steps
        ]

    def inspect(
        procedure: Procedure, env: SupportEnvironment
    ) -> tuple[list[PlanStep], list[Check]]:
        checks, _needs_admin = preflight(procedure, list(procedure.steps), env, tools())
        return describe(procedure, list(procedure.steps)), checks

    service.attach(inspect, installer_rows)

    def plan_steps(params: Params, _env: SupportEnvironment) -> list[PlanStep]:
        run = service.run(params["run"]) if params.get("run") else None
        procedure = (
            service.procedure_of(run)
            if run
            else service.get(params["procedure"], int(params.get("version") or 0) or None)
        )
        return describe(procedure, service.pending_steps(procedure, run))

    def run_procedure(params: Params, ctx: ToolContext) -> ToolResult:
        if params.get("run"):
            run = service.run(params["run"])
        else:
            procedure = service.get(params["procedure"], int(params.get("version") or 0) or None)
            run = service.begin(procedure, socket.gethostname())
        run = service.advance(
            run,
            executor,
            ctx,
            retry_failed=params.get("retry_failed") == "yes",
            device=socket.gethostname(),
        )
        return report(service.procedure_of(run), run)

    def mark(params: Params, _ctx: ToolContext) -> ToolResult:
        run = service.mark(
            params["run"],
            params["step"],
            params["state"] == "ok",
            params.get("note"),
            device=socket.gethostname(),
        )
        return report(service.procedure_of(run), run)

    return [
        SupportTool(
            tool(
                "procedure.discover",
                "Procesos de instalación",
                "Buscar instaladores",
                "Recorre la carpeta de instaladores (o una subcarpeta) y propone un paso por "
                "instalador: tecnología, argumentos silenciosos documentados, transformaciones MST "
                "y Office Deployment Tool con su XML. No ejecuta nada.",
                Risk.READ,
                params=[
                    text(
                        "folder",
                        "Subcarpeta de HoneySupport-datos\\instaladores (vacío: toda)",
                        pattern=r"[^:*?\"<>|]{0,200}",
                    ),
                ],
            ),
            lambda p, _e: [
                step(
                    "Recorrer "
                    + (f"instaladores\\{p['folder']}" if p.get("folder") else "instaladores")
                    + " y leer la cabecera de cada instalador"
                )
            ],
            discover,
        ),
        SupportTool(
            tool(
                "procedure.package",
                "Procesos de instalación",
                "Revisar un paquete de instalación",
                "Lista lo que trae un .zip o .7z de la carpeta de instaladores, sin extraerlo ni "
                "ejecutarlo: si se puede extraer con seguridad, qué instalador ejecutaría y el paso "
                "listo para el proceso.",
                Risk.READ,
                params=[
                    text(
                        "file",
                        "Paquete dentro de HoneySupport-datos\\instaladores",
                        required=True,
                        pattern=r"[^:*?\"<>|]{1,200}\.(zip|7z|ZIP|7Z)",
                    ),
                ],
            ),
            lambda p, _e: [step(f"Leer el índice de {p['file']} y calcular su SHA-256")],
            inspect_package,
        ),
        SupportTool(
            tool(
                "procedure.run",
                "Procesos de instalación",
                "Ejecutar proceso",
                "Ejecuta los pasos automáticos de un proceso hasta el primer paso manual; se puede continuar después.",
                Risk.CHANGE,
                params=[
                    text("procedure", "Proceso", pattern=r"[a-z0-9][a-z0-9-]{1,62}"),
                    number("version", "Versión (0 = la última)", default=0),
                    text("run", "Ejecución a continuar", pattern=r"[0-9a-f]{16}"),
                    choice("retry_failed", "Reintentar fallidos", [("", "No"), ("yes", "Sí")]),
                ],
                hidden=True,
                stoppable=True,
            ),
            plan_steps,
            run_procedure,
            review=review_run,
            warnings=lambda _p, _e: [
                "Los instaladores se ejecutan con los argumentos del proceso: revíselos en el plan."
            ],
        ),
        SupportTool(
            tool(
                "procedure.mark",
                "Procesos de instalación",
                "Marcar paso",
                "Marca un paso como hecho u omitido.",
                Risk.READ,
                params=[
                    text("run", "Ejecución", required=True, pattern=r"[0-9a-f]{16}"),
                    text("step", "Paso", required=True, pattern=r"[a-z0-9-]{1,40}"),
                    choice("state", "Estado", [("ok", "Hecho"), ("skip", "Omitido")]),
                    text("note", "Nota"),
                ],
                hidden=True,
            ),
            lambda p, _e: [step(f"Marcar el paso {p['step']}")],
            mark,
        ),
    ]
