"""Extensiones del Shell registradas: menús contextuales, superposiciones de iconos, miniaturas,
vista previa, propiedades, copia y elementos del panel de navegación. Solo lectura del Registro.

Cada extensión es un CLSID que apunta a un DLL que el Explorador carga dentro de su proceso: una
que se cuelga o falla arrastra al Explorador entero. Aquí se lista con su DLL, si existe, si es de
Windows y si está bloqueada (la lista «Blocked» que el propio Explorador respeta).
"""

from __future__ import annotations

import os
import re
import winreg
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

from honey_support.application.support.ports import UserSession
from honey_support.infrastructure.windows.session import current_user_sid

_VIEW = winreg.KEY_READ | winreg.KEY_WOW64_64KEY
_CLSID = re.compile(
    r"^\{[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}\}$"
)
_THUMBNAIL = "{E357FCCD-A995-4576-B01F-234630154E96}"
BLOCKED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Shell Extensions\Blocked"

# (tipo, etiqueta, rutas bajo Classes con sus destinos)
_HANDLERS = (
    ("context", "Menú contextual", "ContextMenuHandlers"),
    ("dragdrop", "Arrastrar y soltar", "DragDropHandlers"),
    ("property_sheet", "Hoja de propiedades", "PropertySheetHandlers"),
    ("copy_hook", "Copia de carpetas", "CopyHookHandlers"),
)
_TARGETS = ("*", "AllFilesystemObjects", "Directory", r"Directory\Background", "Folder", "Drive")
_OVERLAYS = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\ShellIconOverlayIdentifiers"
_PREVIEW = r"SOFTWARE\Microsoft\Windows\CurrentVersion\PreviewHandlers"
_PROPERTY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\PropertySystem\PropertyHandlers"
_NAMESPACES = (
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\Desktop\NameSpace",
    r"SOFTWARE\Microsoft\Windows\CurrentVersion\Explorer\MyComputer\NameSpace",
)
KINDS = {
    "context": "Menú contextual",
    "dragdrop": "Arrastrar y soltar",
    "property_sheet": "Hoja de propiedades",
    "copy_hook": "Copia de carpetas",
    "overlay": "Superposición de iconos",
    "thumbnail": "Miniaturas",
    "preview": "Vista previa",
    "property": "Propiedades de archivos",
    "namespace": "Panel de navegación",
}


@dataclass(frozen=True)
class ShellExtension:
    kind: str
    clsid: str
    name: str
    dll: str | None
    scope: str  # «equipo» o «usuario»
    exists: bool
    system: bool  # el DLL está en la carpeta de Windows
    blocked: bool = False
    targets: tuple[str, ...] = ()
    registration: str = ""  # nombre de la entrada (el de la superposición decide su orden)

    @property
    def kind_label(self) -> str:
        return KINDS.get(self.kind, self.kind)


@dataclass
class Inventory:
    extensions: list[ShellExtension] = field(default_factory=list)
    overlays: list[str] = field(default_factory=list)  # nombres de registro, en el orden de Windows
    blocked: dict[str, str] = field(default_factory=dict)  # CLSID → «equipo»/«usuario»
    errors: int = 0


def _user_root(session: UserSession | None) -> tuple[int, str]:
    """HKCU del usuario de la sesión, aunque el proceso sea un administrador distinto."""
    if session is None or current_user_sid() == session.sid:
        return winreg.HKEY_CURRENT_USER, ""
    return winreg.HKEY_USERS, session.sid + "\\"


def _roots(session: UserSession | None) -> list[tuple[int, str, str]]:
    hive, prefix = _user_root(session)
    return [(winreg.HKEY_LOCAL_MACHINE, "", "equipo"), (hive, prefix, "usuario")]


def _subkeys(hive: int, path: str) -> Iterator[str]:
    try:
        with winreg.OpenKey(hive, path, 0, _VIEW) as key:
            index = 0
            while True:
                try:
                    yield winreg.EnumKey(key, index)
                except OSError:
                    return
                index += 1
    except OSError:
        return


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


def _default(hive: int, path: str) -> str | None:
    value = _values(hive, path).get("")
    return str(value) if isinstance(value, str) and value else None


def _clsid_of(entry: str, default: str | None) -> str | None:
    for candidate in (default, entry):
        if candidate and _CLSID.match(candidate.strip()):
            return candidate.strip().upper()
    return None


def _system_root() -> Path:
    return Path(os.environ.get("SYSTEMROOT") or r"C:\Windows").resolve()


