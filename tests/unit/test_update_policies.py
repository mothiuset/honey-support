"""Propuesta de Windows Update, entrega 1: restricciones, su origen y que nada se escriba.

Fixtures ficticios: ninguna GPO, dominio ni equipo real.
"""

from __future__ import annotations

import struct
import time
from pathlib import Path

import pytest

from honey_support.application.support.engine import SupportEngine
from honey_support.application.support.ports import SupportEnvironment
from honey_support.domain.support import CheckStatus, RunStatus
from honey_support.domain.update_policies import (
    AU_KEY,
    MACHINE_KEY,
    POL_HEADER,
    USER_KEY,
    Area,
    Origin,
    PolEntry,
    PolFormatError,
    PolicySource,
    access_restricted,
    automatic_disabled,
    parse_pol,
    restrictions,
)
from honey_support.infrastructure.support.tools import updates
from simulated_windows import SimulatedUpdates


def _pol(*entries: tuple[str, str, int, bytes]) -> bytes:
    def text(value: str) -> bytes:
        return value.encode("utf-16-le") + b"\x00\x00"

    sep = ";".encode("utf-16-le")
    body = b""
    for key, name, kind, data in entries:
        body += (
            "[".encode("utf-16-le")
            + text(key)
            + sep
            + text(name)
            + sep
            + struct.pack("<I", kind)
            + sep
            + struct.pack("<I", len(data))
            + sep
            + data
            + "]".encode("utf-16-le")
        )
    return POL_HEADER + body


def test_registry_pol_is_parsed_and_damage_is_detected() -> None:
    raw = _pol(
        (MACHINE_KEY, "SetDisableUXWUAccess", 4, struct.pack("<I", 1)),
        (AU_KEY, "NoAutoUpdate", 4, struct.pack("<I", 1)),
        (MACHINE_KEY, "**del.WUServer", 1, b" \x00"),
    )
    entries = parse_pol(raw)
    assert [(e.key, e.name) for e in entries] == [
        (MACHINE_KEY, "SetDisableUXWUAccess"),
        (AU_KEY, "NoAutoUpdate"),
        (MACHINE_KEY, "**del.WUServer"),
    ]
    assert struct.unpack("<I", entries[0].data)[0] == 1
    source = PolicySource.from_pol(Origin.DOMAIN, entries, "GPO ficticia", None)
    assert (MACHINE_KEY.casefold(), "**del.wuserver") not in source.values  # borra, no configura
    with pytest.raises(PolFormatError):
        parse_pol(b"\x00basura")
    with pytest.raises(PolFormatError):
        parse_pol(raw[:-3])
    assert parse_pol(POL_HEADER) == []


def test_not_configured_is_not_the_same_as_disabled() -> None:
    assert restrictions({}, {}, {}, []) == []
    # Un 0 está configurado, pero no restringe nada: no se muestra como restricción.
    assert restrictions({"SetDisableUXWUAccess": 0}, {"NoAutoUpdate": 0}, {}, []) == []
    found = restrictions({}, {"NoAutoUpdate": 1}, {}, [])
    assert automatic_disabled(found) and not access_restricted(found)
    assert "búsqueda manual sigue posible" in found[0].meaning


def test_origin_needs_evidence() -> None:
    machine = {"SetDisableUXWUAccess": 1, "ExcludeWUDriversInQualityUpdate": 1}
    au = {"NoAutoUpdate": 1}
    domain = PolicySource.from_pol(
        Origin.DOMAIN,
        [
            PolEntry(MACHINE_KEY, "SetDisableUXWUAccess", 4, b""),
            PolEntry(AU_KEY, "NoAutoUpdate", 4, b""),
        ],
        "Equipos - Actualizaciones",
        "OU=Equipos,DC=ficticio,DC=local",
    )
    local = PolicySource.from_pol(
        Origin.LOCAL, [PolEntry(MACHINE_KEY, "ExcludeWUDriversInQualityUpdate", 4, b"")], None, None
    )
    by_name = {r.name: r for r in restrictions(machine, au, {}, [local, domain])}
    assert by_name["SetDisableUXWUAccess"].origin is Origin.DOMAIN
    assert by_name["SetDisableUXWUAccess"].source == "Equipos - Actualizaciones"
    assert by_name["NoAutoUpdate"].origin is Origin.DOMAIN
    assert by_name["ExcludeWUDriversInQualityUpdate"].origin is Origin.LOCAL
    # Un valor que ninguna fuente explica no se atribuye a nadie.
    residual = restrictions({"DisableWindowsUpdateAccess": 1}, {}, {}, [local, domain])
    assert residual[0].origin is Origin.UNKNOWN and residual[0].blocks
    # MDM solo si su configuración lo trae.
    mdm = restrictions({}, {"NoAutoUpdate": 1}, {}, [], {"AllowAutoUpdate": 5})
    assert mdm[0].origin is Origin.MDM


