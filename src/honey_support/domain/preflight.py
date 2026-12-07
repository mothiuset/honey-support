"""Comprobaciones previas de un proceso de instalación (PF-003): reglas puras, sin E/S.

Leer la arquitectura de un ejecutable de su cabecera PE y decidir si este equipo lo puede
ejecutar. Nada se ejecuta para averiguarlo.
"""

from __future__ import annotations

import struct

# IMAGE_FILE_HEADER.Machine
_MACHINES = {0x014C: "x86", 0x8664: "x64", 0xAA64: "arm64", 0x01C4: "arm"}
ARCH_LABELS = {"x86": "32 bits (x86)", "x64": "64 bits (x64)", "arm64": "ARM64", "arm": "ARM"}


def pe_machine(header: bytes) -> str | None:
    """La arquitectura de un `.exe` a partir de sus primeros bytes (al menos 4 KB), o None."""
    if len(header) < 0x40 or header[:2] != b"MZ":
        return None
    offset = struct.unpack_from("<I", header, 0x3C)[0]
    if offset + 6 > len(header) or header[offset : offset + 4] != b"PE\x00\x00":
        return None
    return _MACHINES.get(struct.unpack_from("<H", header, offset + 4)[0], "desconocida")


def runs_on(installer: str, machine: str) -> bool | None:
    """Si un ejecutable de `installer` corre en un Windows de `machine`; None si no se sabe.

    x86 corre en todos; x64 en x64 y en ARM64 (Windows 11 lo emula); ARM64 solo en ARM64.
    """
    if installer == "x86":
        return True
    if installer == "x64":
        return machine in ("x64", "arm64")
    if installer == "arm64":
        return machine == "arm64"
    if installer == "arm":
        return False
    return None


def normalized_machine(processor_architecture: str, wow64: str | None = None) -> str:
    """De PROCESSOR_ARCHITECTURE (y PROCESSOR_ARCHITEW6432 en un proceso de 32 bits)."""
    value = (wow64 or processor_architecture or "").upper()
    return {"AMD64": "x64", "X86": "x86", "ARM64": "arm64", "IA64": "x64"}.get(value, value.lower())
