"""Editar la directiva LOCAL de Windows Update (entrega 3, excepción aprobada en AGENTS.md).

Lo único que escribe directivas en todo Honey Support, y solo esto:

- valores del catálogo cerrado de `domain/update_policies.py`, en el ámbito equipo;
- en la directiva local (`System32\\GroupPolicy\\Machine\\Registry.pol`, su `gpt.ini` y el valor
  efectivo bajo `HKLM\\Software\\Policies\\Microsoft\\Windows\\WindowsUpdate`);
- solo si ninguna GPO de dominio ni MDM lo gobierna y el origen se pudo leer completo.

Antes de escribir: respaldo de `Registry.pol`, `gpt.ini` y del valor del Registro, y un registro
del cambio con el estado anterior exacto. Justo antes de escribir se relee `Registry.pol`: si
cambió desde la revisión, no se escribe. Revertir restaura el estado anterior (incluido «no
configurada») solo si nadie cambió esa directiva después.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import shutil
import winreg
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from honey_support.application.support.ports import SupportEnvironment, ToolContext
from honey_support.domain.update_policies import (
    REG_DWORD,
    WRITABLE_KEYS,
    Origin,
    PolEntry,
    PolFormatError,
    bump_gpt,
    dword_entry,
    editable,
    entry_of,
    find_machine_policy,
    parse_pol,
    serialize_pol,
    settable,
    with_entry,
)

from . import wupolicy
from .runner import tool_path

log = logging.getLogger(__name__)

GPUPDATE = tool_path("gpupdate.exe")
CHANGES_FOLDER = "directiva-windows-update"


class PolicyEditRefused(ValueError):
    """Esta directiva no se edita aquí (dominio, MDM, origen ilegible, fuera del catálogo)."""


class PolicyChanged(RuntimeError):
    """Alguien cambió la directiva entre la revisión y la escritura, o después del cambio."""


class Registry(Protocol):
    def get(self, key: str, name: str) -> tuple[int, object] | None: ...

    def set_dword(self, key: str, name: str, value: int) -> None: ...

    def delete(self, key: str, name: str) -> None: ...


def _guard(key: str) -> None:
    """La única barrera: fuera de las claves de Windows Update, nada se escribe."""
    if key not in WRITABLE_KEYS:
        raise PolicyEditRefused(f"Clave fuera de Windows Update: {key}")


class WindowsRegistry:
    """Valores efectivos de la directiva en HKLM (vista de 64 bits)."""

    _VIEW = winreg.KEY_WOW64_64KEY

    def get(self, key: str, name: str) -> tuple[int, object] | None:
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_READ | self._VIEW
            ) as handle:
                value, kind = winreg.QueryValueEx(handle, name)
                return kind, value
        except OSError:
            return None

    def set_dword(self, key: str, name: str, value: int) -> None:
        _guard(key)
        with winreg.CreateKeyEx(
            winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_SET_VALUE | self._VIEW
        ) as handle:
            winreg.SetValueEx(handle, name, 0, winreg.REG_DWORD, value)

    def delete(self, key: str, name: str) -> None:
        _guard(key)
        try:
            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, key, 0, winreg.KEY_SET_VALUE | self._VIEW
            ) as handle:
                winreg.DeleteValue(handle, name)
        except FileNotFoundError:
            return


@dataclass
class LocalPolicy:
    """Dónde vive la directiva local. Las pruebas usan una carpeta temporal y un Registro falso."""

    pol: Path
    gpt: Path
    registry: Registry
    # Origen de cada directiva y lo que no se pudo leer; por omisión, lo que lee wupolicy.
    reading: Callable[[SupportEnvironment], wupolicy.PolicyReading] | None = None
    domain_values: Callable[[], tuple[set[tuple[str, str]], list[str]]] | None = None


def windows_local_policy() -> LocalPolicy:
    root = Path(os.environ.get("SYSTEMROOT") or r"C:\Windows") / "System32" / "GroupPolicy"
    return LocalPolicy(root / "Machine" / "Registry.pol", root / "gpt.ini", WindowsRegistry())


# Las herramientas piden aquí el destino; las pruebas lo reemplazan por uno en una carpeta temporal.
local_policy: Callable[[], LocalPolicy] = windows_local_policy


def _domain_values() -> tuple[set[tuple[str, str]], list[str]]:
    found, unreadable = wupolicy.sources()
    configured = {
        pair for source in found if source.origin is not Origin.LOCAL for pair in source.values
    }
    return configured, unreadable


def _read_pol(path: Path) -> tuple[list[PolEntry], str]:
    """Entradas y huella del Registry.pol local; uno ausente es una directiva local vacía."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return [], "ausente"
    return parse_pol(raw), hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class Proposal:
    key: str
    name: str
    label: str
    value: int | None  # None = no configurada
    before: PolEntry | None
    pol_hash: str