def test_source_deferrals_pause_and_user_scope_are_read() -> None:
    found = restrictions(
        {
            "DeferFeatureUpdates": 1,
            "DeferFeatureUpdatesPeriodInDays": 180,
            "PauseQualityUpdatesStartTime": "2026-12-01",
            "SetPolicyDrivenUpdateSourceForDriverUpdates": 0,
            "TargetReleaseVersion": 1,
            "ProductVersion": "Windows 11",
            "TargetReleaseVersionInfo": "24H2",
            "WUServer": "http://wsus.ficticio:8530",
        },
        {"UseWUServer": 1},
        {"DisableWindowsUpdateAccess": 1},
        [],
    )
    meanings = {r.name: r.meaning for r in found}
    assert meanings["DeferFeatureUpdates"].endswith("180 días")
    assert "2026-12-01" in meanings["PauseQualityUpdatesStartTime"]
    assert meanings["SetPolicyDrivenUpdateSourceForDriverUpdates"].endswith("de Windows Update")
    assert meanings["TargetReleaseVersion"] == "Se queda en Windows 11 24H2"
    assert "wsus.ficticio" in meanings["UseWUServer"]
    user = next(r for r in found if r.key == USER_KEY)
    assert user.scope == "Usuario" and user.area is Area.ACCESS


# --- El caso de la propuesta, de punta a punta -------------------------------------------------


class _Journal:
    def save(self, _run: object) -> None:
        return None

    def load(self, _run_id: str) -> None:
        return None

    def recent(self, _limit: int, _tool: str | None = None) -> list[object]:
        return []


def _engine(tmp_path: Path, windows: SimulatedUpdates) -> SupportEngine:
    data = tmp_path / "datos"
    data.mkdir()
    return SupportEngine(
        updates.TOOLS,
        _Journal(),  # type: ignore[arg-type]
        lambda: SupportEnvironment(data, windows, True, None),  # type: ignore[arg-type]
    )


def _finish(engine: SupportEngine, tool: str) -> object:
    run = engine.start(engine.plan(tool, {}).id, confirmed=True)
    deadline = time.monotonic() + 20
    while (run := engine.snapshot(run.id)).status is RunStatus.RUNNING:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return run


