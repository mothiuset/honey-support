"""Restricciones de Windows Update: catálogo, interpretación y origen, sin E/S.

Solo diagnóstico (propuesta de Windows Update, entrega 1). Las directivas se leen y se explican;
Honey Support nunca las escribe (AGENTS.md, `test_policy.py`). Para cada valor se distingue «no
configurada» (no existe) de «deshabilitada» (existe con 0), y su origen se afirma solo con
evidencia: el `Registry.pol` de una GPO de dominio aplicada, el de la directiva local o la
configuración MDM. Un valor que ninguna fuente explica es residual u de origen desconocido.
"""

from __future__ import annotations

import struct
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

MACHINE_KEY = r"Software\Policies\Microsoft\Windows\WindowsUpdate"
AU_KEY = MACHINE_KEY + r"\AU"
USER_KEY = r"Software\Microsoft\Windows\CurrentVersion\Policies\WindowsUpdate"

POL_HEADER = b"PReg\x01\x00\x00\x00"


class Area(StrEnum):
    ACCESS = "access"  # lo que el usuario puede hacer en Configuración
    AUTOMATIC = "automatic"
    SOURCE = "source"  # de dónde vienen
    DRIVERS = "drivers"
    DEFERRAL = "deferral"
    PAUSE = "pause"
    TARGET = "target"


AREA_LABELS = {
    Area.ACCESS: "Acceso del usuario",
    Area.AUTOMATIC: "Actualización automática",
    Area.SOURCE: "Origen de las actualizaciones",
    Area.DRIVERS: "Controladores",
    Area.DEFERRAL: "Aplazamientos",
    Area.PAUSE: "Pausa",
    Area.TARGET: "Versión objetivo",
}


class Origin(StrEnum):
    DOMAIN = "domain"
    LOCAL = "local"
    MDM = "mdm"
    UNKNOWN = "unknown"


ORIGIN_LABELS = {
    Origin.DOMAIN: "GPO de dominio",
    Origin.LOCAL: "Directiva local",
    Origin.MDM: "MDM (Intune u otro)",
    Origin.UNKNOWN: "Desconocido o residual",
}

# Qué hacer según el origen: Honey Support no cambia ninguna.
ORIGIN_GUIDANCE = {
    Origin.DOMAIN: "Lo cambia quien administra esa GPO en la consola de administración de "
    "directivas de grupo (GPMC), acotando la excepción a este equipo.",
    Origin.LOCAL: "Se cambia en el editor de directivas de grupo local (gpedit.msc) de este "
    "equipo, si la institución lo permite.",
    Origin.MDM: "Se cambia en la consola de MDM (por ejemplo Intune) del perfil asignado.",
    Origin.UNKNOWN: "Ninguna directiva aplicada lo explica: puede ser un resto de una directiva "
    "anterior. Confirme con el administrador antes de cambiar nada.",
}


@dataclass(frozen=True)
class PolicyDef:
    key: str
    name: str
    area: Area
    label: str
    # Qué significa el valor, o None si con ese valor no restringe nada.
    meaning: Callable[[object, Mapping[str, object]], str | None]
    # Impide buscar o instalar (no solo cambia cuándo o desde dónde).
    blocks: bool = False


def _enabled(text: str) -> Callable[[object, Mapping[str, object]], str | None]:
    return lambda value, _all: text if value == 1 else None


def _days(text: str, days_name: str) -> Callable[[object, Mapping[str, object]], str | None]:
    def meaning(value: object, values: Mapping[str, object]) -> str | None:
        if value != 1:
            return None
        days = values.get(days_name)
        return f"{text} {days} días" if isinstance(days, int) else text

    return meaning


def _source(kind: str) -> Callable[[object, Mapping[str, object]], str | None]:
    def meaning(value: object, _values: Mapping[str, object]) -> str | None:
        if value == 1:
            return f"Las actualizaciones de {kind} vienen del servidor de la empresa (WSUS)"
        if value == 0:
            return f"Las actualizaciones de {kind} vienen de Windows Update"
        return None

    return meaning


def _au_options(value: object, _values: Mapping[str, object]) -> str | None:
    return {
        2: "Avisa antes de descargar e instalar",
        3: "Descarga sola y avisa para instalar",
        4: "Descarga e instala sola según la programación",
        5: "El administrador local elige cómo",
        7: "Descarga sola, avisa para instalar y para reiniciar",
    }.get(value if isinstance(value, int) else -1)


