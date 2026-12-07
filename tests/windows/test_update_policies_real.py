"""Restricciones de Windows Update leídas del Windows real. Solo lectura: no se escribe nada."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from honey_support.domain.update_policies import parse_pol
from honey_support.infrastructure.support import wupolicy
from honey_support.infrastructure.windows.session import current_session

pytestmark = pytest.mark.windows_real


def test_local_registry_pol_parses_when_present() -> None:
    path = Path(os.environ["SYSTEMROOT"]) / "System32" / "GroupPolicy" / "Machine" / "Registry.pol"
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        pytest.skip("Este equipo no tiene directiva local de equipo")
    except PermissionError:
        pytest.skip("Sin permiso para leer la directiva local")
    for entry in parse_pol(raw):
        assert entry.key and entry.name


def test_restrictions_and_their_origin_are_read_quickly() -> None:
    started = time.monotonic()
    reading = wupolicy.read(current_session())
    assert time.monotonic() - started < 10
    for item in reading.restrictions:
        assert item.meaning
        assert item.origin.value in ("domain", "local", "mdm", "unknown")
