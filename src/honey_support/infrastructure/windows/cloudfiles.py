"""OneDrive y Archivos a petición (Cloud Files), en solo lectura.

- Raíces de sincronización registradas en Windows (SyncRootManager) y cuentas del cliente.
- Estado del filtro del sistema de archivos `CldFlt`, sin el que no existen los archivos a petición.
- Cliente: ruta, versión y si está en marcha en la sesión.
- Directivas de OneDrive (equipo y usuario), solo para leerlas e interpretarlas.
- Recorrido acotado de una carpeta sincronizada que **nunca descarga nada**: el hilo que recorre
  pide a Windows que le muestre los marcadores tal cual (`PHCM_EXPOSE_PLACEHOLDERS`), no entra en
  carpetas que todavía están en la nube y no abre archivos. Cuenta lo que impide sincronizar.

Correos e identificadores de inquilino no se devuelven: la cuenta se nombra por su tipo.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
import time
import winreg
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from honey_support.application.support.ports import UserSession
from honey_support.domain.shell import (
    FILE_LIMIT_BYTES,
    PolicyValue,
    SyncScan,
    name_problem,
    path_too_long,
)
from honey_support.infrastructure.windows.session import current_user_sid

_VIEW = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
SYNC_ROOTS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\SyncRootManager"
CLDFLT = r"SYSTEM\CurrentControlSet\Services\CldFlt"
_POLICIES = r"SOFTWARE\Policies\Microsoft\OneDrive"
_ACCOUNTS = r"Software\Microsoft\OneDrive\Accounts"
_CLIENT = r"Software\Microsoft\OneDrive"

# Atributos de archivo que Windows da sin abrir el archivo (datos de FindFirstFile).
_DIRECTORY = 0x10
_REPARSE = 0x400
_OFFLINE = 0x1000
_RECALL_ON_OPEN = 0x40000
_PINNED = 0x80000
_UNPINNED = 0x100000
_RECALL_ON_DATA_ACCESS = 0x400000
_CLOUD_TAG_MASK = 0xFFFF0FFF
_CLOUD_TAG = 0x9000001A
_PHCM_EXPOSE_PLACEHOLDERS = 2
_CF_PLACEHOLDER = 0x1
_CF_IN_SYNC = 0x8
_CF_PARTIAL = 0x10
_CF_PARTIALLY_ON_DISK = 0x20
_INVALID_STATE = 0xFFFFFFFF


# --- Raíces y cuentas -----------------------------------------------------------------------------


@dataclass(frozen=True)
class SyncRoot:
    provider: str  # OneDrive, Google Drive, Dropbox…
    kind: str  # «Personal», «Empresa» o lo que el proveedor diga
    path: str | None
    own_user: bool  # pertenece al usuario de la sesión


@dataclass(frozen=True)
class Account:
    key: str  # «Personal», «Business1»…
    kind: str  # «Personal» o «Empresa»
    folder: str | None
    exists: bool


def _user_hive(session: UserSession | None) -> tuple[int, str]:
    if session is None or current_user_sid() == session.sid:
        return winreg.HKEY_CURRENT_USER, ""
    return winreg.HKEY_USERS, session.sid + "\\"


def _subkeys(hive: int, path: str) -> list[str]:
    found = []
    try:
        with winreg.OpenKey(hive, path, 0, _VIEW) as key:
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


def _values(hive: int, path: str) -> dict[str, object]:
    found: dict[str, object] = {}
    try:
        with winreg.OpenKey(hive, path, 0, _VIEW) as key:
            index = 0
            while True:
                try:
                    name, value, _kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                found[name] = value
                index += 1
    except OSError:
        pass
    return found


def sync_roots(session: UserSession | None) -> list[SyncRoot]:
    """`Proveedor!SID!Cuenta|…`: solo se devuelve proveedor, tipo y carpeta (no la cuenta)."""
    sid = session.sid if session else current_user_sid()
    roots = []
    for name in _subkeys(winreg.HKEY_LOCAL_MACHINE, SYNC_ROOTS):
        parts = name.split("!")
        provider = parts[0] if parts else name
        own = len(parts) > 1 and sid is not None and parts[1].upper() == sid.upper()
        kind = parts[2].split("|")[0] if len(parts) > 2 else ""
        path = None
        values = _values(winreg.HKEY_LOCAL_MACHINE, f"{SYNC_ROOTS}\\{name}\\UserSyncRoots")
        if sid is not None:
            for value_name, value in values.items():
                if value_name.upper() == sid.upper() and isinstance(value, str):
                    path = value
        roots.append(
            SyncRoot(provider, "Empresa" if kind.startswith("Business") else kind, path, own)
        )
    return roots


def accounts(session: UserSession | None) -> list[Account]:
    hive, prefix = _user_hive(session)
    found = []
    for key in _subkeys(hive, prefix + _ACCOUNTS):
        values = _values(hive, f"{prefix}{_ACCOUNTS}\\{key}")
        folder = values.get("UserFolder")
        if not isinstance(folder, str) or not folder:
            continue  # cuenta registrada pero nunca configurada en este equipo
        kind = "Personal" if key.lower() == "personal" else "Empresa"
        found.append(Account(key, kind, folder, Path(folder).is_dir()))
    return found


# --- Cliente y filtro -----------------------------------------------------------------------------


@dataclass(frozen=True)
class Client:
    path: str | None
    version: str | None
    per_machine: bool


def client(session: UserSession | None) -> Client:
    """Dónde está OneDrive.exe: lo que el propio cliente registró y, si no, las dos ubicaciones
    de instalación conocidas (por usuario y para todo el equipo)."""
    hive, prefix = _user_hive(session)
    values = _values(hive, prefix + _CLIENT)
    version = values.get("Version")
    candidates = []
    trigger = values.get("OneDriveTrigger")
    if isinstance(trigger, str) and trigger:
        candidates.append(trigger)
    local = session.local_appdata if session else os.environ.get("LOCALAPPDATA", "")
    if local:
        candidates.append(str(Path(local) / "Microsoft" / "OneDrive" / "OneDrive.exe"))
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(variable)
        if base:
            candidates.append(str(Path(base) / "Microsoft OneDrive" / "OneDrive.exe"))
    for candidate in candidates:
        if Path(candidate).is_file():
            machine = "program files" in candidate.lower()
            return Client(candidate, str(version) if version else None, machine)
    return Client(None, str(version) if version else None, False)


@dataclass(frozen=True)
class FilterState:
    installed: bool
    start: int | None  # 0 arranque, 1 sistema, 2 automático, 3 manual, 4 deshabilitado


def cloud_filter() -> FilterState:
    values = _values(winreg.HKEY_LOCAL_MACHINE, CLDFLT)
    start = values.get("Start")
    return FilterState(bool(values), start if isinstance(start, int) else None)


def policies(session: UserSession | None) -> list[PolicyValue]:
    """Directivas de OneDrive con valor numérico (solo lectura: las define la empresa)."""
    found = []
    hive, prefix = _user_hive(session)
    for scope, root, path in (
        ("equipo", winreg.HKEY_LOCAL_MACHINE, _POLICIES),
        ("usuario", hive, prefix + _POLICIES),
    ):
        for name, value in _values(root, path).items():
            if isinstance(value, int):
                found.append(PolicyValue(name, scope, value))
    return found


# --- Recorrido sin descargar ----------------------------------------------------------------------

_ntdll = ctypes.WinDLL("ntdll")
_cldapi: ctypes.WinDLL | None
try:
    _cldapi = ctypes.WinDLL("cldapi")
    _cldapi.CfGetPlaceholderStateFromAttributeTag.argtypes = (ctypes.c_ulong, ctypes.c_ulong)
    _cldapi.CfGetPlaceholderStateFromAttributeTag.restype = ctypes.c_ulong
except (OSError, AttributeError):  # Windows sin Cloud Files (anterior a 1709)
    _cldapi = None


@contextlib.contextmanager
def exposed_placeholders() -> Iterator[None]:
    """Este hilo ve los marcadores de la nube como son (atributos y etiqueta) en lugar del
    disfraz por compatibilidad. Se restaura al salir; otros hilos no cambian."""
    setter = getattr(_ntdll, "RtlSetThreadPlaceholderCompatibilityMode", None)
    if setter is None:
        yield
        return
    setter.argtypes = (ctypes.c_char,)
    setter.restype = ctypes.c_char
    previous = setter(ctypes.c_char(_PHCM_EXPOSE_PLACEHOLDERS))
    try:
        yield
    finally:
        setter(previous)


def placeholder_state(attributes: int, tag: int) -> int | None:
    if _cldapi is None:
        return None
    state = int(_cldapi.CfGetPlaceholderStateFromAttributeTag(attributes, tag))
    return None if state == _INVALID_STATE else state


def file_state(path: str) -> int | None:
    """Estado de un archivo para la prueba de subida (IN_SYNC cuando OneDrive lo terminó)."""
    with exposed_placeholders():
        try:
            info = Path(path).lstat()
        except OSError:
            return None
    return placeholder_state(info.st_file_attributes, getattr(info, "st_reparse_tag", 0))


def in_sync(state: int | None) -> bool:
    return state is not None and bool(state & _CF_IN_SYNC)


def _is_cloud_tag(tag: int) -> bool:
    return (tag & _CLOUD_TAG_MASK) == _CLOUD_TAG


_OFFICE_LOCK = re.compile(r"^~\$")


def scan(
    root: str,
    *,
    budget_s: float = 20.0,
    max_entries: int = 400_000,
    cancelled: Callable[[], bool] = lambda: False,
    match: str | None = None,
) -> SyncScan:
    """Recorre la carpeta sincronizada sin abrir ni descargar nada. Se detiene al agotar el tiempo
    o las entradas: el resultado dice si quedó completo."""
    result = SyncScan()
    base = Path(root)
    needle = match.casefold() if match else None
    started = time.monotonic()
    stack = [base]
    with exposed_placeholders():
        while stack:
            if cancelled() or time.monotonic() - started > budget_s or result.items >= max_entries:
                result.complete = False
                break
            folder = stack.pop()
            try:
                entries = list(os.scandir(folder))
            except OSError:
                result.add_problem(_relative(base, folder), "No se pudo leer la carpeta")
                continue
            for entry in entries:
                try:
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                attributes = info.st_file_attributes
                tag = getattr(info, "st_reparse_tag", 0)
                relative = _relative(base, Path(entry.path))
                if needle and needle in entry.name.casefold():
                    result.matches += 1
                problem = name_problem(entry.name)
                if problem:
                    result.add_problem(relative, problem)
                if path_too_long(relative):
                    result.long_paths += 1
                    result.add_problem(relative, "La ruta supera 400 caracteres")
                if attributes & _DIRECTORY:
                    result.folders += 1
                    if attributes & _REPARSE and not _is_cloud_tag(tag):
                        result.other_links += 1  # unión o vínculo: OneDrive no lo sigue
                        result.add_problem(relative, "Es un vínculo o una unión: no se sincroniza")
                    elif attributes & _RECALL_ON_OPEN:
                        result.folders_not_downloaded += 1  # entrar la descargaría
                    else:
                        stack.append(Path(entry.path))
                    continue
                result.files += 1
                if attributes & (_RECALL_ON_DATA_ACCESS | _OFFLINE):
                    result.online_only += 1
                else:
                    result.local_bytes += info.st_size
                if attributes & _PINNED and not attributes & _UNPINNED:
                    result.pinned += 1
                if info.st_size > FILE_LIMIT_BYTES:
                    result.large_files += 1
                    result.add_problem(relative, "Supera 250 GB, el máximo de OneDrive")
                if _OFFICE_LOCK.match(entry.name):
                    result.open_documents += 1
    result.seconds = time.monotonic() - started
    return result


def _relative(base: Path, path: Path) -> str:
    try:
        return str(path.relative_to(base))
    except ValueError:
        return str(path)
