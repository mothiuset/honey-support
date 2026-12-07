"""Instancia única, logs y vigilancia de carpeta contra objetos reales de Windows."""

from __future__ import annotations

import logging
import shutil
import threading
import uuid
from pathlib import Path

import pytest

from honey_support.infrastructure.runtime import WorkspaceMonitor, configure_logging
from honey_support.infrastructure.windows.instance import SingleInstance

pytestmark = pytest.mark.windows_real


def unique_name() -> str:
    return f"HoneySupportPrueba-{uuid.uuid4().hex}"


class TestSingleInstance:
    def test_second_instance_is_refused(self) -> None:
        name = unique_name()
        first, second = SingleInstance(name, ()), SingleInstance(name, ())
        try:
            assert first.acquire() is True
            assert second.acquire() is False
        finally:
            first.release()

    def test_released_instance_can_be_reacquired(self) -> None:
        name = unique_name()
        first, second = SingleInstance(name, ()), SingleInstance(name, ())
        assert first.acquire() is True
        first.release()
        assert second.acquire() is True
        second.release()

    def test_second_instance_activates_the_first(self) -> None:
        name = unique_name()
        first, second = SingleInstance(name, ()), SingleInstance(name, ())
        activated = threading.Event()
        try:
            assert first.acquire()
            first.watch_activation(activated.set)
            assert second.signal_existing()
            assert activated.wait(5)
        finally:
            first.release()

    def test_release_is_idempotent(self) -> None:
        instance = SingleInstance(unique_name(), ())
        instance.acquire()
        instance.release()
        instance.release()


class TestLegacyInstance:
    """Honey Support y un HoneyCheck.exe anterior en la misma sesión (nombres únicos de prueba)."""

    def test_old_executable_opened_later_activates_the_new_one(self) -> None:
        new_name, old_name = unique_name(), unique_name()
        new, old = SingleInstance(new_name, (old_name,)), SingleInstance(old_name, ())
        activated = threading.Event()
        try:
            assert new.acquire()
            new.watch_activation(activated.set)
            assert old.acquire() is False
            assert old.signal_existing()
            assert activated.wait(5)
        finally:
            new.release()

    def test_new_executable_does_not_start_over_an_old_one(self) -> None:
        new_name, old_name = unique_name(), unique_name()
        old, new = SingleInstance(old_name, ()), SingleInstance(new_name, (old_name,))
        try:
            assert old.acquire()
            assert new.acquire() is False
            assert new.existing_is_legacy
        finally:
            old.release()
        # Su propio mutex quedó libre: al cerrar el anterior, arranca.
        assert new.acquire()
        new.release()


class TestWorkspaceMonitor:
    def test_detects_removal_and_return(self, tmp_path: Path) -> None:
        usb = tmp_path / "usb"
        usb.mkdir()
        changes: list[bool] = []
        monitor = WorkspaceMonitor(lambda: usb, changes.append)
        monitor.check_once()
        assert changes == []
        shutil.rmtree(usb)
        monitor.check_once()
        assert changes == [False]
        assert monitor.available is False
        monitor.check_once()
        assert changes == [False]
        usb.mkdir()
        monitor.check_once()
        assert changes == [False, True]

    def test_background_loop_stops_cleanly(self, tmp_path: Path) -> None:
        changed = threading.Event()
        target = tmp_path / "no-existe"
        monitor = WorkspaceMonitor(lambda: target, lambda _: changed.set(), interval_s=0.05)
        monitor.start()
        assert changed.wait(5)
        monitor.stop()


