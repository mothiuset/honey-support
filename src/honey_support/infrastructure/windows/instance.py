"""Instancia única por sesión de usuario, sin archivos: un mutex y un evento de Windows por nombre.

La segunda ejecución no recibe datos de la primera: solo le pide que abra su propia interfaz, o
que se cierre si el técnico eligió usar otra copia. La primera publica en memoria con nombre (solo
de esta sesión, de solo lectura para las demás) qué ejecutable y qué carpeta de datos usa, para que
la segunda pueda decir qué copia está abierta antes de que el técnico elija.

Honey Support también toma el mutex y vigila el evento que usaba Honey Check: un HoneyCheck.exe
abierto después encuentra su nombre ocupado y le pide a esta instancia que se muestre, y si el
antiguo ya estaba abierto esta no arranca encima de los mismos datos.
"""

from __future__ import annotations

import ctypes
import json
import threading
from collections.abc import Callable, Sequence
from ctypes import wintypes

_ERROR_ACCESS_DENIED = 5
_ERROR_ALREADY_EXISTS = 183
_WAIT_OBJECT_0 = 0
_POLL_MS = 300
_INFO_BYTES = 4096
_PAGE_READWRITE = 0x04
_FILE_MAP_READ = 0x0004
_FILE_MAP_WRITE = 0x0002
_INVALID_HANDLE = wintypes.HANDLE(-1)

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
_kernel32.CreateFileMappingW.argtypes = (
    wintypes.HANDLE,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPCWSTR,
)
_kernel32.CreateFileMappingW.restype = wintypes.HANDLE
_kernel32.OpenFileMappingW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
_kernel32.OpenFileMappingW.restype = wintypes.HANDLE
_kernel32.MapViewOfFile.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_size_t,
)
_kernel32.MapViewOfFile.restype = wintypes.LPVOID
_kernel32.UnmapViewOfFile.argtypes = (wintypes.LPCVOID,)


class SingleInstance:
    def __init__(self, name: str = APP_NAME, legacy: Sequence[str] = LEGACY_NAMES) -> None:
        # `Local\` limita el nombre a la sesión actual: otro usuario tiene su propia instancia.
        self._names = (name, *legacy)
        self._mutexes: list[int] = []
        self._events: list[int] = []
        self._exit_event: int | None = None
        self._info: int | None = None
        self._existing: str | None = None
        self._stop = threading.Event()
        self._watcher: threading.Thread | None = None

    @staticmethod
    def _mutex_name(name: str) -> str:
        return f"Local\\{name}-Instance"

    @staticmethod
    def _event_name(name: str) -> str:
        return f"Local\\{name}-Activate"

    @staticmethod
    def _exit_name(name: str) -> str:
        return f"Local\\{name}-Exit"

    @staticmethod
    def _info_name(name: str) -> str:
        return f"Local\\{name}-Info"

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
        self._exit_event = _kernel32.CreateEventW(
            None, False, False, self._exit_name(self._names[0])
        )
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

    def publish(self, info: dict[str, object]) -> None:
        """Deja a la vista de esta sesión qué copia es esta (ejecutable, carpeta de datos)."""
        if self._info is None:
            self._info = (
                _kernel32.CreateFileMappingW(
                    _INVALID_HANDLE,
                    None,
                    _PAGE_READWRITE,
                    0,
                    _INFO_BYTES,
                    self._info_name(self._names[0]),
                )
                or None
            )
        if self._info is None:
            return
        data = json.dumps(info, ensure_ascii=False).encode("utf-8")[: _INFO_BYTES - 4]
        view = _kernel32.MapViewOfFile(self._info, _FILE_MAP_WRITE, 0, 0, _INFO_BYTES)
        if not view:
            return
        try:
            ctypes.memmove(view, len(data).to_bytes(4, "little") + data, len(data) + 4)
        finally:
            _kernel32.UnmapViewOfFile(view)

    def existing_info(self) -> dict[str, object] | None:
        """Lo que publicó la copia abierta; None si no lo publicó o no se puede leer (elevada)."""
        handle = _kernel32.OpenFileMappingW(_FILE_MAP_READ, False, self._info_name(self._names[0]))
        if not handle:
            return None
        try:
            view = _kernel32.MapViewOfFile(handle, _FILE_MAP_READ, 0, 0, _INFO_BYTES)
            if not view:
                return None
            try:
                raw = ctypes.string_at(view, _INFO_BYTES)
            finally:
                _kernel32.UnmapViewOfFile(view)
        finally:
            _kernel32.CloseHandle(handle)
        size = int.from_bytes(raw[:4], "little")
        if not 0 < size <= _INFO_BYTES - 4:
            return None
        try:
            value = json.loads(raw[4 : 4 + size].decode("utf-8"))
        except ValueError:
            return None
        return value if isinstance(value, dict) else None

    def ask_existing_to_exit(self) -> bool:
        """Pide a la copia abierta que se cierre de forma ordenada, como «Salir» en la bandeja."""
        handle = _kernel32.CreateEventW(None, False, False, self._exit_name(self._names[0]))
        if not handle:
            return False
        try:
            return bool(_kernel32.SetEvent(handle))
        finally:
            _kernel32.CloseHandle(handle)

    def watch_activation(
        self, on_activate: Callable[[], None], on_exit: Callable[[], None] | None = None
    ) -> None:
        if not self._events:
            return
        watched = [*self._events]
        if on_exit is not None and self._exit_event:
            watched.append(self._exit_event)
        handles = (wintypes.HANDLE * len(watched))(*watched)
        count = len(watched)
        activations = len(self._events)

        def loop() -> None:
            while not self._stop.is_set():
                result = _kernel32.WaitForMultipleObjects(count, handles, False, _POLL_MS)
                if _WAIT_OBJECT_0 <= result < _WAIT_OBJECT_0 + activations:
                    on_activate()
                elif on_exit is not None and result == _WAIT_OBJECT_0 + activations:
                    on_exit()

        self._watcher = threading.Thread(target=loop, name="instance-activation", daemon=True)
        self._watcher.start()

    def release(self) -> None:
        self._stop.set()
        if self._watcher is not None:
            self._watcher.join(2)
        _close(self._events)
        _close([h for h in (self._exit_event, self._info) if h])
        _close(self._mutexes)
        self._events = []
        self._exit_event = None
        self._info = None
        self._mutexes = []


def _close(handles: list[int]) -> None:
    for handle in handles:
        if handle:
            _kernel32.CloseHandle(handle)
