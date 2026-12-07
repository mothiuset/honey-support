"""Qué hacen ahora el Explorador, Windows Search y OneDrive, con API nativas de solo lectura.

- Procesos e hilos: instantánea de Toolhelp (nombre, padre, sesión, hilos).
- Actividad: CPU, memoria, identificadores y E/S muestreados en un intervalo.
- Respuesta de cada ventana: `SendMessageTimeout(WM_NULL)` con `SMTO_ABORTIFHUNG`, acotado: nunca
  deja esperando a Honey Support. Los títulos (nombres de carpetas) no se leen.
- Cadenas de espera: Wait Chain Traversal de Windows (la misma API que usa el Administrador de
  tareas para «Analizar la cadena de espera»): qué espera un hilo y quién lo retiene.
- Módulos cargados en un proceso: para saber qué extensiones del Shell están dentro del Explorador.

Nada de esto escribe, inyecta ni suspende: abre los procesos con permisos de consulta.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import threading
import time
from collections.abc import Iterable, Sequence
from ctypes import wintypes
from dataclasses import dataclass

from honey_support.domain.shell import WaitChain, WaitNode

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)

_TH32CS_SNAPPROCESS = 0x2
_TH32CS_SNAPTHREAD = 0x4
_INVALID_HANDLE = ctypes.c_void_p(-1).value
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_PROCESS_QUERY_INFORMATION = 0x0400
_PROCESS_VM_READ = 0x0010
_WM_NULL = 0x0000
_SMTO_ABORTIFHUNG = 0x0002
_LIST_MODULES_ALL = 0x3


class _ProcessEntry(ctypes.Structure):
    _fields_ = (
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    )


class _ThreadEntry(ctypes.Structure):
    _fields_ = (
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ThreadID", wintypes.DWORD),
        ("th32OwnerProcessID", wintypes.DWORD),
        ("tpBasePri", wintypes.LONG),
        ("tpDeltaPri", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
    )


class _IoCounters(ctypes.Structure):
    _fields_ = tuple(
        (name, ctypes.c_ulonglong)
        for name in (
            "ReadOperationCount",
            "WriteOperationCount",
            "OtherOperationCount",
            "ReadTransferCount",
            "WriteTransferCount",
            "OtherTransferCount",
        )
    )


class _MemoryCounters(ctypes.Structure):
    _fields_ = (
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    )


_kernel32.CreateToolhelp32Snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
_kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
_kernel32.Process32FirstW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
_kernel32.Process32NextW.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))
_kernel32.Thread32First.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ThreadEntry))
_kernel32.Thread32Next.argtypes = (wintypes.HANDLE, ctypes.POINTER(_ThreadEntry))
_kernel32.ProcessIdToSessionId.argtypes = (wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
_kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
_kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *(ctypes.POINTER(wintypes.FILETIME),) * 4)
_kernel32.GetProcessIoCounters.argtypes = (wintypes.HANDLE, ctypes.POINTER(_IoCounters))
_kernel32.GetProcessHandleCount.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
_kernel32.K32GetProcessMemoryInfo.argtypes = (
    wintypes.HANDLE,
    ctypes.POINTER(_MemoryCounters),
    wintypes.DWORD,
)
_kernel32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
)
_kernel32.K32EnumProcessModulesEx.argtypes = (
    wintypes.HANDLE,
    ctypes.POINTER(wintypes.HMODULE),
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.DWORD,
)
_kernel32.K32GetModuleFileNameExW.argtypes = (
    wintypes.HANDLE,
    wintypes.HMODULE,
    wintypes.LPWSTR,
    wintypes.DWORD,
)
_kernel32.GetCurrentProcessId.restype = wintypes.DWORD

_EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
_user32.EnumWindows.argtypes = (_EnumWindowsProc, wintypes.LPARAM)
_user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.IsWindowVisible.argtypes = (wintypes.HWND,)
_user32.IsHungAppWindow.argtypes = (wintypes.HWND,)
_user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
_user32.SendMessageTimeoutW.argtypes = (
    wintypes.HWND,
    wintypes.UINT,
    wintypes.WPARAM,
    wintypes.LPARAM,
    wintypes.UINT,
    wintypes.UINT,
    ctypes.POINTER(ctypes.c_size_t),
)
_user32.SendMessageTimeoutW.restype = ctypes.c_size_t

# --- Procesos -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    parent: int
    name: str
    threads: int
    session: int | None


def _session_of(pid: int) -> int | None:
    session = wintypes.DWORD()
    if _kernel32.ProcessIdToSessionId(pid, ctypes.byref(session)):
        return int(session.value)
    return None


def current_session() -> int | None:
    return _session_of(int(_kernel32.GetCurrentProcessId()))


def processes(names: Iterable[str] | None = None) -> list[ProcessInfo]:
    """Procesos en ejecución; con `names`, solo esos (sin distinguir mayúsculas)."""
    wanted = {n.lower() for n in names} if names is not None else None
    snapshot = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
    if not snapshot or snapshot == _INVALID_HANDLE:
        return []
    found = []
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(_ProcessEntry)
        ok = _kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            name = entry.szExeFile
            if wanted is None or name.lower() in wanted:
                pid = int(entry.th32ProcessID)
                found.append(
                    ProcessInfo(
                        pid,
                        int(entry.th32ParentProcessID),
                        name,
                        int(entry.cntThreads),
                        _session_of(pid),
                    )
                )
            ok = _kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snapshot)
    return found


def process_names() -> dict[int, str]:
    return {p.pid: p.name for p in processes()}


def threads_of(pid: int) -> list[int]:
    snapshot = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPTHREAD, 0)
    if not snapshot or snapshot == _INVALID_HANDLE:
        return []
    found = []
    try:
        entry = _ThreadEntry()
        entry.dwSize = ctypes.sizeof(_ThreadEntry)
        ok = _kernel32.Thread32First(snapshot, ctypes.byref(entry))
        while ok:
            if entry.th32OwnerProcessID == pid:
                found.append(int(entry.th32ThreadID))
            ok = _kernel32.Thread32Next(snapshot, ctypes.byref(entry))
    finally:
        _kernel32.CloseHandle(snapshot)
    return found


def image_path(pid: int) -> str | None:
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        if not _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return None
        return buffer.value
    finally:
        _kernel32.CloseHandle(handle)


# --- Actividad ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Reading:
    cpu_100ns: int
    read_bytes: int
    write_bytes: int
    working_set: int
    handles: int
    started: int


def _filetime(value: wintypes.FILETIME) -> int:
    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)


def _read(pid: int) -> _Reading | None:
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not _kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        io = _IoCounters()
        has_io = _kernel32.GetProcessIoCounters(handle, ctypes.byref(io))
        memory = _MemoryCounters()
        memory.cb = ctypes.sizeof(_MemoryCounters)
        has_memory = _kernel32.K32GetProcessMemoryInfo(
            handle, ctypes.byref(memory), ctypes.sizeof(memory)
        )
        count = wintypes.DWORD()
        has_handles = _kernel32.GetProcessHandleCount(handle, ctypes.byref(count))
        return _Reading(
            cpu_100ns=_filetime(times[2]) + _filetime(times[3]),
            read_bytes=int(io.ReadTransferCount) if has_io else 0,
            write_bytes=int(io.WriteTransferCount) if has_io else 0,
            working_set=int(memory.WorkingSetSize) if has_memory else 0,
            handles=int(count.value) if has_handles else 0,
            started=_filetime(times[0]),
        )
    finally:
        _kernel32.CloseHandle(handle)


@dataclass(frozen=True)
class Activity:
    pid: int
    name: str
    cpu_percent: float | None  # de toda la máquina (100 % = todos los núcleos)
    read_per_s: float | None
    write_per_s: float | None
    working_set: int | None
    handles: int | None


def sample(targets: Sequence[ProcessInfo], seconds: float = 1.0) -> list[Activity]:
    """Dos lecturas separadas por `seconds`: CPU y E/S por segundo de cada proceso."""
    first = {p.pid: _read(p.pid) for p in targets}
    started = time.monotonic()
    time.sleep(max(0.2, seconds))
    elapsed = time.monotonic() - started
    cores = os.cpu_count() or 1
    result = []
    for process in targets:
        before, after = first.get(process.pid), _read(process.pid)
        if before is None or after is None or before.started != after.started:
            result.append(Activity(process.pid, process.name, None, None, None, None, None))
            continue
        cpu = (after.cpu_100ns - before.cpu_100ns) / (elapsed * 1e7 * cores) * 100
        result.append(
            Activity(
                process.pid,
                process.name,
                round(max(cpu, 0.0), 1),
                max(after.read_bytes - before.read_bytes, 0) / elapsed,
                max(after.write_bytes - before.write_bytes, 0) / elapsed,
                after.working_set or None,
                after.handles or None,
            )
        )
    return result


# --- Respuesta de las ventanas --------------------------------------------------------------------


@dataclass(frozen=True)
class WindowProbe:
    hwnd: int
    pid: int
    tid: int
    window_class: str
    responded: bool
    ms: float
    hung: bool  # Windows ya la marca «No responde» (5 s sin atender mensajes)


def windows_of(pids: Iterable[int]) -> list[tuple[int, int, int, str]]:
    """Ventanas visibles de primer nivel de esos procesos: (hwnd, pid, hilo, clase)."""
    wanted = set(pids)
    found: list[tuple[int, int, int, str]] = []

    def visit(hwnd: int, _: int) -> bool:
        pid = wintypes.DWORD()
        tid = _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in wanted and _user32.IsWindowVisible(hwnd):
            name = ctypes.create_unicode_buffer(64)
            _user32.GetClassNameW(hwnd, name, 64)
            found.append((int(hwnd), int(pid.value), int(tid), name.value))
        return True

    _user32.EnumWindows(_EnumWindowsProc(visit), 0)
    return found


def probe_windows(
    pids: Iterable[int], timeout_ms: int = 2000, limit: int = 40
) -> list[WindowProbe]:
    """Cuánto tarda cada ventana en atender un mensaje vacío. `SMTO_ABORTIFHUNG` vuelve enseguida
    si Windows ya la considera colgada; si no, espera como mucho `timeout_ms`."""
    result = []
    # Las ventanas de un mismo hilo atienden juntas: si una no respondió, las demás tampoco, y no
    # se vuelve a esperar por cada una.
    stuck: dict[int, float] = {}
    for hwnd, pid, tid, window_class in windows_of(pids)[:limit]:
        hung = bool(_user32.IsHungAppWindow(hwnd))
        if tid in stuck:
            result.append(WindowProbe(hwnd, pid, tid, window_class, False, stuck[tid], hung))
            continue
        answer = ctypes.c_size_t()
        start = time.perf_counter()
        ok = _user32.SendMessageTimeoutW(
            hwnd, _WM_NULL, 0, 0, _SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(answer)
        )
        ms = round((time.perf_counter() - start) * 1000, 1)
        if not ok:
            stuck[tid] = ms
        result.append(WindowProbe(hwnd, pid, tid, window_class, bool(ok), ms, hung))
    return result


# --- Cadenas de espera (Wait Chain Traversal) -----------------------------------------------------

_WCT_MAX_NODES = 16
_WCT_OUT_OF_PROC = 0x1
_WCT_OUT_OF_PROC_COM = 0x2
_WCT_OUT_OF_PROC_CS = 0x4
_WCT_NETWORK_IO = 0x8


class _LockObject(ctypes.Structure):
    _fields_ = (
        ("ObjectName", wintypes.WCHAR * 128),
        ("Timeout", ctypes.c_longlong),
        ("Alertable", wintypes.BOOL),
    )


class _ThreadObject(ctypes.Structure):
    _fields_ = (
        ("ProcessId", wintypes.DWORD),
        ("ThreadId", wintypes.DWORD),
        ("WaitTime", wintypes.DWORD),
        ("ContextSwitches", wintypes.DWORD),
    )


class _NodeUnion(ctypes.Union):
    _fields_ = (("LockObject", _LockObject), ("ThreadObject", _ThreadObject))


class _WaitNode(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = (("ObjectType", ctypes.c_int), ("ObjectStatus", ctypes.c_int), ("u", _NodeUnion))


_advapi32.OpenThreadWaitChainSession.argtypes = (wintypes.DWORD, ctypes.c_void_p)
_advapi32.OpenThreadWaitChainSession.restype = ctypes.c_void_p
_advapi32.CloseThreadWaitChainSession.argtypes = (ctypes.c_void_p,)
_advapi32.GetThreadWaitChain.argtypes = (
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(_WaitNode),
    ctypes.POINTER(wintypes.BOOL),
)
_advapi32.RegisterWaitChainCOMCallback.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
_advapi32.RegisterWaitChainCOMCallback.restype = None

_com_lock = threading.Lock()
_com_ready: bool | None = None
_THREAD_KIND = 8


def _enable_com_chains() -> bool:
    """WCT sigue las llamadas COM entre procesos si se le dan las funciones de ole32."""
    global _com_ready
    with _com_lock:
        if _com_ready is None:
            try:
                ole32 = ctypes.WinDLL("ole32")
                call_state = ctypes.cast(ole32.CoGetCallState, ctypes.c_void_p).value
                activation = ctypes.cast(ole32.CoGetActivationState, ctypes.c_void_p).value
                _advapi32.RegisterWaitChainCOMCallback(call_state, activation)
                _com_ready = True
            except (AttributeError, OSError):
                _com_ready = False
        return _com_ready


def _chain(session: int, pid: int, tid: int, flags: int) -> WaitChain | None:
    nodes = (_WaitNode * _WCT_MAX_NODES)()
    count = wintypes.DWORD(_WCT_MAX_NODES)
    cycle = wintypes.BOOL()
    if not _advapi32.GetThreadWaitChain(
        session, None, flags, tid, ctypes.byref(count), nodes, ctypes.byref(cycle)
    ):
        return None
    parsed = []
    for node in nodes[: min(count.value, _WCT_MAX_NODES)]:
        if node.ObjectType == _THREAD_KIND:
            thread = node.ThreadObject
            parsed.append(
                WaitNode(
                    node.ObjectType,
                    node.ObjectStatus,
                    int(thread.ProcessId),
                    int(thread.ThreadId),
                    int(thread.WaitTime),
                )
            )
        else:
            # El nombre del objeto puede ser una ruta (un archivo abierto): no se conserva.
            parsed.append(WaitNode(node.ObjectType, node.ObjectStatus))
    return WaitChain(pid, tid, tuple(parsed), bool(cycle.value))


def wait_chains(pid: int, tids: Iterable[int], budget_s: float = 5.0) -> list[WaitChain]:
    """Cadena de espera de cada hilo, en un hilo aparte y con presupuesto de tiempo: si Windows
    tarda en responder por un hilo, se devuelve lo obtenido hasta entonces."""
    targets = list(dict.fromkeys(tids))
    found: list[WaitChain] = []

    def work() -> None:
        flags = _WCT_OUT_OF_PROC | _WCT_OUT_OF_PROC_CS | _WCT_NETWORK_IO
        if _enable_com_chains():
            flags |= _WCT_OUT_OF_PROC_COM
        session = _advapi32.OpenThreadWaitChainSession(0, None)
        if not session:
            return
        try:
            deadline = time.monotonic() + budget_s
            for tid in targets:
                if time.monotonic() > deadline:
                    break
                chain = _chain(session, pid, tid, flags)
                if chain is not None:
                    found.append(chain)
        finally:
            _advapi32.CloseThreadWaitChainSession(session)

    worker = threading.Thread(target=work, name="wait-chains", daemon=True)
    worker.start()
    worker.join(budget_s + 1)
    return list(found)


# --- Módulos cargados -----------------------------------------------------------------------------


def loaded_modules(pid: int, limit: int = 2048) -> list[str] | None:
    """Rutas de los DLL cargados en el proceso; None si Windows no deja leerlos."""
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_INFORMATION | _PROCESS_VM_READ, False, pid)
    if not handle:
        return None
    try:
        modules = (wintypes.HMODULE * limit)()
        needed = wintypes.DWORD()
        if not _kernel32.K32EnumProcessModulesEx(
            handle, modules, ctypes.sizeof(modules), ctypes.byref(needed), _LIST_MODULES_ALL
        ):
            return None
        count = min(needed.value // ctypes.sizeof(wintypes.HMODULE), limit)
        paths = []
        buffer = ctypes.create_unicode_buffer(1024)
        for module in modules[:count]:
            with contextlib.suppress(OSError):
                if _kernel32.K32GetModuleFileNameExW(handle, module, buffer, 1024):
                    paths.append(buffer.value)
        return paths
    finally:
        _kernel32.CloseHandle(handle)


# --- El Explorador de la sesión -------------------------------------------------------------------


def shell_processes() -> list[ProcessInfo]:
    """Los explorer.exe de esta sesión (el Shell y las ventanas en proceso aparte, si las hay)."""
    session = current_session()
    return [p for p in processes({"explorer.exe"}) if session is None or p.session == session]