def propose(target: LocalPolicy, env: SupportEnvironment, name: str, value: int | None) -> Proposal:
    """Qué se cambiaría, o PolicyEditRefused con el motivo. No escribe nada."""
    definition = find_machine_policy(name)
    if definition is None or editable(definition.key, definition.name) is None:
        raise PolicyEditRefused(f"«{name}» no es una directiva de Windows Update del equipo")
    if value is not None and not settable(definition):
        raise PolicyEditRefused(
            f"«{definition.label}» se puede quitar aquí, no fijar: exige otros valores a la vez"
        )
    reading = (target.reading or (lambda e: wupolicy.read(e.user)))(env)
    if reading.unreadable:
        raise PolicyEditRefused(
            "No se pudo leer el origen completo (" + ", ".join(reading.unreadable) + "): sin "
            "saber si la gobierna el dominio, no se cambia"
        )
    for item in reading.restrictions:
        if item.name == definition.name and item.key == definition.key:
            if item.origin is Origin.DOMAIN:
                raise PolicyEditRefused(
                    f"La aplica la GPO de dominio «{item.source}»: se pide al administrador"
                )
            if item.origin is Origin.MDM:
                raise PolicyEditRefused("La aplica MDM (Intune): se cambia en su consola")
            if item.origin is Origin.UNKNOWN:
                raise PolicyEditRefused(
                    "No se sabe de dónde viene (desconocido o residual): no se cambia a ciegas"
                )
    configured, unreadable = (target.domain_values or _domain_values)()
    if unreadable:
        raise PolicyEditRefused("No se pudo leer " + ", ".join(unreadable))
    if (definition.key.casefold(), definition.name.casefold()) in configured:
        raise PolicyEditRefused("Una GPO de dominio también la configura: se pide al administrador")
    try:
        entries, pol_hash = _read_pol(target.pol)
    except (OSError, PolFormatError) as error:
        raise PolicyEditRefused(f"El Registry.pol local no se puede leer: {error}") from error
    if value is not None:
        dword_entry(definition.key, definition.name, value)  # valida el rango
    return Proposal(
        definition.key,
        definition.name,
        definition.label,
        value,
        entry_of(entries, definition.key, definition.name),
        pol_hash,
    )


def _entry_json(entry: PolEntry | None) -> dict[str, Any] | None:
    if entry is None:
        return None
    return {"key": entry.key, "name": entry.name, "type": entry.type, "data": entry.data.hex()}


def _entry_from(data: dict[str, Any] | None) -> PolEntry | None:
    if data is None:
        return None
    return PolEntry(data["key"], data["name"], int(data["type"]), bytes.fromhex(data["data"]))


def _registry_json(value: tuple[int, object] | None) -> list[object] | None:
    return None if value is None else [value[0], value[1]]


def _backup(target: LocalPolicy, ctx: ToolContext, stamp: str) -> list[str]:
    saved = []
    for source, name in ((target.pol, "Registry.pol"), (target.gpt, "gpt.ini")):
        if source.is_file():
            copy = ctx.backup_path(f"{stamp}-{name}")
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, copy)
            if copy.read_bytes() != source.read_bytes():
                raise OSError(f"El respaldo de {name} no coincide con el original")
            saved.append(str(copy))
    return saved


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".honey-tmp")
    temporary.write_bytes(data)
    temporary.replace(path)