def _wsus(value: object, values: Mapping[str, object]) -> str | None:
    if value != 1:
        return None
    server = values.get("WUServer")
    return f"Usa el servidor de la empresa {server}" if server else "Usa un servidor WSUS"


def _pause(kind: str) -> Callable[[object, Mapping[str, object]], str | None]:
    def meaning(value: object, _values: Mapping[str, object]) -> str | None:
        return f"Actualizaciones de {kind} en pausa desde {value}" if value else None

    return meaning


def _target(value: object, values: Mapping[str, object]) -> str | None:
    if value != 1:
        return None
    version = values.get("TargetReleaseVersionInfo")
    product = values.get("ProductVersion")
    named = " ".join(str(v) for v in (product, version) if v)
    return f"Se queda en {named}" if named else "Fija una versión de Windows"


CATALOG: tuple[PolicyDef, ...] = (
    PolicyDef(
        MACHINE_KEY,
        "SetDisableUXWUAccess",
        Area.ACCESS,
        "Quitar el acceso a todas las funciones de Windows Update",
        _enabled("El usuario no puede buscar ni instalar desde Configuración"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "DisableWindowsUpdateAccess",
        Area.ACCESS,
        "Quitar el acceso a Windows Update (heredada)",
        _enabled("Windows Update no se puede usar desde este equipo"),
        blocks=True,
    ),
    PolicyDef(
        USER_KEY,
        "DisableWindowsUpdateAccess",
        Area.ACCESS,
        "Quitar el acceso a Windows Update (del usuario)",
        _enabled("Este usuario no puede usar Windows Update"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "SetDisablePauseUXAccess",
        Area.ACCESS,
        "Quitar el acceso a «Pausar actualizaciones»",
        _enabled("El usuario no puede pausar las actualizaciones"),
    ),
    PolicyDef(
        AU_KEY,
        "NoAutoUpdate",
        Area.AUTOMATIC,
        "Configurar actualizaciones automáticas: deshabilitada",
        _enabled("Windows no busca ni instala por su cuenta (la búsqueda manual sigue posible)"),
    ),
    PolicyDef(AU_KEY, "AUOptions", Area.AUTOMATIC, "Modo de actualización automática", _au_options),
    PolicyDef(
        MACHINE_KEY,
        "DoNotConnectToWindowsUpdateInternetLocations",
        Area.SOURCE,
        "No conectarse a ubicaciones de Windows Update en internet",
        _enabled("No se conecta a Microsoft: solo al servidor de la empresa"),
        blocks=True,
    ),
    PolicyDef(
        AU_KEY, "UseWUServer", Area.SOURCE, "Servidor de actualizaciones de la empresa", _wsus
    ),
    PolicyDef(
        MACHINE_KEY,
        "DisableDualScan",
        Area.SOURCE,
        "No permitir que los aplazamientos busquen en Windows Update (heredada)",
        _enabled("Solo busca en el servidor de la empresa; su efecto depende de la versión"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "SetPolicyDrivenUpdateSourceForFeatureUpdates",
        Area.SOURCE,
        "Origen de las actualizaciones de características",
        _source("características"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "SetPolicyDrivenUpdateSourceForQualityUpdates",
        Area.SOURCE,
        "Origen de las actualizaciones de calidad",
        _source("calidad"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "SetPolicyDrivenUpdateSourceForDriverUpdates",
        Area.SOURCE,
        "Origen de los controladores",
        _source("controladores"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "SetPolicyDrivenUpdateSourceForOtherUpdates",
        Area.SOURCE,
        "Origen de otras actualizaciones",
        _source("otros productos"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "ExcludeWUDriversInQualityUpdate",
        Area.DRIVERS,
        "No incluir controladores con las actualizaciones de Windows",
        _enabled("Los controladores no llegan por Windows Update"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "DeferFeatureUpdates",
        Area.DEFERRAL,
        "Aplazar actualizaciones de características",
        _days(
            "Las actualizaciones de características se aplazan", "DeferFeatureUpdatesPeriodInDays"
        ),
    ),
    PolicyDef(
        MACHINE_KEY,
        "DeferQualityUpdates",
        Area.DEFERRAL,
        "Aplazar actualizaciones de calidad",
        _days("Las actualizaciones de calidad se aplazan", "DeferQualityUpdatesPeriodInDays"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "PauseFeatureUpdatesStartTime",
        Area.PAUSE,
        "Pausar actualizaciones de características",
        _pause("características"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "PauseQualityUpdatesStartTime",
        Area.PAUSE,
        "Pausar actualizaciones de calidad",
        _pause("calidad"),
    ),
    PolicyDef(
        MACHINE_KEY,
        "TargetReleaseVersion",
        Area.TARGET,
        "Seleccionar la versión de destino",
        _target,
    ),
)

# Nombres de Policy CSP (MDM) que corresponden a una directiva del catálogo.
MDM_NAMES: dict[str, str] = {
    "SetDisableUXWUAccess": "SetDisableUXWUAccess",
    "SetDisablePauseUXAccess": "SetDisablePauseUXAccess",
    "AllowAutoUpdate": "NoAutoUpdate",
    "DoNotConnectToWindowsUpdateInternetLocations": "DoNotConnectToWindowsUpdateInternetLocations",
    "UpdateServiceUrl": "UseWUServer",
    "DisableDualScan": "DisableDualScan",
    "SetPolicyDrivenUpdateSourceForFeatureUpdates": "SetPolicyDrivenUpdateSourceForFeatureUpdates",
    "SetPolicyDrivenUpdateSourceForQualityUpdates": "SetPolicyDrivenUpdateSourceForQualityUpdates",
    "SetPolicyDrivenUpdateSourceForDriverUpdates": "SetPolicyDrivenUpdateSourceForDriverUpdates",
    "SetPolicyDrivenUpdateSourceForOtherUpdates": "SetPolicyDrivenUpdateSourceForOtherUpdates",
    "ExcludeWUDriversInQualityUpdate": "ExcludeWUDriversInQualityUpdate",
    "DeferFeatureUpdatesPeriodInDays": "DeferFeatureUpdates",
    "DeferQualityUpdatesPeriodInDays": "DeferQualityUpdates",
    "PauseFeatureUpdatesStartTime": "PauseFeatureUpdatesStartTime",
    "PauseQualityUpdatesStartTime": "PauseQualityUpdatesStartTime",
    "TargetReleaseVersion": "TargetReleaseVersion",
}


# --- Registry.pol ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PolEntry:
    key: str
    name: str
    type: int
    data: bytes


class PolFormatError(ValueError):
    pass


def parse_pol(raw: bytes) -> list[PolEntry]:
    """`[clave;valor;tipo;tamaño;datos]` en UTF-16LE tras la cabecera `PReg` versión 1."""
    if not raw.startswith(POL_HEADER):
        raise PolFormatError("Cabecera distinta de PReg versión 1")
    entries: list[PolEntry] = []
    view = memoryview(raw)
    position = len(POL_HEADER)
    bracket, semicolon, close = "[".encode("utf-16-le"), ";".encode("utf-16-le"), b"]\x00"

    def text_until_semicolon(start: int) -> tuple[str, int]:
        end = start
        while end + 1 < len(raw):
            if raw[end : end + 2] == b"\x00\x00":
                break
            end += 2
        if raw[end + 2 : end + 4] != semicolon:
            raise PolFormatError("Entrada sin «;» después del texto")
        return raw[start:end].decode("utf-16-le"), end + 4

    while position < len(raw):
        if raw[position : position + 2] != bracket:
            raise PolFormatError(f"Se esperaba «[» en {position}")
        key, position = text_until_semicolon(position + 2)
        name, position = text_until_semicolon(position)
        if position + 12 > len(raw):
            raise PolFormatError("Entrada cortada")
        kind, size = (
            struct.unpack_from("<I", view, position)[0],
            struct.unpack_from("<I", view, position + 6)[0],
        )
        position += 12  # tipo (4) ; (2) tamaño (4) ; (2)
        data = bytes(raw[position : position + size])
        if len(data) != size:
            raise PolFormatError("Datos cortados")
        position += size
        if raw[position : position + 2] != close:
            raise PolFormatError("Entrada sin «]»")
        position += 2
        entries.append(PolEntry(key, name, kind, data))
    return entries


@dataclass(frozen=True)
class PolicySource:
    origin: Origin
    name: str | None  # nombre de la GPO
    detail: str | None  # vínculo (OU) u otra referencia
    values: frozenset[tuple[str, str]]  # (clave, valor) en minúsculas

    @classmethod
    def from_pol(
        cls, origin: Origin, entries: Iterable[PolEntry], name: str | None, detail: str | None
    ) -> PolicySource:
        return cls(
            origin,
            name,
            detail,
            frozenset(
                (e.key.casefold(), e.name.casefold())
                for e in entries
                if not e.name.startswith("**")  # **del.X, **delvals: borran, no configuran
            ),
        )


# --- Interpretación ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Restriction:
    key: str
    name: str
    area: Area
    label: str
    value: object
    meaning: str
    blocks: bool
    origin: Origin
    source: str | None  # nombre de la GPO o perfil
    link: str | None

    @property
    def scope(self) -> str:
        return "Usuario" if self.key == USER_KEY else "Equipo"


def restrictions(
    machine: Mapping[str, object],
    au: Mapping[str, object],
    user: Mapping[str, object],
    sources: Iterable[PolicySource],
    mdm: Mapping[str, object] | None = None,
) -> list[Restriction]:
    """Las directivas configuradas que cambian algo, con su origen cuando hay evidencia."""
    every = list(sources)
    mdm = mdm or {}
    mdm_configured = {MDM_NAMES[n] for n in mdm if n in MDM_NAMES}
    by_key = {MACHINE_KEY: machine, AU_KEY: au, USER_KEY: user}
    context = {**machine, **au}
    found = []
    for item in CATALOG:
        values = by_key[item.key]
        if item.name not in values:
            continue  # no configurada: no es lo mismo que un 0
        value = values[item.name]
        meaning = item.meaning(value, context if item.key != USER_KEY else values)
        if meaning is None:
            continue
        origin, source, link = _origin_of(item, every, mdm_configured)
        found.append(
            Restriction(
                item.key,
                item.name,
                item.area,
                item.label,
                value,
                meaning,
                item.blocks,
                origin,
                source,
                link,
            )
        )
    return found


def _origin_of(
    item: PolicyDef, sources: list[PolicySource], mdm: set[str]
) -> tuple[Origin, str | None, str | None]:
    wanted = (item.key.casefold(), item.name.casefold())
    # La última GPO de dominio aplicada que lo configura gana (orden de aplicación).
    domain = [s for s in sources if s.origin is Origin.DOMAIN and wanted in s.values]
    if domain:
        return Origin.DOMAIN, domain[-1].name, domain[-1].detail
    if any(s.origin is Origin.LOCAL and wanted in s.values for s in sources):
        return Origin.LOCAL, None, None
    if item.name in mdm:
        return Origin.MDM, None, None
    return Origin.UNKNOWN, None, None


def access_restricted(found: Iterable[Restriction]) -> bool:
    return any(r.area is Area.ACCESS and r.name != "SetDisablePauseUXAccess" for r in found)


def automatic_disabled(found: Iterable[Restriction]) -> bool:
    return any(r.name == "NoAutoUpdate" for r in found)


# --- Directiva local: escritura acotada (entrega 3) ----------------------------------------------
#
# Excepción aprobada: solo valores de este catálogo, en el ámbito equipo, en la directiva LOCAL.
# Nunca dominio ni MDM, nunca otra clave de directivas. Estas funciones son puras: arman el
# Registry.pol y el gpt.ini nuevos; escribirlos es cosa del adaptador (wupolicy_write.py).

REG_DWORD = 4
REGISTRY_CSE = "{35378EAC-683F-11D2-A89A-00C04FBBCFA2}"
REGISTRY_TOOL = "{D02B1F72-3407-48AE-BA88-E8213C6761F1}"
WRITABLE_KEYS = (MACHINE_KEY, AU_KEY)
# Valores que no son un número o que exigen otros a la vez (servidor, fechas, versión objetivo):
# se pueden quitar, no fijar.
_REMOVE_ONLY = {
    "UseWUServer",
    "PauseFeatureUpdatesStartTime",
    "PauseQualityUpdatesStartTime",
    "TargetReleaseVersion",
}


def editable(key: str, name: str) -> PolicyDef | None:
    """La definición si esta directiva se puede editar localmente; None si no es del catálogo
    o no es del ámbito equipo."""
    if key not in WRITABLE_KEYS:
        return None
    return next((d for d in CATALOG if d.key == key and d.name == name), None)


def settable(definition: PolicyDef) -> bool:
    return definition.name not in _REMOVE_ONLY


def find_machine_policy(name: str) -> PolicyDef | None:
    return next((d for d in CATALOG if d.name == name and d.key in WRITABLE_KEYS), None)


def _same(entry: PolEntry, key: str, name: str) -> bool:
    target = name.casefold()
    return entry.key.casefold() == key.casefold() and entry.name.casefold() in (
        target,
        f"**del.{target}",
    )


def entry_of(entries: Iterable[PolEntry], key: str, name: str) -> PolEntry | None:
    return next((e for e in entries if _same(e, key, name)), None)


def dword_entry(key: str, name: str, value: int) -> PolEntry:
    if not 0 <= value <= 0xFFFFFFFF:
        raise ValueError("El valor debe ser un número entre 0 y 4294967295")
    return PolEntry(key, name, REG_DWORD, struct.pack("<I", value))


def with_entry(
    entries: Iterable[PolEntry], key: str, name: str, replacement: PolEntry | None
) -> list[PolEntry]:
    """Las mismas entradas, con la de esa clave y valor reemplazada (o quitada si es None);
    el resto, en su orden y sin tocar."""
    result: list[PolEntry] = []
    placed = False
    for entry in entries:
        if _same(entry, key, name):
            if replacement is not None and not placed:
                result.append(replacement)
                placed = True
            continue
        result.append(entry)
    if replacement is not None and not placed:
        result.append(replacement)
    return result


def serialize_pol(entries: Iterable[PolEntry]) -> bytes:
    """El formato que lee `parse_pol`: cabecera PReg y, por entrada,
    `[clave, nulo, «;», valor, nulo, «;», tipo, «;», tamaño, «;», datos]`."""
    out = bytearray(POL_HEADER)
    semicolon = ";".encode("utf-16-le")
    for entry in entries:
        out += "[".encode("utf-16-le")
        out += (entry.key + "\0").encode("utf-16-le") + semicolon
        out += (entry.name + "\0").encode("utf-16-le") + semicolon
        out += struct.pack("<I", entry.type) + semicolon
        out += struct.pack("<I", len(entry.data)) + semicolon
        out += entry.data
        out += "]".encode("utf-16-le")
    return bytes(out)


def bump_gpt(text: str | None) -> str:
    """`gpt.ini` con la versión de equipo +1 (16 bits bajos) y la extensión de Registro
    declarada, para que Windows vuelva a aplicar la directiva local. Lo demás se conserva."""
    lines = (text or "[General]\r\n").splitlines()
    if not any(line.strip().casefold() == "[general]" for line in lines):
        lines.insert(0, "[General]")
    version_at = next(
        (
            i
            for i, line in enumerate(lines)
            if line.split("=", 1)[0].strip().casefold() == "version"
        ),
        None,
    )
    current = 0
    if version_at is not None:
        try:
            current = int(lines[version_at].split("=", 1)[1].strip())
        except (IndexError, ValueError):
            current = 0
    user, machine = current >> 16, current & 0xFFFF
    bumped = (user << 16) | ((machine + 1) & 0xFFFF or 1)
    if version_at is None:
        lines.append(f"Version={bumped}")
    else:
        lines[version_at] = f"Version={bumped}"
    pair = f"[{REGISTRY_CSE}{REGISTRY_TOOL}]"
    names_at = next(
        (
            i
            for i, line in enumerate(lines)
            if line.split("=", 1)[0].strip().casefold() == "gpcmachineextensionnames"
        ),
        None,
    )
    if names_at is None:
        general = next(i for i, line in enumerate(lines) if line.strip().casefold() == "[general]")
        lines.insert(general + 1, f"gPCMachineExtensionNames={pair}")
    elif REGISTRY_CSE.casefold() not in lines[names_at].casefold():
        name, value = lines[names_at].split("=", 1)
        lines[names_at] = f"{name}={pair}{value.strip()}"
    return "\r\n".join(lines) + "\r\n"


def gpt_version(text: str | None) -> int:
    for line in (text or "").splitlines():
        name, _, value = line.partition("=")
        if name.strip().casefold() == "version":
            try:
                return int(value.strip())
            except ValueError:
                return 0
    return 0
