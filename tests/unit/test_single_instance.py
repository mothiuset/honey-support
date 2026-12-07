"""Instancia única ante una instancia elevada (simulado: el aviso UAC no se automatiza).

Una instancia que corre como administrador crea el mutex con integridad alta; desde un proceso sin
elevar, CreateMutexW devuelve NULL con acceso denegado. Eso significa «ya hay una», no un fallo.
"""

from __future__ import annotations

import ctypes
from typing import Any

import pytest

from honey_support.infrastructure.windows import instance as module


class _Kernel32:
    def __init__(self, denied: set[str]) -> None:
        self.denied = denied
        self.closed: list[int] = []
        self._next = 100

    def CreateMutexW(self, _attrs: Any, _owner: bool, name: str) -> int:  # noqa: N802
        if any(name.startswith(f"Local\{d}-") for d in self.denied):
            ctypes.set_last_error(5)
            return 0
        ctypes.set_last_error(0)
        self._next += 1
        return self._next

    def CreateEventW(self, *_args: Any) -> int:  # noqa: N802
        self._next += 1
        return self._next

    def CloseHandle(self, handle: int) -> int:  # noqa: N802
        self.closed.append(handle)
        return 1


@pytest.mark.parametrize(("denied", "legacy"), [({"HoneySupport"}, False), ({"HoneyCheck"}, True)])
def test_elevated_instance_counts_as_existing(
    monkeypatch: pytest.MonkeyPatch, denied: set[str], legacy: bool
) -> None:
    fake = _Kernel32(denied)
    monkeypatch.setattr(module, "_kernel32", fake)
    guard = module.SingleInstance()
    assert guard.acquire() is False
    assert guard.existing_is_legacy is legacy
    # Lo que llegó a crear se cierra: no queda un mutex propio retenido.
    assert all(handle in fake.closed for handle in range(101, fake._next + 1))


def test_other_errors_still_raise(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _Kernel32(set())

    def broken(*_args: Any) -> int:
        ctypes.set_last_error(8)  # sin memoria
        return 0

    monkeypatch.setattr(fake, "CreateMutexW", broken)
    monkeypatch.setattr(module, "_kernel32", fake)
    with pytest.raises(OSError):
        module.SingleInstance().acquire()