def test_domain_gpo_restriction_with_healthy_services(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Servicios sanos y acceso restringido por una GPO de dominio: se dice cuál, de dónde, y no
    se propone renovar la caché ni reparar componentes."""
    windows = SimulatedUpdates(
        tmp_path / "Windows",
        machine_policy={"SetDisableUXWUAccess": 1},
        au_policy={"NoAutoUpdate": 1},
        gpo="Equipos - Actualizaciones",
    ).install(monkeypatch)
    engine = _engine(tmp_path, windows)
    plan = engine.plan("system.updates", {})
    labels = {c.label: c for c in plan.checks}
    access = labels["Acceso del usuario: restringido por directiva"]
    assert "GPO de dominio «Equipos - Actualizaciones»" in (access.detail or "")
    assert "no la cambia" in (access.detail or "")
    assert access.fix is not None and access.fix.tool == "updates.policies"
    assert "Actualización automática: restringido por directiva" in labels
    assert "caché" not in plan.summary and "DISM" not in plan.summary

    report = _finish(engine, "updates.policies")
    result = report.result  # type: ignore[attr-defined]
    rows = {r["label"]: r for r in result.tables[0].rows}
    assert rows["Quitar el acceso a todas las funciones de Windows Update"]["origin"] == (
        "GPO de dominio «Equipos - Actualizaciones»"
    )
    assert "GPMC" in rows["Quitar el acceso a todas las funciones de Windows Update"]["manage"]
    assert result.checks[0].status is CheckStatus.OK  # como administrador todavía se puede buscar
    assert windows.calls == []  # leer las restricciones no ejecuta nada


def test_policy_that_disables_windows_update_is_not_repaired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows = SimulatedUpdates(
        tmp_path / "Windows",
        machine_policy={"DisableWindowsUpdateAccess": 1},
        gpo="Bloqueo heredado",
    ).install(monkeypatch)
    engine = _engine(tmp_path, windows)
    plan = engine.plan("system.updates", {})
    assert any(c.status is CheckStatus.WARN and "directiva" in c.label for c in plan.checks)
    run = _finish(engine, "system.updates")
    result = run.result  # type: ignore[attr-defined]
    assert result.verified is False
    final = " ".join(c.detail or "" for c in result.checks)
    assert "directiva de la empresa deshabilita Windows Update" in final
    # Ni la caché ni DISM: la causa es administrativa.
    assert not any(
        "SoftwareDistribution" in " ".join(c) for c in windows.calls if isinstance(c, list)
    )
    assert all("RestoreHealth" not in str(c) for c in windows.calls)

    blocked = _finish(engine, "updates.policies").result  # type: ignore[attr-defined]
    assert blocked.checks[0].status is CheckStatus.FAIL
    assert "Bloqueo heredado" in (blocked.checks[0].detail or "")


def test_domain_rows_offer_an_exception_request_written_locally(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Entrega 2: lo que administra el dominio se pide, no se cambia; la solicitud queda en
    salidas con la GPO y su vínculo, y una nueva revisión nota que algo cambió."""
    windows = SimulatedUpdates(
        tmp_path / "Windows",
        machine_policy={"SetDisableUXWUAccess": 1},
        gpo="Equipos - Actualizaciones",
    ).install(monkeypatch)
    engine = _engine(tmp_path, windows)
    report = _finish(engine, "updates.policies")
    table = report.result.tables[0]  # type: ignore[attr-defined]
    action = table.row_actions[0]
    assert action.tool == "updates.policy_request" and action.when == "requestable"
    row = table.rows[0]
    assert row["requestable"] is True
    run = engine.start(
        engine.plan("updates.policy_request", {"policy": row["id"]}).id, confirmed=True
    )
    deadline = time.monotonic() + 20
    while (run := engine.snapshot(run.id)).status is RunStatus.RUNNING:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert run.result is not None and run.result.verified, run.error
    text = Path(run.result.files[0].path).read_text(encoding="utf-8")
    assert "Equipos - Actualizaciones" in text and "OU=Equipos,DC=ficticio" in text
    assert "No se envió" in text
    assert windows.calls == []  # nada se ejecutó ni cambió
    before = updates._policies_state({}, engine.environment())  # noqa: SLF001
    windows.machine_policy["DisableWindowsUpdateAccess"] = 1
    assert updates._policies_state({}, engine.environment()) != before  # noqa: SLF001


def test_local_policy_is_not_requested_as_an_exception(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    windows = SimulatedUpdates(
        tmp_path / "Windows", machine_policy={"SetDisableUXWUAccess": 1}
    ).install(monkeypatch)
    engine = _engine(tmp_path, windows)
    row = _finish(engine, "updates.policies").result.tables[0].rows[0]  # type: ignore[attr-defined]
    assert row["requestable"] is False
    plan = engine.plan("updates.policy_request", {"policy": row["id"]})
    run = engine.start(plan.id, confirmed=True)
    deadline = time.monotonic() + 20
    while (run := engine.snapshot(run.id)).status is RunStatus.RUNNING:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    assert run.status is RunStatus.FAILED and "dominio o MDM" in (run.error or "")
