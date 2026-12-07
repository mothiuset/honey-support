"""Carpeta de datos tras el cambio de nombre: la de Honey Check se usa donde está, sin moverla."""

from __future__ import annotations

from pathlib import Path

from honey_support.application.ports import DATA_DIR_NAME, data_directory


def test_new_folder_when_there_is_none(tmp_path: Path) -> None:
    assert data_directory(tmp_path) == tmp_path / DATA_DIR_NAME
    assert not (tmp_path / DATA_DIR_NAME).exists()  # resolver no crea nada


def test_legacy_folder_is_used_in_place(tmp_path: Path) -> None:
    legacy = tmp_path / "HoneyCheck-datos"
    (legacy / "equipos").mkdir(parents=True)
    assert data_directory(tmp_path) == legacy
    assert not (tmp_path / DATA_DIR_NAME).exists()  # ni copia ni duplicado


def test_current_folder_wins_and_legacy_stays_untouched(tmp_path: Path) -> None:
    (tmp_path / DATA_DIR_NAME).mkdir()
    legacy = tmp_path / "HoneyCheck-datos"
    legacy.mkdir()
    (legacy / "marca.txt").write_text("x", encoding="utf-8")
    assert data_directory(tmp_path) == tmp_path / DATA_DIR_NAME
    assert (legacy / "marca.txt").read_text(encoding="utf-8") == "x"


def test_a_file_with_the_legacy_name_is_not_a_folder(tmp_path: Path) -> None:
    (tmp_path / "HoneyCheck-datos").write_text("", encoding="utf-8")
    assert data_directory(tmp_path) == tmp_path / DATA_DIR_NAME
