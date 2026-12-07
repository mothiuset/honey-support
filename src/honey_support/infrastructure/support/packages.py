"""Preparar un paquete autorizado (`.zip`, `.7z`) de `HoneySupport-datos\\instaladores`.

1. Se inventaría sin extraer ni ejecutar nada (`zipfile`; para `.7z`, `tar.exe` de System32,
   que trae libarchive) y se revisa con las reglas de `domain/packages.py`.
2. Se comprueba el SHA-256 del paquete si el proceso lo fija, y el espacio libre.
3. Se extrae a `HoneySupport-datos\\preparacion\\<nombre>-<huella>`: ZIP miembro a miembro, sin
   `extractall`, sin escribir más de lo declarado y sin salir de la carpeta; 7Z con `tar.exe`, que
   también rechaza rutas absolutas y `..`, y después se recorre lo extraído.
4. Si el antivirus o el control de aplicaciones quita o bloquea un ejecutable, se detiene y lo
   dice: no se reintenta por otra vía ni se toca ningún control (AGENTS.md).
5. Se verifica la firma Authenticode del instalador elegido.

El paquete original nunca se modifica. La carpeta de preparación es de Honey Support: se reutiliza
si ya está completa (reanudar no extrae de nuevo) y se borra cuando la instalación termina bien;
si falla, queda como evidencia.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import stat
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from honey_support.application.ports import CancelToken, SignatureResult
from honey_support.application.support.ports import ToolContext
from honey_support.application.support.procedures import StepBlocked
from honey_support.domain.packages import (
    PACKAGE_SUFFIXES,
    PackageEntry,
    PackageLimits,
    PackageReview,
    choose_entry,
    normalized,
    review,
)

from .runner import tool_path

TAR = tool_path("tar.exe")
STAGING = "preparacion"
_MARKER = ".honey-support-preparado"
_CHUNK = 1024 * 1024
_SPACE_MARGIN = 256 * 1024 * 1024
_FILE_ATTRIBUTE_REPARSE_POINT = 0x400

# Códigos de Windows al abrir o lanzar un ejecutable que un control de seguridad retiene.
SECURITY_ERRORS = {
    225: "el antivirus lo detectó y lo bloqueó",  # ERROR_VIRUS_INFECTED
    226: "el antivirus lo detectó y lo eliminó",  # ERROR_VIRUS_DELETED
    1260: "una directiva de restricción de software lo bloquea",  # ACCESS_DISABLED_BY_POLICY
    786: "una directiva de restricción de software lo bloquea",
    4551: "el control de aplicaciones de Windows (WDAC) lo bloquea",
    4556: "el control de aplicaciones de Windows lo bloquea",
}


class SecurityBlocked(StepBlocked):
    """Un control de seguridad quitó o bloqueó el instalador. No se reintenta para sortearlo."""


class PackageError(ValueError):
    """El paquete no se puede usar tal como está; el mensaje dice por qué y qué hacer."""


def is_package(path: Path) -> bool:
    return path.suffix.lower() in PACKAGE_SUFFIXES


def security_reason(error: OSError) -> str | None:
    return SECURITY_ERRORS.get(getattr(error, "winerror", None) or 0)


def blocked_message(name: str, reason: str) -> str:
    return (
        f"Windows no deja usar «{name}»: {reason}. Honey Support se detuvo y no lo reintentará "
        "por otra vía. Confirme con el responsable de seguridad que el paquete está autorizado; "
        "la excepción se gestiona en la consola del antivirus o de directivas, no aquí."
    )


def sha256_of(path: Path, cancel: CancelToken | None = None) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(_CHUNK):
            if cancel is not None:
                cancel.raise_if_cancelled()
            digest.update(chunk)
    return digest.hexdigest()


def origin(path: Path) -> str | None:
    """«Internet» si Windows marcó el paquete como descargado (Zone.Identifier), si no None."""
    try:
        text = Path(f"{path}:Zone.Identifier").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in text.splitlines():
        if line.strip().lower().startswith("zoneid="):
            zone = line.split("=", 1)[1].strip()
            return {"3": "Internet", "4": "sitio no confiable", "2": "sitio de confianza"}.get(
                zone, f"zona {zone}"
            )
    return None


# --- Inventario ------------------------------------------------------------------------------


def _zip_entries(path: Path) -> list[PackageEntry]:
    try:
        with zipfile.ZipFile(path) as archive:
            return [
                PackageEntry(
                    name=info.filename,
                    size=info.file_size,
                    compressed=info.compress_size,
                    is_dir=info.is_dir(),
                    is_link=stat.S_ISLNK(info.external_attr >> 16),
                    encrypted=bool(info.flag_bits & 0x1),
                )
                for info in archive.infolist()
            ]
    except (zipfile.BadZipFile, EOFError, ValueError) as error:
        raise PackageError(f"El .zip está dañado o incompleto: {error}") from error


def parse_tar_listing(text: str) -> list[PackageEntry]:
    """`tar -tvf`: modo, enlaces, dueño, grupo, tamaño, fecha (3 campos) y nombre."""
    entries = []
    for line in text.splitlines():
        parts = line.split(None, 8)
        if len(parts) < 9 or not parts[4].isdigit():
            continue
        mode, name = parts[0], parts[8]
        if mode.startswith("l") and " -> " in name:
            name = name.split(" -> ", 1)[0]
        if mode.startswith("h") and " link to " in name:
            name = name.split(" link to ", 1)[0]
        entries.append(
            PackageEntry(
                name=name,
                size=int(parts[4]),
                is_dir=mode.startswith("d"),
                is_link=mode[:1] in ("l", "h"),
            )
        )
    return entries


def entries_of(ctx: ToolContext, path: Path) -> list[PackageEntry]:
    if path.suffix.lower() == ".zip":
        return _zip_entries(path)
    output = ctx.command([TAR, "-tvf", str(path)], timeout_s=300, quiet=True)
    if output.exit_code != 0:
        raise PackageError(
            "Este Windows no pudo leer el .7z (dañado, cifrado o formato no admitido por "
            f"tar.exe): {(output.text or '').strip()[:200]}. Use un .zip si persiste."
        )
    return parse_tar_listing(output.text or "")


# --- Preparación -----------------------------------------------------------------------------


@dataclass
class Prepared:
    folder: Path
    entry: Path
    digest: str
    review: PackageReview
    signature: SignatureResult | None
    origin: str | None
    reused: bool


def staging_folder(data_root: Path, package: Path, digest: str) -> Path:
    stem = "".join(c if c.isalnum() or c in "-_." else "_" for c in package.stem)[:40]
    return data_root / STAGING / f"{stem}-{digest[:12]}"


def _inside(base: Path, target: Path) -> bool:
    return base == target or base in target.parents


def _extract_zip(package: Path, folder: Path, cancel: CancelToken) -> None:
    base = folder.resolve()
    with zipfile.ZipFile(package) as archive:
        for info in archive.infolist():
            cancel.raise_if_cancelled()
            target = (base / normalized(info.filename)).resolve()
            if not _inside(base, target):
                raise PackageError(f"«{info.filename}» quedaría fuera de la carpeta")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            written = 0
            with archive.open(info) as source, target.open("xb") as sink:
                while chunk := source.read(_CHUNK):
                    written += len(chunk)
                    if written > info.file_size:
                        raise PackageError(f"«{info.filename}» ocupa más de lo que declara")
                    sink.write(chunk)
                    cancel.raise_if_cancelled()


def _walk_extracted(folder: Path, limit: int) -> int:
    """Lo que tar.exe dejó: todo dentro, sin vínculos ni puntos de análisis, dentro del límite."""
    total = 0
    base = folder.resolve()
    for current, dirs, files in os.walk(folder):
        for name in [*dirs, *files]:
            path = Path(current, name)
            info = path.lstat()
            if getattr(info, "st_file_attributes", 0) & _FILE_ATTRIBUTE_REPARSE_POINT:
                raise PackageError(f"«{name}» es un vínculo dentro del paquete")
            if not _inside(base, path.resolve()):
                raise PackageError(f"«{name}» quedó fuera de la carpeta")
            if name in files:
                total += info.st_size
        if total > limit:
            raise PackageError("Lo extraído supera el tamaño permitido")
    return total


def _check_present(folder: Path, names: list[str]) -> None:
    """Un ejecutable que desaparece o no se deja abrir al extraerlo lo retuvo la seguridad."""
    for name in names:
        path = folder / normalized(name)
        try:
            with path.open("rb") as handle:
                handle.read(2)
        except FileNotFoundError as error:
            raise SecurityBlocked(
                blocked_message(name, "desapareció después de extraerlo (cuarentena del antivirus)")
            ) from error
        except OSError as error:
            reason = security_reason(error)
            if reason:
                raise SecurityBlocked(blocked_message(name, reason)) from error
            raise


def prepare(
    ctx: ToolContext,
    package: Path,
    wanted: str | None,
    *,
    expected_sha256: str | None = None,
    signature: str = "required",
    limits: PackageLimits | None = None,
    check_signature: Callable[[str], SignatureResult] | None = None,
) -> Prepared:
    """Deja el instalador listo para ejecutar. `signature`: required (por omisión) u optional."""
    limits = limits or PackageLimits()
    if not package.is_file():
        raise PackageError(f"No está el paquete {package.name}")
    ctx.info(f"Revisando el paquete {package.name}")
    digest = sha256_of(package, ctx.cancel)
    if expected_sha256 and digest.lower() != expected_sha256.strip().lower():
        raise PackageError(
            "El SHA-256 del paquete no coincide con el del proceso: no es el paquete autorizado "
            "o está dañado"
        )
    found = review(entries_of(ctx, package), limits)
    if not found.safe:
        listed = "; ".join(f"{n or 'paquete'}: {r}" for n, r in found.problems[:5])
        raise PackageError(f"El paquete no se extrae: {listed}")
    entry = choose_entry(found, wanted)

    folder = staging_folder(ctx.env.data_root, package, digest)
    marker = folder / _MARKER
    reused = marker.is_file() and marker.read_text(encoding="utf-8").strip() == digest
    if not reused:
        if folder.exists():
            shutil.rmtree(folder)  # una preparación a medias, nuestra
        folder.parent.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(folder.parent).free
        needed = int(found.total_bytes * 1.1) + _SPACE_MARGIN
        if free < needed:
            raise PackageError(
                f"Falta espacio para extraer: hacen falta {needed // 1024**2} MB "
                f"y hay {free // 1024**2} MB libres"
            )
        folder.mkdir()
        ctx.info(f"Extrayendo {found.entries} entradas en {folder}")
        if package.suffix.lower() == ".zip":
            _extract_zip(package, folder, ctx.cancel)
        else:
            output = ctx.command([TAR, "-xf", str(package), "-C", str(folder)], timeout_s=3600)
            if output.exit_code != 0:
                raise PackageError(f"tar.exe no pudo extraer el .7z (código {output.exit_code})")
            _walk_extracted(folder, limits.max_total_bytes)
        _check_present(folder, found.installers)
        marker.write_text(digest, encoding="utf-8")
    else:
        ctx.info(f"El paquete ya estaba preparado en {folder}")
        _check_present(folder, [entry])

    path = folder / normalized(entry)
    result = _signature(path, check_signature)
    _require(entry, result, signature)
    return Prepared(folder, path, digest, found, result, origin(package), reused)


def _signature(
    path: Path, check: Callable[[str], SignatureResult] | None
) -> SignatureResult | None:
    if check is None:
        from honey_support.infrastructure.windows.wintrust import check_signature

        check = check_signature
    try:
        return check(str(path))
    except OSError:
        return None


def _require(entry: str, result: SignatureResult | None, policy: str) -> None:
    status = result.status if result else "unknown_error"
    if status == "hash_mismatch":
        raise PackageError(f"La firma de «{entry}» no corresponde a su contenido: fue alterado")
    if policy != "optional" and status != "valid":
        meaning = {
            "not_signed": "no está firmado",
            "not_trusted": "su firma no es de confianza en este equipo",
        }.get(status, "no se pudo comprobar su firma")
        raise PackageError(
            f"«{entry}» {meaning}. Si el paquete está autorizado sin firma, ponga "
            "«signature»: «optional» en el paso."
        )


def describe(prepared: Prepared) -> str:
    signer = prepared.signature.signer if prepared.signature else None
    status = prepared.signature.status if prepared.signature else "sin comprobar"
    parts = [
        f"SHA-256 {prepared.digest[:16]}…",
        f"firma {'válida' if status == 'valid' else status}" + (f" ({signer})" if signer else ""),
    ]
    if prepared.origin:
        parts.append(f"descargado de {prepared.origin}")
    return ", ".join(parts)


def discard(prepared: Prepared) -> None:
    """Borra la preparación propia después de una instalación correcta."""
    with contextlib.suppress(OSError):
        shutil.rmtree(prepared.folder)
