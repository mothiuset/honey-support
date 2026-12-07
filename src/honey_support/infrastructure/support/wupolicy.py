"""Lee las restricciones de Windows Update y de dónde vienen. Solo lectura.

- Valores efectivos: `HKLM\\Software\\Policies\\...\\WindowsUpdate` (y `AU`) y la clave de
  directivas del usuario de la sesión (también desde un proceso elevado de otra cuenta).
- Origen: el `Registry.pol` de la directiva local y el de cada GPO de dominio aplicada (la copia
  que Windows guarda en `%ProgramData%\\Microsoft\\Group Policy\\History`, con su nombre y su
  vínculo leídos del historial de la extensión de Registro), y la configuración MDM de
  `PolicyManager\\current\\device\\Update`.

Una lectura denegada o un archivo ilegible deja el origen como desconocido: nunca se afirma que no
hay restricciones por no haber podido leer.
"""

from __future__ import annotations

import logging
import os
import winreg
from dataclasses import dataclass, field
from pathlib import Path

from honey_support.application.support.ports import UserSession
from honey_support.domain.update_policies import (
    AU_KEY,
    MACHINE_KEY,
    USER_KEY,
    Origin,
    PolFormatError,
    PolicySource,
    Restriction,
    parse_pol,
    restrictions,
)
from honey_support.infrastructure.windows.session import user_registry_key

from .tools.registry import split

log = logging.getLogger(__name__)

# Extensión del lado del cliente «Registro»: su historial lista las GPO que aplicaron valores.
_REGISTRY_CSE = "{35378EAC-683F-11D2-A89A-00C04FBBCFA2}"
_HISTORY = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Group Policy\History" + "\\" + _REGISTRY_CSE
_MDM = r"SOFTWARE\Microsoft\PolicyManager\current\device\Update"


@dataclass
class PolicyReading:
    restrictions: list[Restriction] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)  # fuentes que no se pudieron leer
    sources: int = 0


def _values(hive: int, sub: str) -> dict[str, object]:
    found: dict[str, object] = {}
    try:
        with winreg.OpenKey(hive, sub, 0, winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as key:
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


def _user_values(session: UserSession | None) -> dict[str, object]:
    hive, sub, _short = split(user_registry_key("HKCU\\" + USER_KEY, session))
    return _values(hive, sub)


def _pol(path: Path) -> list | None:  # type: ignore[type-arg]
    try:
        return parse_pol(path.read_bytes())
    except FileNotFoundError:
        return []
    except (OSError, PolFormatError) as error:
        log.info("Registry.pol ilegible (%s): %s", path, type(error).__name__)
        return None


def _applied_gpos() -> list[tuple[str, str, str]]:
    """(GUID, nombre visible, vínculo) de las GPO cuya parte de Registro se aplicó al equipo."""
    found = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _HISTORY) as root:
            for index in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, index)) as key:
                        values = {}
                        for name in ("GPOName", "DisplayName", "Link"):
                            try:
                                values[name] = str(winreg.QueryValueEx(key, name)[0])
                            except OSError:
                                values[name] = ""
                        found.append((values["GPOName"], values["DisplayName"], values["Link"]))
                except OSError:
                    continue
    except OSError:
        pass
    return found


def sources() -> tuple[list[PolicySource], list[str]]:
    collected: list[PolicySource] = []
    unreadable: list[str] = []
    root = os.environ.get("SYSTEMROOT") or r"C:\Windows"
    local = _pol(Path(root) / "System32" / "GroupPolicy" / "Machine" / "Registry.pol")
    if local is None:
        unreadable.append("Registry.pol de la directiva local")
    else:
        collected.append(PolicySource.from_pol(Origin.LOCAL, local, None, None))
    data = Path(os.environ.get("PROGRAMDATA") or r"C:\ProgramData")
    for guid, name, link in _applied_gpos():
        if not guid.startswith("{") or link.casefold() == "local":
            continue  # la local ya se leyó arriba
        entries = _pol(
            data / "Microsoft" / "Group Policy" / "History" / guid / "Machine" / "Registry.pol"
        )
        if entries is None:
            unreadable.append(f"GPO «{name or guid}»")
            continue
        collected.append(PolicySource.from_pol(Origin.DOMAIN, entries, name or guid, link or None))
    return collected, unreadable


def read(session: UserSession | None) -> PolicyReading:
    machine = _values(winreg.HKEY_LOCAL_MACHINE, MACHINE_KEY)
    au = _values(winreg.HKEY_LOCAL_MACHINE, AU_KEY)
    user = _user_values(session)
    mdm = {
        name: value
        for name, value in _values(winreg.HKEY_LOCAL_MACHINE, _MDM).items()
        if not name.endswith(("_ProviderSet", "_WinningProvider", "_LastWrite"))
    }
    found_sources, unreadable = sources()
    return PolicyReading(
        restrictions=restrictions(machine, au, user, found_sources, mdm),
        unreadable=unreadable,
        sources=len(found_sources),
    )
