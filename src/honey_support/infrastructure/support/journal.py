"""Registro de las acciones de soporte en HoneySupport-datos\\acciones.

Cada ejecución es una versión: su resultado completo va comprimido (`.json.gz`, un análisis de
disco entero pasa de megas a cientos de kilobytes) y una línea liviana en `indice.jsonl` permite
listar versiones sin abrir ningún resultado. Los registros anteriores (`.json` sin comprimir)
se siguen leyendo.

El índice es una caché: una línea dañada (un corte de luz a mitad de escritura) se descarta y el
índice se reescribe con las sanas; si falta, se rehace desde los registros. Nunca se lee como un
registro más.
"""

from __future__ import annotations

import contextlib
import gzip
import json
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path

from pydantic import ValidationError

from honey_support.domain.support import Run
from honey_support.infrastructure.device_store import write_new_file

log = logging.getLogger(__name__)

_FOLDER = "acciones"
_INDEX = "indice.jsonl"
_MAX_BYTES = 64 * 1024 * 1024  # sin comprimir; por encima se guarda el registro sin los datos


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def _lock_for(folder: Path) -> threading.Lock:
    """Un candado por carpeta: el motor y la limpieza usan instancias distintas del diario."""
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(str(folder).casefold(), threading.Lock())


class FileRunJournal:
    def __init__(self, data_root: Callable[[], Path]) -> None:
        self._data_root = data_root

    @property
    def _lock(self) -> threading.Lock:
        return _lock_for(self._folder())

    def _folder(self) -> Path:
        return self._data_root() / _FOLDER

    def save(self, run: Run) -> None:
        folder = self._folder()
        folder.mkdir(parents=True, exist_ok=True)
        payload = run.model_dump_json(by_alias=True).encode("utf-8")
        if len(payload) > _MAX_BYTES:
            payload = (
                run.model_copy(update={"result": None}).model_dump_json(by_alias=True).encode()
            )
        name = f"{run.started_at:%Y%m%dT%H%M%SZ}_{run.tool}_{run.id}.json.gz"
        with contextlib.suppress(FileExistsError):
            write_new_file(folder / name, gzip.compress(payload, compresslevel=6))
        light = run.model_copy(
            update={"result": _summary_only(run), "log": run.log[-5:]}
        ).model_dump_json(by_alias=True)
        with self._lock:
            index_path = folder / _INDEX
            with index_path.open("a+b") as index:
                # Una última línea cortada no debe pegarse a la nueva y dañarla también.
                index.seek(0, os.SEEK_END)
                if index.tell():
                    index.seek(-1, os.SEEK_END)
                    if index.read(1) != b"\n":
                        index.write(b"\n")
                index.write(light.encode("utf-8") + b"\n")

    def recent(self, limit: int, tool: str | None = None) -> list[Run]:
        """Versiones más recientes primero, livianas (solo el resumen del resultado)."""
        runs = self._from_index(tool)
        if not runs:
            runs = self._from_files(tool)
            if tool is None and runs:
                self._rebuild_index(runs)
        runs.sort(key=lambda r: r.started_at, reverse=True)
        return runs[:limit]

    def load(self, run_id: str) -> Run | None:
        """La versión completa, con su resultado."""
        if not run_id.isalnum():
            return None
        try:
            candidates = [p for p in self._folder().glob(f"*_{run_id}.json*") if _is_record(p.name)]
        except OSError:
            return None
        for path in candidates:
            run = _read(path)
            if run is not None:
                return run
        return None

    def _from_index(self, tool: str | None) -> list[Run]:
        try:
            raw = (self._folder() / _INDEX).read_bytes()
        except OSError:
            return []
        every: dict[str, Run] = {}
        damaged = 0
        for line in raw.splitlines():
            if not line.strip():
                continue
            try:
                run = Run.model_validate_json(line)
            except (ValidationError, ValueError):
                damaged += 1
                continue
            every[run.id] = run
        if damaged:
            log.info("Índice de acciones: %d líneas dañadas descartadas", damaged)
            self._rebuild_index(list(every.values()))
        runs = {k: v for k, v in every.items() if tool is None or v.tool == tool}
        # Registros de antes del índice: se agregan una vez desde sus archivos.
        known = set(runs)
        for run in self._from_files(tool, skip=known, compressed=False):
            runs.setdefault(run.id, run)
        return list(runs.values())

    def records(self) -> list[tuple[Path, Run]]:
        """Cada registro guardado con su versión liviana (para elegir qué limpiar)."""
        try:
            files = [p for p in self._folder().iterdir() if _is_record(p.name)]
        except OSError:
            return []
        found = []
        for path in files:
            run = _read(path)
            if run is not None:
                found.append((path, run.model_copy(update={"result": _summary_only(run)})))
        return found

    def forget(self, run_ids: set[str]) -> int:
        """Borra esos registros y los quita del índice de una vez. Devuelve cuántos archivos."""
        removed = 0
        for path, run in self.records():
            if run.id in run_ids:
                try:
                    path.unlink()
                    removed += 1
                except OSError as error:
                    log.info("No se pudo borrar %s: %s", path.name, error)
        kept = [r for r in self._from_index(None) if r.id not in run_ids]
        self._rebuild_index(kept)
        return removed

    def _rebuild_index(self, runs: list[Run]) -> None:
        """Reescribe el índice de una vez (archivo temporal y reemplazo): nunca queda a medias."""
        folder = self._folder()
        lines = "".join(
            r.model_copy(update={"result": _summary_only(r), "log": r.log[-5:]}).model_dump_json(
                by_alias=True
            )
            + "\n"
            for r in sorted(runs, key=lambda r: r.started_at)
        )
        temporary = folder / (_INDEX + ".tmp")
        try:
            with self._lock:
                temporary.write_text(lines, encoding="utf-8")
                temporary.replace(folder / _INDEX)
        except OSError as error:
            log.info("No se pudo rehacer el índice de acciones: %s", error)
            temporary.unlink(missing_ok=True)

    def _from_files(
        self, tool: str | None, skip: set[str] | None = None, compressed: bool = True
    ) -> list[Run]:
        try:
            files = sorted(
                (p for p in self._folder().iterdir() if _is_record(p.name)), reverse=True
            )
        except OSError:
            return []
        runs = []
        for path in files[:300]:
            if path.suffix == ".gz" and not compressed:
                continue
            parts = path.name.split(".")[0].split("_", 2)
            if len(parts) == 3 and ((tool and parts[1] != tool) or (skip and parts[2] in skip)):
                continue
            run = _read(path)
            if run is not None:
                runs.append(run.model_copy(update={"result": _summary_only(run)}))
        return runs


def _is_record(name: str) -> bool:
    """Un registro de ejecución (`.json` o `.json.gz`); el índice y los temporales no lo son."""
    return name.endswith((".json", ".json.gz")) and name != _INDEX


def _summary_only(run: Run) -> object:
    if run.result is None:
        return None
    return run.result.model_copy(update={"tables": [], "charts": [], "text": None})


def _read(path: Path) -> Run | None:
    try:
        raw = path.read_bytes()
        if path.suffix == ".gz":
            raw = gzip.decompress(raw)
        if len(raw) > _MAX_BYTES:
            return None
        return Run.model_validate(json.loads(raw.decode("utf-8")))
    except (OSError, ValueError, ValidationError, EOFError):
        log.info("Registro de acción ilegible: %s", path.name)
        return None
