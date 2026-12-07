"""Paquetes de instalación comprimidos (`.zip`, `.7z`): reglas puras, sin abrir archivos.

Un paquete se inventaría antes de extraer nada. Cada entrada debe quedar dentro de la carpeta de
preparación (ni absoluta, ni `..`, ni flujos alternativos `:`, ni nombres de dispositivo, ni
vínculos), el total y la proporción de compresión tienen límite (una bomba de compresión llenaría
el disco), y el instalador que se ejecuta lo elige el técnico: con varios candidatos no se adivina.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

PACKAGE_SUFFIXES = (".zip", ".7z")
INSTALLER_SUFFIXES = (".exe", ".msi")
# Se listan para que el técnico los vea; ejecutarlos exige un intérprete explícito (PF-008).
SCRIPT_SUFFIXES = (".cmd", ".bat", ".ps1")

_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(\..*)?$", re.IGNORECASE)
_CONTROL = re.compile(r"[\x00-\x1f<>\"|?*]")
_DRIVE = re.compile(r"^[a-zA-Z]:")
MAX_PATH_INSIDE = 200  # la carpeta de preparación suma lo suyo; MAX_PATH es 260


@dataclass(frozen=True)
class PackageLimits:
    max_entries: int = 20_000
    max_total_bytes: int = 8 * 1024**3
    # Proporción expandido/comprimido sospechosa, solo para entradas grandes.
    max_ratio: float = 200.0
    ratio_from_bytes: int = 50 * 1024**2


@dataclass(frozen=True)
class PackageEntry:
    name: str  # tal como viene en el paquete, con `/`
    size: int  # expandido
    compressed: int | None = None  # None si el formato no lo dice
    is_dir: bool = False
    is_link: bool = False
    encrypted: bool = False


@dataclass
class PackageReview:
    entries: int = 0
    total_bytes: int = 0
    problems: list[tuple[str, str]] = field(default_factory=list)  # (entrada, motivo)
    installers: list[str] = field(default_factory=list)
    scripts: list[str] = field(default_factory=list)

    @property
    def safe(self) -> bool:
        return not self.problems


def normalized(name: str) -> str:
    return name.replace("\\", "/")


def unsafe_reason(name: str) -> str | None:
    """Por qué esta ruta no puede extraerse dentro de la carpeta de preparación, o None."""
    path = normalized(name)
    if not path.strip("/"):
        return "Nombre vacío"
    if path.startswith("/") or _DRIVE.match(path):
        return "Ruta absoluta: escribiría fuera de la carpeta de preparación"
    if len(path) > MAX_PATH_INSIDE:
        return "Ruta demasiado larga"
    for part in path.rstrip("/").split("/"):
        if part in ("", ".", ".."):
            return "Contiene «..» o partes vacías: escribiría fuera de la carpeta de preparación"
        if ":" in part:
            return "Contiene «:» (flujo alternativo o unidad)"
        if _CONTROL.search(part):
            return "Contiene caracteres que Windows no admite"
        if part != part.rstrip(" ."):
            return "Termina en espacio o punto"
        if _RESERVED.match(part):
            return f"«{part}» es un nombre reservado de Windows"
    return None


def is_installer(name: str) -> bool:
    return normalized(name).lower().endswith(INSTALLER_SUFFIXES)


def is_script(name: str) -> bool:
    return normalized(name).lower().endswith(SCRIPT_SUFFIXES)


def review(entries: list[PackageEntry], limits: PackageLimits | None = None) -> PackageReview:
    limits = limits or PackageLimits()
    result = PackageReview(entries=len(entries))
    seen: set[str] = set()
    if len(entries) > limits.max_entries:
        result.problems.append(("", f"Tiene más de {limits.max_entries} entradas"))
    for entry in entries:
        name = normalized(entry.name)
        reason = unsafe_reason(name)
        if reason:
            result.problems.append((name, reason))
            continue
        if entry.is_link:
            result.problems.append((name, "Es un vínculo: podría apuntar fuera del paquete"))
            continue
        if entry.encrypted:
            result.problems.append((name, "Está cifrado: no se puede comprobar su contenido"))
            continue
        key = name.rstrip("/").casefold()
        if key in seen:
            result.problems.append((name, "Aparece dos veces (Windows no distingue mayúsculas)"))
            continue
        seen.add(key)
        if entry.is_dir:
            continue
        result.total_bytes += max(entry.size, 0)
        if (
            entry.compressed
            and entry.size >= limits.ratio_from_bytes
            and entry.size / entry.compressed > limits.max_ratio
        ):
            result.problems.append(
                (name, "Se expande de forma anómala (posible bomba de compresión)")
            )
        if is_installer(name):
            result.installers.append(name)
        elif is_script(name):
            result.scripts.append(name)
    if result.total_bytes > limits.max_total_bytes:
        result.problems.append(
            ("", f"Expandido ocupa más de {limits.max_total_bytes // 1024**3} GB")
        )
    return result


class EntryChoiceError(ValueError):
    """El instalador pedido no está, no es ejecutable o hay que elegirlo entre varios."""


def choose_entry(found: PackageReview, wanted: str | None) -> str:
    """El instalador a ejecutar: el indicado, o el único candidato. Nunca adivina entre varios."""
    if wanted:
        target = normalized(wanted).strip("/").casefold()
        for name in found.installers:
            if name.casefold() == target:
                return name
        if any(s.casefold() == target for s in found.scripts):
            raise EntryChoiceError(
                f"«{wanted}» es un script: se ejecuta con un paso «command» y su intérprete"
            )
        raise EntryChoiceError(f"El paquete no trae «{wanted}» como instalador .exe o .msi")
    if len(found.installers) == 1:
        return found.installers[0]
    if not found.installers:
        raise EntryChoiceError("El paquete no trae ningún instalador .exe o .msi")
    listed = ", ".join(found.installers[:6])
    raise EntryChoiceError(
        f"El paquete trae {len(found.installers)} instaladores ({listed}): indique cuál en «entry»"
    )
