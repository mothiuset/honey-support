"""Perfiles de instalador (PF-008): qué tecnología es un instalador y cómo se instala en silencio.

Reglas puras sobre bytes ya leídos: nada se ejecuta para averiguarlo. La tecnología sale de marcas
que cada fabricante deja en el ejecutable (la sección `.wixburn`, la cadena «Nullsoft», «Inno
Setup», «InstallShield»). Los argumentos son los documentados por cada tecnología y se ofrecen
como sugerencia: el técnico los confirma con la documentación del producto antes de usarlos, porque
cada instalador puede añadir o cambiar los suyos.

Office Deployment Tool se reconoce por `setup.exe` junto a un XML `<Configuration>`; del XML se
muestra qué instala (productos, idiomas, arquitectura, canal y origen) sin cambiar nada.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET  # noqa: S405 - se rechaza DOCTYPE antes de leer
from dataclasses import dataclass, field

# Lo que se lee del comienzo de un .exe para reconocer su tecnología.
SCAN_BYTES = 4 * 1024**2
MAX_XML_BYTES = 256 * 1024


@dataclass(frozen=True)
class Profile:
    id: str
    label: str
    args: str  # argumentos silenciosos documentados
    ok_codes: tuple[int, ...] = (0,)
    note: str = ""


PROFILES: dict[str, Profile] = {
    "msi": Profile(
        "msi",
        "Windows Installer (MSI)",
        "",
        (0, 1641, 3010),
        "Honey Support agrega /qn /norestart y un registro detallado; propiedades como "
        "ALLUSERS=1 o TRANSFORMS=archivo.mst van en argumentos",
    ),
    "burn": Profile(
        "burn",
        "WiX Burn (paquete con varios MSI)",
        "/quiet /norestart",
        (0, 1641, 3010),
    ),
    "nsis": Profile("nsis", "NSIS (Nullsoft)", "/S", (0,), "/S distingue mayúsculas"),
    "inno": Profile(
        "inno",
        "Inno Setup",
        "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP-",
        (0,),
    ),
    "installshield": Profile(
        "installshield",
        "InstallShield",
        '/s /v"/qn /norestart"',
        (0, 3010),
        "Las versiones antiguas piden un archivo de respuesta "
        "(/r para grabarlo, /s /f1 para usarlo)",
    ),
    "odt": Profile(
        "odt",
        "Office Deployment Tool",
        "/configure",
        (0,),
        "Instala lo que dice el XML; respete las licencias y la política de la institución",
    ),
}

_MARKERS = (
    (b".wixburn", "burn"),
    (b"Nullsoft", "nsis"),
    (b"NullsoftInst", "nsis"),
    (b"Inno Setup", "inno"),
    (b"InstallShield", "installshield"),
)


def technology(header: bytes) -> str | None:
    """La tecnología de un `.exe` por sus primeros bytes, o None si no se reconoce."""
    if header[:2] != b"MZ":
        return None
    for marker, tech in _MARKERS:
        if marker in header:
            return tech
    return None


@dataclass
class OfficeConfig:
    products: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    edition: str | None = None  # 32 o 64
    channel: str | None = None
    source: str | None = None  # SourcePath; None = desde Internet (lo descarga ODT)
    removes: bool = False  # el XML desinstala algo (<Remove>)

    def describe(self) -> str:
        parts = [", ".join(self.products) or "sin productos"]
        if self.languages:
            parts.append("idiomas " + ", ".join(self.languages))
        if self.edition:
            parts.append(f"{self.edition} bits")
        if self.channel:
            parts.append(f"canal {self.channel}")
        parts.append(
            f"origen {self.source}" if self.source else "origen Internet (lo descarga ODT)"
        )
        if self.removes:
            parts.append("además desinstala lo indicado en <Remove>")
        return "; ".join(parts)


class OfficeConfigError(ValueError):
    """El XML no es una configuración de Office Deployment Tool que se pueda leer."""


def parse_office_config(data: bytes) -> OfficeConfig:
    if len(data) > MAX_XML_BYTES:
        raise OfficeConfigError("El XML es demasiado grande para una configuración de Office")
    if re.search(rb"<!\s*(DOCTYPE|ENTITY)", data, re.IGNORECASE):
        raise OfficeConfigError("El XML declara entidades: no se lee")
    try:
        root = ET.fromstring(data)  # noqa: S314 - sin DOCTYPE ni entidades (comprobado arriba)
    except ET.ParseError as error:
        raise OfficeConfigError(f"XML mal formado: {error}") from error
    if root.tag != "Configuration":
        raise OfficeConfigError("No es una configuración de Office (falta <Configuration>)")
    config = OfficeConfig(removes=root.find("Remove") is not None)
    for add in root.findall("Add"):
        config.edition = config.edition or add.get("OfficeClientEdition")
        config.channel = config.channel or add.get("Channel")
        config.source = config.source or add.get("SourcePath") or None
        for product in add.findall("Product"):
            if product.get("ID"):
                config.products.append(product.get("ID", ""))
            for language in product.findall("Language"):
                value = language.get("ID")
                if value and value not in config.languages:
                    config.languages.append(value)
    return config


def looks_like_office_config(data: bytes) -> bool:
    return b"<Configuration" in data[:4096]


IF_INSTALLED = ("install", "skip", "update")


def installed_decision(
    policy: str,
    found: list[tuple[str, tuple[int, ...]]],
    minimum: tuple[int, ...],
) -> tuple[bool, str] | None:
    """Si el paso se omite por lo que ya está instalado: (True, motivo) o None para instalar.

    - install: siempre instala (lo de siempre).
    - skip: si ya hay algo con ese nombre, no se instala.
    - update: se omite solo si ya hay una versión igual o mayor que la pedida.
    """
    if policy == "skip" and found:
        return True, "Ya estaba instalado: " + ", ".join(n for n, _ in found[:3])
    if policy == "update" and found:
        good = [n for n, v in found if minimum and v >= minimum]
        if good:
            return True, "Ya tiene la versión pedida o una mayor: " + ", ".join(good[:3])
    return None
