"""La ventana de Edge que abre la app se cierra de verdad al salir, aunque Edge use un lanzador.

Edge 158 arranca con un `msedge.exe` lanzador que abre el navegador real y termina: el PID anotado
no alcanzaba al navegador, la ventana quedaba abierta y la carpeta de datos no se podía expulsar.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from honey_support.infrastructure.windows.browser import AppWindow, find_edge
from honey_support.infrastructure.windows.locks import processes_using

pytestmark = pytest.mark.windows_real


def _users(lockfile: Path) -> list[int]:
    return [p.pid for p in processes_using([str(lockfile)])] if lockfile.exists() else []


def test_close_reaches_the_real_edge_process(tmp_path: Path) -> None:
    if find_edge() is None:
        pytest.skip("Edge no está instalado")
    window = AppWindow(tmp_path)
    lockfile = tmp_path / "navegador" / "lockfile"
    assert window.open("about:blank")
    deadline = time.monotonic() + 20
    while not _users(lockfile) and time.monotonic() < deadline:
        time.sleep(0.3)
    assert _users(lockfile), "Edge no abrió el perfil de la carpeta de datos"
    window.close()
    deadline = time.monotonic() + 10
    while _users(lockfile) and time.monotonic() < deadline:
        time.sleep(0.3)
    assert not _users(lockfile)
    # La carpeta queda libre, como al expulsar la USB.
    renamed = tmp_path.with_name(tmp_path.name + "-liberada")
    deadline = time.monotonic() + 15
    while True:
        try:
            tmp_path.rename(renamed)
            break
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)