def resolve_clsid(clsid: str, session: UserSession | None) -> tuple[str, str | None]:
    """(nombre, DLL) del CLSID; el registro del usuario tiene prioridad, como en HKCR."""
    for hive, prefix, _scope in reversed(_roots(session)):
        base = f"{prefix}Software\\Classes\\CLSID\\{clsid}"
        name = _default(hive, base)
        dll = _default(hive, base + "\\InprocServer32")
        if name or dll:
            expanded = os.path.expandvars(dll.strip().strip('"')) if dll else None
            return name or clsid, expanded
    return clsid, None


def _make(
    kind: str,
    clsid: str,
    scope: str,
    session: UserSession | None,
    targets: tuple[str, ...] = (),
    registration: str = "",
    cache: dict[str, tuple[str, str | None]] | None = None,
) -> ShellExtension:
    resolved = cache.get(clsid) if cache is not None else None
    if resolved is None:
        resolved = resolve_clsid(clsid, session)
        if cache is not None:
            cache[clsid] = resolved
    name, dll = resolved
    exists = bool(dll) and Path(dll).is_file()  # type: ignore[arg-type]
    system = False
    if dll:
        try:
            system = Path(dll).resolve().is_relative_to(_system_root())
        except (OSError, ValueError):
            system = False
    return ShellExtension(
        kind, clsid, name, dll, scope, exists, system, targets=targets, registration=registration
    )


def blocked_extensions(session: UserSession | None) -> dict[str, str]:
    found: dict[str, str] = {}
    for hive, prefix, scope in _roots(session):
        for name in _values(hive, prefix + BLOCKED_KEY):
            if _CLSID.match(name):
                found.setdefault(name.upper(), scope)
    return found


def inventory(
    session: UserSession | None, *, thumbnails: bool = True, limit: int = 4000
) -> Inventory:
    """Todas las extensiones registradas, agrupadas por CLSID y tipo (un menú registrado en `*` y
    en `Directory` es una sola extensión con dos destinos)."""
    found: dict[tuple[str, str], ShellExtension] = {}
    cache: dict[str, tuple[str, str | None]] = {}
    result = Inventory(blocked=blocked_extensions(session))

    def add(extension: ShellExtension) -> None:
        key = (extension.kind, extension.clsid)
        kept = found.get(key)
        if kept is None:
            found[key] = extension
        else:
            targets = tuple(dict.fromkeys((*kept.targets, *extension.targets)))
            found[key] = replace(kept, targets=targets)

    for hive, prefix, scope in _roots(session):
        classes = f"{prefix}Software\\Classes"
        for kind, _label, folder in _HANDLERS:
            for target in _TARGETS:
                path = f"{classes}\\{target}\\shellex\\{folder}"
                for entry in _subkeys(hive, path):
                    clsid = _clsid_of(entry, _default(hive, f"{path}\\{entry}"))
                    if clsid:
                        add(_make(kind, clsid, scope, session, (target,), entry, cache))
        for entry in _subkeys(hive, prefix + _OVERLAYS):
            clsid = _clsid_of(entry, _default(hive, f"{prefix}{_OVERLAYS}\\{entry}"))
            if clsid:
                add(_make("overlay", clsid, scope, session, registration=entry, cache=cache))
                result.overlays.append(entry)
        for name in _values(hive, prefix + _PREVIEW):
            if _CLSID.match(name):
                add(_make("preview", name.upper(), scope, session, cache=cache))
        for extension in _subkeys(hive, prefix + _PROPERTY):
            clsid = _default(hive, f"{prefix}{_PROPERTY}\\{extension}")
            if clsid and _CLSID.match(clsid):
                add(_make("property", clsid.upper(), scope, session, (extension,), cache=cache))
        for namespace in _NAMESPACES:
            for entry in _subkeys(hive, prefix + namespace):
                if _CLSID.match(entry):
                    add(_make("namespace", entry.upper(), scope, session, cache=cache))
        if thumbnails:
            seen = 0
            for extension in _subkeys(hive, classes):
                if not extension.startswith("."):
                    continue
                seen += 1
                if seen > limit:
                    result.errors += 1
                    break
                clsid = _default(hive, f"{classes}\\{extension}\\ShellEx\\{_THUMBNAIL}")
                if clsid and _CLSID.match(clsid):
                    add(
                        _make("thumbnail", clsid.upper(), scope, session, (extension,), cache=cache)
                    )
    blocked = result.blocked
    result.extensions = sorted(
        (replace(e, blocked=e.clsid in blocked) for e in found.values()),
        key=lambda e: (e.system, e.kind, e.name.casefold()),
    )
    result.overlays = sorted(dict.fromkeys(result.overlays), key=str.casefold)
    return result
