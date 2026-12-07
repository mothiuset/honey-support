"""Versiones de las ejecuciones: comprimidas, listables sin abrirlas y cargables completas."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from honey_support.domain.support import (
    Chart,
    ChartKind,
    Risk,
    Run,
    RunStatus,
    ToolResult,
)
from honey_support.infrastructure.support.base import fact
from honey_support.infrastructure.support.journal import FileRunJournal


def _run(run_id: str, tool: str, minutes_ago: int, size: int) -> Run:
    tree = {
        "name": "C:",
        "value": size,
        "children": [{"name": f"c{i}", "value": i} for i in range(2000)],
    }
    return Run(
        id=run_id,
        plan_id="p" * 24,
        tool=tool,
        title="Analizar espacio",
        risk=Risk.READ,
        params={"targets": ["C:\\"]},
        status=RunStatus.SUCCEEDED,
        started_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
        result=ToolResult(
            summary=[fact("Tamaño", size)],
            charts=[Chart(id="arbol", title="Espacio", kind=ChartKind.TREEMAP, data=[tree])],
        ),
    )


def test_versions_are_compressed_listed_light_and_loaded_full(tmp_path: Path) -> None:
    journal = FileRunJournal(lambda: tmp_path)
    journal.save(_run("aaaa1111", "disk.analyze", 30, 100))
    journal.save(_run("bbbb2222", "disk.analyze", 5, 120))
    journal.save(_run("cccc3333", "network.connectivity", 1, 1))

    files = sorted(p.name for p in (tmp_path / "acciones").glob("*.gz"))
    assert len(files) == 3
    raw = len(_run("x", "disk.analyze", 0, 1).model_dump_json())
    assert all((tmp_path / "acciones" / f).stat().st_size < raw / 4 for f in files)

    versions = journal.recent(10, "disk.analyze")
    assert [v.id for v in versions] == ["bbbb2222", "aaaa1111"]
    assert versions[0].result is not None
    assert versions[0].result.summary[0].value == "120"
    assert versions[0].result.charts == []  # liviana: sin el árbol

    full = journal.load("aaaa1111")
    assert full is not None and full.result is not None
    assert len(full.result.charts[0].data[0]["children"]) == 2000


def test_records_from_before_the_index_are_still_read(tmp_path: Path) -> None:
    folder = tmp_path / "acciones"
    folder.mkdir()
    old = _run("dddd4444", "disk.analyze", 60, 7)
    (folder / f"{old.started_at:%Y%m%dT%H%M%SZ}_disk.analyze_dddd4444.json").write_text(
        old.model_dump_json(by_alias=True), encoding="utf-8"
    )
    journal = FileRunJournal(lambda: tmp_path)
    journal.save(_run("eeee5555", "disk.analyze", 1, 8))
    assert [v.id for v in journal.recent(10, "disk.analyze")] == ["eeee5555", "dddd4444"]
    loaded = journal.load("dddd4444")
    assert loaded is not None and loaded.result is not None and loaded.result.charts


def test_load_rejects_odd_identifiers(tmp_path: Path) -> None:
    assert FileRunJournal(lambda: tmp_path).load("../../x") is None


def test_the_index_is_never_read_as_a_record(tmp_path: Path, caplog: object) -> None:
    """PF-007: «Registro de acción ilegible: indice.jsonl» no debe repetirse con un índice sano."""
    import logging

    journal = FileRunJournal(lambda: tmp_path)
    journal.save(_run("aaaa1111", "disk.analyze", 3, 1))
    (tmp_path / "acciones" / "indice.jsonl").unlink()  # obliga a leer desde los archivos
    with caplog.at_level(logging.INFO):  # type: ignore[attr-defined]
        assert [v.id for v in journal.recent(10)] == ["aaaa1111"]
        assert journal.load("aaaa1111") is not None
        assert [v.id for v in journal.recent(10)] == ["aaaa1111"]
    assert "ilegible" not in caplog.text  # type: ignore[attr-defined]
    # El índice que faltaba se rehízo.
    assert (tmp_path / "acciones" / "indice.jsonl").read_text(encoding="utf-8").count("\n") == 1


def test_damaged_index_lines_are_dropped_and_the_index_rewritten(tmp_path: Path) -> None:
    journal = FileRunJournal(lambda: tmp_path)
    journal.save(_run("aaaa1111", "disk.analyze", 3, 1))
    index = tmp_path / "acciones" / "indice.jsonl"
    # Un corte a mitad de escritura deja una línea incompleta sin salto final.
    with index.open("ab") as f:
        f.write(b'{"id": "cortado", "tool": "disk.an')
    journal.save(_run("bbbb2222", "disk.analyze", 1, 2))
    assert [v.id for v in journal.recent(10)] == ["bbbb2222", "aaaa1111"]
    lines = index.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert all(line.startswith("{") and line.endswith("}") for line in lines)
    assert not (tmp_path / "acciones" / "indice.jsonl.tmp").exists()