def _apply(target: LocalPolicy, key: str, name: str, entry: PolEntry | None) -> None:
    """Escribe la entrada (o la quita) en Registry.pol, el valor efectivo y la versión."""
    _guard(key)
    entries, _hash = _read_pol(target.pol)
    _write_atomic(target.pol, serialize_pol(with_entry(entries, key, name, entry)))
    if entry is None:
        target.registry.delete(key, name)
    elif entry.type == REG_DWORD:
        target.registry.set_dword(key, name, int.from_bytes(entry.data[:4], "little"))
    else:
        raise PolicyEditRefused("Solo se restauran valores numéricos (DWORD)")
    gpt = target.gpt.read_text(encoding="utf-8", errors="replace") if target.gpt.is_file() else None
    _write_atomic(target.gpt, bump_gpt(gpt).encode("utf-8"))


def _changes_folder(env: SupportEnvironment) -> Path:
    return env.data_root / "respaldos" / CHANGES_FOLDER


def change_record(env: SupportEnvironment, change_id: str) -> dict[str, Any]:
    if not change_id.isalnum():
        raise ValueError("Identificador de cambio no válido")
    path = _changes_folder(env) / f"{change_id}.json"
    try:
        return dict(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError as error:
        raise ValueError("No está el registro de ese cambio") from error


def apply_change(target: LocalPolicy, ctx: ToolContext, proposal: Proposal) -> dict[str, Any]:
    """Respaldo, relectura, escritura y registro del cambio. Devuelve el registro."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    backups = _backup(target, ctx, stamp)
    registry_before = target.registry.get(proposal.key, proposal.name)
    _entries, current = _read_pol(target.pol)
    if current != proposal.pol_hash:
        raise PolicyChanged("La directiva local cambió desde la revisión: no se escribió nada")
    after = (
        None if proposal.value is None else dword_entry(proposal.key, proposal.name, proposal.value)
    )
    change_id = secrets.token_hex(8)
    record = {
        "id": change_id,
        "at": stamp,
        "key": proposal.key,
        "name": proposal.name,
        "label": proposal.label,
        "before": {
            "pol": _entry_json(proposal.before),
            "registry": _registry_json(registry_before),
        },
        "after": {"pol": _entry_json(after)},
        "backups": backups,
    }
    folder = _changes_folder(ctx.env)
    folder.mkdir(parents=True, exist_ok=True)
    # El registro va antes que la escritura: si algo falla a mitad, sigue habiendo cómo volver.
    (folder / f"{change_id}.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    _apply(target, proposal.key, proposal.name, after)
    return record


def revert_change(target: LocalPolicy, ctx: ToolContext, record: dict[str, Any]) -> None:
    """Vuelve al estado anterior exacto, solo si la directiva sigue como la dejó el cambio."""
    key, name = str(record["key"]), str(record["name"])
    _guard(key)
    entries, _hash = _read_pol(target.pol)
    if entry_of(entries, key, name) != _entry_from(record["after"]["pol"]):
        raise PolicyChanged(
            "La directiva cambió después de este cambio: no se revierte para no pisar a otro"
        )
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    _backup(target, ctx, f"{stamp}-antes-de-revertir")
    before = _entry_from(record["before"]["pol"])
    _apply(target, key, name, before)
    registry = record["before"]["registry"]
    if before is None and registry is not None and int(registry[0]) == REG_DWORD:
        # Había un valor en el Registro sin entrada en la directiva local: se deja como estaba.
        target.registry.set_dword(key, name, int(registry[1]))


def refresh(ctx: ToolContext) -> bool:
    """Que Windows vuelva a aplicar la directiva de equipo ahora."""
    output = ctx.command([GPUPDATE, "/target:computer", "/force"], timeout_s=180)
    return output.exit_code == 0
