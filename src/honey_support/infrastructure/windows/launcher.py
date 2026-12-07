"""Abrir un programa que debe seguir en marcha y reiniciar el Explorador.

`ctx.command` espera a que el proceso termine y lo cierra al agotar el tiempo: sirve para
herramientas, no para OneDrive o el Explorador, que quedan abiertos. Aquí se lanzan aparte, sin
heredar la consola ni el Job de Honey Support.

El Explorador se reinicia como lo hacen los instaladores: el Restart Manager de Windows le pide
cerrar y lo vuelve a abrir con las ventanas que tenía. Si no atiende (colgado), se termina el
proceso del Shell y Winlogon lo vuelve a abrir solo, con el usuario de la sesión. Nunca se abre un
Explorador desde un proceso elevado: quedaría como administrador.
"""

from __future__ import annotations

import ctypes
import subprocess
import time
from collections.abc import Callable, Sequence
from ctypes import wintypes

_DETACHED = 0x00000008
_NEW_GROUP = 0x00000200
_BREAKAWAY = 0x01000000
_PROCESS_TERMINATE = 0x0001
_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_CCH_RM_SESSION_KEY = 32


def launch_detached(program: str, arguments: Sequence[str] = ()) -> int | None:
    """Abre el programa aparte y devuelve su PID; None si Windows no lo abrió."""
    args = [program, *arguments]
    for flags in (_DETACHED | _NEW_GROUP | _BREAKAWAY, _DETACHED | _NEW_GROUP):
        try:
            process = subprocess.Popen(  # noqa: S603 - ruta absoluta y argumentos fijos
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
                close_fds=True,
            )
        except OSError:
            continue  # sin permiso para salir del Job: se prueba sin esa marca
        return int(process.pid)
    return None


# --- Restart Manager para el Explorador -----------------------------------------------------------


class _UniqueProcess(ctypes.Structure):
    _fields_ = (("dwProcessId", wintypes.DWORD), ("ProcessStartTime", wintypes.FILETIME))


_rm = ctypes.WinDLL("rstrtmgr", use_last_error=True)
_rm.RmStartSession.argtypes = (ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, wintypes.LPWSTR)
_rm.RmRegisterResources.argtypes = (
    wintypes.DWORD,
    wintypes.UINT,
    ctypes.c_void_p,
    wintypes.UINT,
    ctypes.POINTER(_UniqueProcess),
    wintypes.UINT,
    ctypes.c_void_p,
)
_rm.RmShutdown.argtypes = (wintypes.DWORD, wintypes.ULONG, ctypes.c_void_p)
_rm.RmRestart.argtypes = (wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
_rm.RmEndSession.argtypes = (wintypes.DWORD,)

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *(ctypes.POINTER(wintypes.FILETIME),) * 4)
_kernel32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
_kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)


def _start_time(pid: int) -> wintypes.FILETIME | None:
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not _kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        return times[0]
    finally:
        _kernel32.CloseHandle(handle)


def restart_with_restart_manager(
    pids: Sequence[int], between: Callable[[], None] | None = None
) -> bool:
    """Pide a esos procesos que cierren y los vuelve a abrir (con sus ventanas, en el caso del
    Explorador). `between` corre con ellos cerrados (lo que el Explorador reescribe al salir, como
    las vistas de carpetas, solo se puede borrar entonces). False si Windows no pudo cerrarlos."""
    targets = [(pid, _start_time(pid)) for pid in pids]
    processes = [_UniqueProcess(pid, started) for pid, started in targets if started is not None]
    if not processes:
        return False
    handle = wintypes.DWORD()
    key = ctypes.create_unicode_buffer(_CCH_RM_SESSION_KEY + 1)
    if _rm.RmStartSession(ctypes.byref(handle), 0, key) != 0:
        return False
    try:
        array = (_UniqueProcess * len(processes))(*processes)
        if _rm.RmRegisterResources(handle, 0, None, len(processes), array, 0, None) != 0:
            return False
        if _rm.RmShutdown(handle, 0, None) != 0:
            return False
        try:
            if between is not None:
                between()
        finally:
            restarted = bool(_rm.RmRestart(handle, 0, None) == 0)
        return restarted
    finally:
        _rm.RmEndSession(handle)


def terminate(pid: int, exit_code: int = 1) -> bool:
    """Termina el proceso (Winlogon reabre el Shell al ver que terminó de forma anormal)."""
    handle = _kernel32.OpenProcess(_PROCESS_TERMINATE | _SYNCHRONIZE, False, pid)
    if not handle:
        return False
    try:
        if not _kernel32.TerminateProcess(handle, exit_code):
            return False
        _kernel32.WaitForSingleObject(handle, 5000)
        return True
    finally:
        _kernel32.CloseHandle(handle)


def wait_until(condition: Callable[[], bool], timeout_s: float, interval_s: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(interval_s)
    return condition()