class TestLogging:
    @pytest.fixture(autouse=True)
    def isolated_root(self):
        root = logging.getLogger()
        saved = list(root.handlers)
        root.handlers = []
        yield
        for handler in root.handlers:
            handler.close()
        root.handlers = saved

    def test_logs_next_to_executable_and_redacted(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("USERPROFILE", r"C:\Users\persona-ficticia")
        monkeypatch.setenv("COMPUTERNAME", "EQUIPO-FICTICIO")
        setup = configure_logging(tmp_path)
        assert setup.directory == tmp_path / "logs"
        assert setup.fallback_used is False
        logging.getLogger("prueba").warning(r"ruta C:\Users\persona-ficticia\a en EQUIPO-FICTICIO")
        for handler in logging.getLogger().handlers:
            handler.flush()
        content = (tmp_path / "logs" / "honey-support.log").read_text(encoding="utf-8")
        assert "persona-ficticia" not in content
        assert "EQUIPO-FICTICIO" not in content
        assert "<redactado>" in content

    def test_unwritable_folder_falls_back(self, tmp_path: Path) -> None:
        blocked = tmp_path / "archivo"
        blocked.write_text("no es una carpeta", encoding="utf-8")
        setup = configure_logging(blocked)
        assert setup.fallback_used is True

    def test_log_failure_never_propagates(self, tmp_path: Path) -> None:
        setup = configure_logging(tmp_path)
        assert setup.directory is not None
        for handler in logging.getLogger().handlers:
            handler.close()
        shutil.rmtree(setup.directory, ignore_errors=True)
        logging.getLogger("prueba").error("no debe lanzar excepción")


_PRIMARY = """
import sys, threading
from honey_support.infrastructure.windows.instance import SingleInstance
instance = SingleInstance(sys.argv[1], ())
assert instance.acquire()
instance.publish({"pid": 0, "executable": "E:/HoneySupport.exe", "data": sys.argv[2]})
done = threading.Event()
instance.watch_activation(lambda: print("activada", flush=True), done.set)
print("lista", flush=True)
done.wait(30)
instance.release()
print("cerrada", flush=True)
"""


class TestTwoCopies:
    """PF-002: dos copias (por ejemplo C: y una USB) en procesos reales, con nombres de prueba."""

    def _primary(self, name: str, data: Path):  # type: ignore[no-untyped-def]
        import subprocess
        import sys

        process = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", _PRIMARY, name, str(data)],
            stdout=subprocess.PIPE,
            text=True,
        )
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "lista"
        return process

    def _args(self, base: Path, choice: str):  # type: ignore[no-untyped-def]
        import argparse

        return argparse.Namespace(output_dir=base, on_conflict=choice)

    def test_replace_closes_the_other_copy_and_takes_over(self, tmp_path: Path) -> None:
        from honey_support.app import _resolve_conflict

        name = unique_name()
        process = self._primary(name, tmp_path / "usb" / "HoneySupport-datos")
        mine = SingleInstance(name, ())
        try:
            assert mine.acquire() is False
            info = mine.existing_info()
            assert info is not None and info["executable"] == "E:/HoneySupport.exe"
            assert _resolve_conflict(self._args(tmp_path / "c", "replace"), mine) is True
            assert process.wait(15) == 0
            assert process.stdout is not None and "cerrada" in process.stdout.read()
        finally:
            mine.release()
            if process.poll() is None:
                process.kill()

    def test_use_open_only_brings_it_forward(self, tmp_path: Path) -> None:
        from honey_support.app import _resolve_conflict

        name = unique_name()
        process = self._primary(name, tmp_path / "usb" / "HoneySupport-datos")
        mine = SingleInstance(name, ())
        try:
            assert mine.acquire() is False
            assert _resolve_conflict(self._args(tmp_path / "c", "use-open"), mine) is False
            assert process.stdout is not None
            assert process.stdout.readline().strip() == "activada"
            assert process.poll() is None  # sigue abierta
        finally:
            process.kill()

    def test_same_data_never_asks(self, tmp_path: Path) -> None:
        from honey_support.app import _resolve_conflict

        name = unique_name()
        process = self._primary(name, tmp_path / "HoneySupport-datos")
        mine = SingleInstance(name, ())
        try:
            assert mine.acquire() is False
            # «cancel» se ignoraría: con los mismos datos se trae al frente sin preguntar.
            assert _resolve_conflict(self._args(tmp_path, "cancel"), mine) is False
            assert process.stdout is not None
            assert process.stdout.readline().strip() == "activada"
        finally:
            process.kill()
