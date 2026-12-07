"""WU entrega 3: editar la directiva LOCAL de Windows Update. Solo simulado.

Nunca toca este equipo: los archivos viven en una carpeta temporal, el Registro es un diccionario y
el destino real (`windows_local_policy`) queda reemplazado por uno que falla si se llamara. La
validación en un equipo real queda pendiente para un equipo de laboratorio (docs/testing.md).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from honey_support.application.ports import CancelToken
from honey_support.application.support.context import RunContext
from honey_support.application.support.ports import SupportEnvironment
from honey_support.domain.support import CheckStatus
from honey_support.domain.update_policies import (
    AU_KEY,
    MACHINE_KEY,
    Origin,
    PolEntry,
    PolicySource,
    dword_entry,
    gpt_version,
    parse_pol,
    restrictions,
    serialize_pol,
)
from honey_support.infrastructure.support import wupolicy_write
from honey_support.infrastructure.support.tools import updates
from honey_support.infrastructure.support.wupolicy import PolicyReading

UX = "SetDisableUXWUAccess"


class FakeRegistry:
    def __init__(self) -> None:
        self.values: dict[tuple[str, str], int] = {}
        self.fail = False

    def get(self, key: str, name: str) -> tuple[int, object] | None:
        value = self.values.get((key, name))
        return None if value is None else (4, value)

    def set_dword(self, key: str, name: str, value: int) -> None:
        wupolicy_write._guard(key)  # noqa: SLF001 - la misma barrera que el real
        if self.fail:
            raise OSError("Acceso denegado (simulado)")
        self.values[(key, name)] = value

    def delete(self, key: str, name: str) -> None:
        wupolicy_write._guard(key)  # noqa: SLF001
        if self.fail:
            raise OSError("Acceso denegado (simulado)")
        self.values.pop((key, name), None)


class Lab:
    """Una directiva local ficticia: Registry.pol, gpt.ini y valores efectivos."""

    def __init__(self, tmp_path: Path) -> None:
        self.root = tmp_path / "GroupPolicy"
        (self.root / "Machine").mkdir(parents=True)
        self.registry = FakeRegistry()
        self.domain: list[PolEntry] = []
        self.mdm: dict[str, object] = {}
        self.unreadable: list[str] = []
        self.target = wupolicy_write.LocalPolicy(
            self.root / "Machine" / "Registry.pol",
            self.root / "gpt.ini",
            self.registry,
            reading=self.reading,
            domain_values=self.domain_values,
        )
        data = tmp_path / "datos"
        data.mkdir()
        self.env = SupportEnvironment(data, None, True, None)  # type: ignore[arg-type]

    def local(self, *entries: PolEntry) -> None:
        self.target.pol.write_bytes(serialize_pol(entries))
        self.target.gpt.write_text("[General]\r\nVersion=3\r\n", encoding="utf-8")
        for entry in [*entries, *self.domain]:
            self.registry.values[(entry.key, entry.name)] = int.from_bytes(entry.data, "little")

    def pol(self) -> list[PolEntry]:
        return parse_pol(self.target.pol.read_bytes())

    def reading(self, _env: SupportEnvironment) -> PolicyReading:
        machine = {n: v for (k, n), v in self.registry.values.items() if k == MACHINE_KEY}
        au = {n: v for (k, n), v in self.registry.values.items() if k == AU_KEY}
        sources = [PolicySource.from_pol(Origin.LOCAL, self.pol(), None, None)]
        if self.domain:
            sources.append(PolicySource.from_pol(Origin.DOMAIN, self.domain, "Equipos", "OU=X"))
        return PolicyReading(
            restrictions(machine, au, {}, sources, self.mdm),
            unreadable=list(self.unreadable),
            sources=len(sources),
        )

    def domain_values(self) -> tuple[set[tuple[str, str]], list[str]]:
        return {(e.key.casefold(), e.name.casefold()) for e in self.domain}, []

    def ctx(self) -> RunContext:
        return RunContext(self.env, CancelToken(), "politica0", lambda: None)


@pytest.fixture
def lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Lab:
    built = Lab(tmp_path)

    def never() -> wupolicy_write.LocalPolicy:
        raise AssertionError("Las pruebas nunca usan la directiva real de este equipo")

    monkeypatch.setattr(wupolicy_write, "windows_local_policy", never)
    monkeypatch.setattr(wupolicy_write, "local_policy", lambda: built.target)
    refreshes: list[str] = []
    monkeypatch.setattr(
        wupolicy_write, "refresh", lambda _ctx: refreshes.append("gpupdate") or True
    )
    built.refreshes = refreshes  # type: ignore[attr-defined]
    return built


def _tool(tool_id: str):  # type: ignore[no-untyped-def]
    return next(t for t in updates.TOOLS if t.definition.id == tool_id)


def _set(lab: Lab, **params: object):  # type: ignore[no-untyped-def]
    tool = _tool("updates.policy_set")
    values = {"policy": UX, "state": "not_configured", "value": 0, **params}
    assert tool.review is not None
    review = tool.review(values, lab.env)
    return review, (lambda: tool.execute(values, lab.ctx()))


def test_remove_a_local_restriction_and_revert_it_exactly(lab: Lab) -> None:
    other = dword_entry(AU_KEY, "NoAutoUpdate", 1)
    original = dword_entry(MACHINE_KEY, UX, 1)
    lab.local(original, other)
    before_bytes = lab.target.pol.read_bytes()
    (summary, checks, needs_admin), run = _set(lab)
    assert needs_admin and all(c.status is not CheckStatus.FAIL for c in checks)
    assert "no configurada" in (summary or "")
    result = run()
    assert result.verified
    assert lab.pol() == [other]  # el resto de la directiva local queda igual
    assert (MACHINE_KEY, UX) not in lab.registry.values
    assert gpt_version(lab.target.gpt.read_text(encoding="utf-8")) == 4
    assert "{35378EAC-683F-11D2-A89A-00C04FBBCFA2}" in lab.target.gpt.read_text(encoding="utf-8")
    assert lab.refreshes == ["gpupdate"]  # type: ignore[attr-defined]
    backups = list((lab.env.data_root / "respaldos").rglob("*Registry.pol"))
    assert backups and backups[0].read_bytes() == before_bytes
    revert = next(c.fix for c in result.checks if c.fix is not None)
    assert revert.tool == "updates.policy_revert"
    tool = _tool("updates.policy_revert")
    reverted = tool.execute(dict(revert.params), lab.ctx())
    assert reverted.verified
    assert lab.pol() == [other, original] or lab.pol() == [original, other]
    assert lab.registry.values[(MACHINE_KEY, UX)] == 1


def test_domain_mdm_unknown_and_unreadable_origins_are_refused(lab: Lab) -> None:
    lab.domain = [dword_entry(MACHINE_KEY, UX, 1)]
    lab.local()
    snapshot = lab.target.pol.read_bytes()
    (summary, checks, _admin), run = _set(lab)
    assert checks[0].status is CheckStatus.FAIL and "dominio" in (checks[0].detail or "")
    with pytest.raises(wupolicy_write.PolicyEditRefused):
        run()
    assert lab.target.pol.read_bytes() == snapshot
    assert lab.registry.values[(MACHINE_KEY, UX)] == 1

    lab.domain = []
    lab.unreadable = ["GPO «Equipos»"]
    (_s, checks, _a), _run = _set(lab)
    assert "origen completo" in (checks[0].detail or "")

    lab.unreadable = []
    lab.registry.values[(MACHINE_KEY, UX)] = 1  # en el Registro, sin ninguna fuente: residual
    (_s, checks, _a), _run = _set(lab)
    assert "desconocido" in (checks[0].detail or "")


def test_domain_configured_value_that_does_not_restrict_is_still_refused(lab: Lab) -> None:
    lab.domain = [dword_entry(MACHINE_KEY, UX, 0)]  # 0 no restringe, pero la GPO la gobierna
    lab.local()
    (_s, checks, _a), _run = _set(lab)
    assert checks[0].status is CheckStatus.FAIL and "GPO de dominio" in (checks[0].detail or "")


def test_a_concurrent_change_stops_before_writing(lab: Lab) -> None:
    lab.local(dword_entry(MACHINE_KEY, UX, 1))
    target = lab.target
    proposal = wupolicy_write.propose(target, lab.env, UX, None)
    lab.local(dword_entry(MACHINE_KEY, UX, 1), dword_entry(AU_KEY, "NoAutoUpdate", 1))
    changed = target.pol.read_bytes()
    with pytest.raises(wupolicy_write.PolicyChanged):
        wupolicy_write.apply_change(target, lab.ctx(), proposal)
    assert target.pol.read_bytes() == changed  # nada escrito
    assert lab.registry.values[(MACHINE_KEY, UX)] == 1


def test_revert_never_overwrites_a_later_change(lab: Lab) -> None:
    lab.local(dword_entry(MACHINE_KEY, UX, 1))
    _review, run = _set(lab)
    result = run()
    change = next(c.fix for c in result.checks if c.fix is not None)
    lab.local(dword_entry(MACHINE_KEY, UX, 1))  # alguien la volvió a poner después
    with pytest.raises(wupolicy_write.PolicyChanged):
        _tool("updates.policy_revert").execute(dict(change.params), lab.ctx())  # type: ignore[union-attr]


def test_set_a_value_only_where_it_stands_alone(lab: Lab) -> None:
    lab.local()
    (_s, checks, _a), run = _set(lab, policy="NoAutoUpdate", state="value", value=1)
    assert all(c.status is not CheckStatus.FAIL for c in checks)
    assert run().verified
    assert lab.pol() == [dword_entry(AU_KEY, "NoAutoUpdate", 1)]
    (_s, checks, _a), _run = _set(lab, policy="UseWUServer", state="value", value=1)
    assert "no fijar" in (checks[0].detail or "")
    (_s, checks, _a), _run = _set(lab, policy="NoExiste")
    assert checks[0].status is CheckStatus.FAIL


def test_removing_what_is_not_configured_is_idempotent(lab: Lab) -> None:
    other = dword_entry(AU_KEY, "NoAutoUpdate", 1)
    lab.local(other)
    _review, run = _set(lab)
    assert run().verified
    assert lab.pol() == [other]


def test_a_failed_registry_write_leaves_a_way_back(lab: Lab) -> None:
    lab.local(dword_entry(MACHINE_KEY, UX, 1))
    lab.registry.fail = True
    _review, run = _set(lab)
    with pytest.raises(OSError, match="denegado"):
        run()
    records = list((lab.env.data_root / "respaldos" / wupolicy_write.CHANGES_FOLDER).glob("*.json"))
    assert len(records) == 1  # el registro del cambio se escribió antes de tocar nada


def test_the_policies_table_offers_removal_only_for_local_rows(
    lab: Lab, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab.domain = [dword_entry(AU_KEY, "NoAutoUpdate", 1)]
    lab.local(dword_entry(MACHINE_KEY, UX, 1))
    monkeypatch.setattr(updates, "read_policies", lab.reading)
    table = updates._policies({}, lab.ctx()).tables[0]  # noqa: SLF001
    rows = {r["name"]: r for r in table.rows}
    assert rows[UX]["local_editable"] is True and rows[UX]["requestable"] is False
    assert rows["NoAutoUpdate"]["local_editable"] is False
    assert rows["NoAutoUpdate"]["requestable"] is True
    remove = next(a for a in table.row_actions if a.tool == "updates.policy_set")
    assert remove.when == "local_editable" and remove.params["state"] == "not_configured"
