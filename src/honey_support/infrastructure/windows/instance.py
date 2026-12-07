"""Instancia única por sesión de usuario, sin archivos: un mutex y un evento de Windows por nombre.

La segunda ejecución no recibe datos de la primera: solo le pide que abra su propia interfaz.

Honey Support también toma el mutex y vigila el evento que usaba Honey Check: un HoneyCheck.exe
abierto después encuentra su nombre ocupado y le pide a esta instancia que se muestre, y si el
antiguo ya estaba abierto esta no arranca encima de los mismos datos.
"""

from __future__ import annotations

import ctypes
import threading
from collections.abc import Callable, Sequence
from ctypes import wintypes

_ERROR_ACCESS_DENIED = 5
_ERROR_ALREADY_EXISTS = 183
_WAIT_OBJECT_0 = 0
_POLL_MS = 300

APP_NAME = "HoneySupport"
LEGACY_NAMES = ("HoneyCheck",)

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateMutexW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
_kernel32.CreateMutexW.restype = wintypes.HANDLE
_kernel32.CreateEventW.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
_kernel32.CreateEventW.restype = wintypes.HANDLE
_kernel32.SetEvent.argtypes = (wintypes.HANDLE,)
_kernel32.WaitForMultipleObjects.argtypes = (
    wintypes.DWORD,
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.BOOL,
    wintypes.DWORD,
)
_kernel32.WaitForMultipleObjects.restype = wintypes.DWORD
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)


class SingleInstance:
    def __init__(self, name: str = APP_NAME, legacy: Sequence[str] = LEGACY_NAMES) -> None:
        # `Local\` limita el nombre a la sesión actual: otro usuario tiene su propia instancia.
        self._names = (name, *legacy)
        self._mutexes: list[int] = []
        self._events: list[int] = []
        self._existing: str | None = None
        self._stop = threading.Event()
        self._watcher: threading.Thread | None = None

    @staticmethod
    def _mutex_name(name: str) -> str:
        return f"Local\{name}-Instance"

    @staticmethod
    def _event_name(name: str) -> str:
        return f"Local\{name}-Activate"

    @property
    def existing_is_legacy(self) -> bool:
        """True si la instancia que ya corre es la versión anterior (Honey Check)."""
        return self._existing is not None and self._existing != self._names[0]

    def acquire(self) -> bool:
        """True si esta es la primera instancia. El sistema libera el mutex si el proceso muere."""
        created: list[int] = []
        for name in self._names:
            ctypes.set_last_error(0)
            handle = _kernel32.CreateMutexW(None, False, self._mutex_name(name))
            error = ctypes.get_last_error()
            if not handle and error == _ERROR_ACCESS_DENIED:
                # Lo creó una instancia elevada (integridad alta): existe, aunque no se pueda abrir.
                _close(created)
                self._existing = name
                return False
            if not handle:
                _close(created)
                raise ctypes.WinError(error)
            if error == _ERROR_ALREADY_EXISTS:
                _kernel32.CloseHandle(handle)
                _close(created)
                self._existing = name
                return False
            created.append(handle)
        self._existing = None
        self._mutexes = created
        self._events = [
            event
            for name in self._names
            if (event := _kernel32.CreateEventW(None, False, False, self._event_name(name)))
        ]
        self._stop.clear()  # Puede volver a tomarse tras cederla (relanzar elevado y cancelar).
        return True

    def signal_existing(self) -> bool:
        """Pide a la instancia en ejecución que abra su interfaz."""
        name = self._existing or self._names[0]
        handle = _kernel32.CreateEventW(None, False, False, self._event_name(name))
        if not handle:
            return False
        try:
            return bool(_kernel32.SetEvent(handle))
        finally:
            _kernel32.CloseHandle(handle)

    def watch_activation(self, on_activate: Callable[[], None]) -> None:
        if not self._events:
            return
        handles = (wintypes.HANDLE * len(self._events))(*self._events)
        count = len(self._events)

        def loop() -> None:
            while not self._stop.is_set():
                result = _kernel32.WaitForMultipleObjects(count, handles, False, _POLL_MS)
                if _WAIT_OBJECT_0 <= result < _WAIT_OBJECT_0 + count:
                    on_activate()

        self._watcher = threading.Thread(target=loop, name="instance-activation", daemon=True)
        self._watcher.start()

    def release(self) -> None:
        self._stop.set()
        if self._watcher is not None:
            self._watcher.join(2)
        _close(self._events)
        _close(self._mutexes)
        self._events = []
        self._mutexes = []


def _close(handles: list[int]) -> None:
    for handle in handles:
        if handle:
            _kernel32.CloseHandle(handle)
