"""PF-008: buscar instaladores, perfiles de fabricante, Office Deployment Tool y «ya instalado»."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_packages import Ctx, _executor, _ok, _step

from honey_support.domain.installer_profiles import (
    OfficeConfigError,
    installed_decision,
    parse_office_config,
    technology,
)
from honey_support.infrastructure.support.tools import discover as module
from honey_support.infrastructure.support.tools import procedures as adapter

ODT_XML = rb"""<Configuration>
  <Add OfficeClientEdition="64" Channel="MonthlyEnterprise" SourcePath="\\servidor\office">
    <Product ID="O365ProPlusRetail"><Language ID="es-es" /><Language ID="en-us" /></Product>
  </Add>
  <Remove><Product ID="VisioProRetail" /></Remove>
</Configuration>"""


def _exe(marker: bytes) -> bytes:
    return b"MZ" + b"\0" * 200 + marker + b"\0" * 50


def test_technology_comes_from_the_vendor_marks() -> None:
    assert technology(_exe(b".wixburn")) == "burn"
    assert technology(_exe(b"Nullsoft Install System")) == "nsis"
    assert technology(_exe(b"Inno Setup Setup Data")) == "inno"
    assert technology(_exe(b"InstallShield")) == "installshield"
    assert technology(_exe(b"nada")) is None
    assert technology(b"no es un exe") is None


def test_office_configuration_is_read_without_entities() -> None:
    config = parse_office_config(ODT_XML)
    assert config.products == ["O365ProPlusRetail"]
    assert config.languages == ["es-es", "en-us"]
    assert config.edition == "64" and config.removes
    assert "desinstala" in config.describe()
    with pytest.raises(OfficeConfigError):
        parse_office_config(b'<!DOCTYPE x [<!ENTITY a "b">]><Configuration/>')
    with pytest.raises(OfficeConfigError):
        parse_office_config(b"<Otro/>")


def test_installed_policy() -> None:
    found = [("Lector 2.0", (2, 0))]
    assert installed_decision("install", found, ()) is None
    assert installed_decision("skip", found, ())[0]  # type: ignore[index]
    assert installed_decision("skip", [], ()) is None
    assert installed_decision("update", found, (3, 0)) is None
    assert installed_decision("update", found, (2, 0))[0]  # type: ignore[index]


def test_discover_proposes_one_step_per_installer_and_never_guesses(tmp_path: Path) -> None:
    base = tmp_path / "instaladores"
    (base / "Office").mkdir(parents=True)
    (base / "Office" / "setup.exe").write_bytes(_exe(b"nada"))
    (base / "Office" / "configuration-es.xml").write_bytes(ODT_XML)
    (base / "Lector").mkdir()
    (base / "Lector" / "Lector.msi").write_bytes(b"msi")
    (base / "Lector" / "empresa.mst").write_bytes(b"mst")
    (base / "Varios").mkdir()
    (base / "Varios" / "setup.exe").write_bytes(_exe(b"Inno Setup"))
    (base / "Varios" / "otro.exe").write_bytes(_exe(b"Nullsoft"))
    (base / "Varios" / "instalar.cmd").write_text("@echo off", encoding="utf-8")
    ctx = Ctx(tmp_path, _ok)
    result = module.discover({}, ctx)  # type: ignore[arg-type]
    rows = {r["key"]: r for r in result.tables[0].rows}
    office = rows["Office\\setup.exe|configuration-es.xml"]
    assert office["kind"] == "Office Deployment Tool"
    step = json.loads(office["step"])
    assert step["params"] == {
        "file": "Office\\setup.exe",
        "args": '/configure "configuration-es.xml"',
    }
    assert "O365ProPlusRetail" in office["note"]
    lector = json.loads(rows["Lector\\Lector.msi|"]["step"])
    assert lector["params"]["args"] == 'TRANSFORMS="empresa.mst"'
    assert rows["Varios\\setup.exe|"]["args"].startswith("/VERYSILENT")
    assert rows["Varios\\otro.exe|"]["args"] == "/S"
    assert rows["Varios\\instalar.cmd|"]["step"] == ""  # un script nunca se propone como instalador
    ambiguous = next(c for c in result.checks if c.label == "Un instalador por carpeta")
    assert "Varios: 2 instaladores" in (ambiguous.detail or "")
    assert ctx.commands == []  # nada se ejecutó


def test_discover_stays_inside_the_installers_folder(tmp_path: Path) -> None:
    (tmp_path / "instaladores").mkdir()
    with pytest.raises(ValueError, match="dentro de"):
        module.discover({"folder": "..\\.."}, Ctx(tmp_path, _ok))  # type: ignore[arg-type]


def test_already_installed_is_skipped_without_running_the_installer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "instaladores").mkdir()
    (tmp_path / "instaladores" / "Lector.exe").write_bytes(_exe(b"nada"))
    monkeypatch.setattr(adapter, "installed_programs", lambda: [("Lector PDF", "2.5.1")])
    ctx = Ctx(tmp_path, _ok)
    ok, detail = _executor().execute(
        _step(file="Lector.exe", if_installed="update", detect="lector", min_version="2.0"),
        ctx,  # type: ignore[arg-type]
    )
    assert ok and "versión pedida" in detail
    assert ctx.commands == []
    ok, _detail = _executor().execute(
        _step(file="Lector.exe", if_installed="update", detect="lector", min_version="3.0"),
        ctx,  # type: ignore[arg-type]
    )
    assert ok and len(ctx.commands) == 1  # versión vieja: se instala


def test_documented_exit_codes_count_as_success(tmp_path: Path) -> None:
    from honey_support.application.support.ports import CommandOutput

    (tmp_path / "instaladores").mkdir()
    (tmp_path / "instaladores" / "App.exe").write_bytes(_exe(b"nada"))
    ctx = Ctx(tmp_path, lambda _a: CommandOutput(2, "", ""))
    assert not _executor().execute(_step(file="App.exe"), ctx)[0]  # type: ignore[arg-type]
    assert _executor().execute(_step(file="App.exe", ok_codes=[2]), ctx)[0]  # type: ignore[arg-type]
