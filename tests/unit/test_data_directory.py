"""Carpeta de datos tras el cambio de nombre: la de Honey Check se usa donde está, sin moverla."""

from __future__ import annotations

from pathlib import Path

from honey_support.application.ports import DATA_DIR_NAME, data_directory

LEGACY = "HoneyCheck-datos"


def _startup_leftovers(folder: Path) -> None:
    """Lo que Honey Support crea solo con arrancar, sin que el técnico haga nada."""
    (folder / "logs").mkdir(parents=True)
    (folder / "logs" / "honey-support.log").write_text("arranque", encoding="utf-8")
    (folder / "navegador").mkdir()
    (folder / "equipos").mkdir()
    (folder / ".honey-support-probe-1234.tmp").write_text("", encoding="utf-8")


def test_new_folder_when_there_is_none(tmp_path: Path) -> None:
    assert data_directory(tmp_path) == tmp_path / DATA_DIR_NAME
    assert not (tmp_path / DATA_DIR_NAME).exists()  # resolver no crea nada


def test_legacy_folder_is_used_in_place(tmp_path: Path) -> None:
    legacy = tmp_path / LEGACY
    (legacy / "equipos").mkdir(parents=True)
    assert data_directory(tmp_path) == legacy
    assert not (tmp_path / DATA_DIR_NAME).exists()  # ni copia ni duplicado


def test_current_folder_with_data_wins_and_legacy_stays_untouched(tmp_path: Path) -> None:
    current = tmp_path / DATA_DIR_NAME
    (current / "equipos" / "abc").mkdir(parents=True)
    legacy = tmp_path / LEGACY
    legacy.mkdir()
    (legacy / "marca.txt").write_text("x", encoding="utf-8")
    assert data_directory(tmp_path) == current
    assert (legacy / "marca.txt").read_text(encoding="utf-8") == "x"


def test_new_folder_with_only_startup_leftovers_yields_to_legacy(tmp_path: Path) -> None:
    """Se abrió Honey Support antes de poner ahí la carpeta anterior: no se ocultan esos datos."""
    _startup_leftovers(tmp_path / DATA_DIR_NAME)
    legacy = tmp_path / LEGACY
    (legacy / "equipos" / "abc").mkdir(parents=True)
    assert data_directory(tmp_path) == legacy


def test_only_startup_leftovers_and_no_legacy_keeps_the_new_folder(tmp_path: Path) -> None:
    _startup_leftovers(tmp_path / DATA_DIR_NAME)
    assert data_directory(tmp_path) == tmp_path / DATA_DIR_NAME


def test_a_file_with_the_legacy_name_is_not_a_folder(tmp_path: Path) -> None:
    (tmp_path / LEGACY).write_text("", encoding="utf-8")
    assert data_directory(tmp_path) == tmp_path / DATA_DIR_NAME


def test_missing_base_does_not_raise(tmp_path: Path) -> None:
    """USB retirada: resolver no falla, devuelve la ruta nueva y el guardado decide después."""
    base = tmp_path / "unidad-retirada"
    assert data_directory(base) == base / DATA_DIR_NAME
