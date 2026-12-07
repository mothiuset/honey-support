"""Reglas del Explorador, Windows Search y OneDrive: puras, sin Windows ni E/S.

Las lecturas del equipo (procesos, Registro, índice, carpetas) las hace la infraestructura; aquí
se decide qué significan. Así las decisiones se prueban sin un Windows con la falla.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import PureWindowsPath

# --- Cadenas de espera (Wait Chain Traversal) -----------------------------------------------------

# WCT_OBJECT_TYPE, en palabras del técnico.
WAIT_KINDS = {
    1: "una sección crítica",
    2: "un mensaje a otra ventana",
    3: "un mutex",
    4: "una llamada ALPC (otro proceso o servicio)",
    5: "una llamada COM",
    6: "otro hilo",
    7: "otro proceso",
    8: "un hilo",
    9: "la activación de un componente COM",
    10: "algo que Windows no identifica",
    11: "una operación de red (socket)",
    12: "una operación de red (SMB)",
}
_THREAD = 8
_BLOCKED = 3


@dataclass(frozen=True)
class WaitNode:
    kind: int
    status: int
    pid: int = 0
    tid: int = 0
    wait_ms: int = 0
    name: str = ""


@dataclass(frozen=True)
class WaitChain:
    pid: int
    tid: int
    nodes: tuple[WaitNode, ...]
    cycle: bool = False

    @property
    def blocked(self) -> bool:
        return bool(self.nodes) and self.nodes[0].status == _BLOCKED and len(self.nodes) > 1

    @property
    def wait_ms(self) -> int:
        return self.nodes[0].wait_ms if self.nodes else 0

    @property
    def owner(self) -> WaitNode | None:
        """El último hilo de la cadena: el que retiene lo que los demás esperan."""
        threads = [n for n in self.nodes[1:] if n.kind == _THREAD]
        return threads[-1] if threads else None

    @property
    def waits_on(self) -> str:
        objects = [n for n in self.nodes[1:] if n.kind != _THREAD]
        return WAIT_KINDS.get(objects[0].kind, "algo") if objects else "otro hilo"


def describe_chain(chain: WaitChain, names: dict[int, str]) -> str:
    """Una frase: qué espera el hilo, a quién y desde cuándo. Nunca nombres de archivo."""
    if chain.cycle:
        return "Bloqueo mutuo: dos hilos se esperan entre sí y ninguno puede seguir."
    owner = chain.owner
    seconds = chain.wait_ms / 1000
    who = ""
    if owner is not None and owner.pid:
        process = names.get(owner.pid, f"proceso {owner.pid}")
        same = owner.pid == chain.pid
        who = " de este mismo proceso" if same else f" de {process}"
    return f"Espera {chain.waits_on}{who} desde hace {seconds:.1f} s."


def blocking_process(chains: Iterable[WaitChain]) -> int | None:
    """El proceso ajeno que retiene a más hilos bloqueados, si lo hay."""
    counts: dict[int, int] = {}
    for chain in chains:
        owner = chain.owner
        if chain.blocked and owner is not None and owner.pid and owner.pid != chain.pid:
            counts[owner.pid] = counts.get(owner.pid, 0) + 1
    return max(counts, key=lambda pid: counts[pid]) if counts else None


# --- Extensiones del Shell ------------------------------------------------------------------------

# Windows solo usa los 15 primeros identificadores de superposición, en orden alfabético
# (los espacios al principio cuentan: por eso algunos programas los anteponen).
OVERLAY_LIMIT = 15


def overlay_order(names: Iterable[str]) -> tuple[list[str], list[str]]:
    """(los que Windows usa, los que ignora)."""
    ordered = sorted(names, key=lambda n: n.casefold())
    return ordered[:OVERLAY_LIMIT], ordered[OVERLAY_LIMIT:]


@dataclass(frozen=True)
class ExtensionRef:
    clsid: str
    name: str
    dll: str | None
    system: bool


def extension_for_module(
    module_path: str, extensions: Sequence[ExtensionRef]
) -> ExtensionRef | None:
    """La extensión cuyo DLL es el módulo que falló o colgó al Explorador (por nombre de archivo
    si la ruta no coincide: el evento a veces trae solo el nombre)."""
    target = PureWindowsPath(module_path.strip().strip('"'))
    if not target.name:
        return None
    for extension in extensions:
        if extension.dll and PureWindowsPath(extension.dll) == target:
            return extension
    for extension in extensions:
        if extension.dll and PureWindowsPath(extension.dll).name.lower() == target.name.lower():
            return extension
    return None


# --- Eventos de cuelgue y fallo del Explorador ----------------------------------------------------


@dataclass(frozen=True)
class AppEvent:
    kind: str  # "crash" (1000) o "hang" (1002)
    app: str
    module: str | None
    at: str  # ISO, en UTC


def crash_modules(events: Iterable[AppEvent], app: str = "explorer.exe") -> dict[str, int]:
    """Módulos que hicieron fallar a la aplicación y cuántas veces. Los de Windows también
    cuentan, pero la decisión de bloquear solo se toma si el módulo es de una extensión."""
    counts: dict[str, int] = {}
    for event in events:
        if event.kind == "crash" and event.app.lower() == app and event.module:
            counts[event.module] = counts.get(event.module, 0) + 1
    return counts


# --- Windows Search -------------------------------------------------------------------------------

# Lo que se acepta buscar: nombres e identificadores, sin la sintaxis del SQL del índice.
_TERM = re.compile(r"^[\w .,()\-]{1,80}$", re.UNICODE)
_VOLUME_GUID = re.compile(r"^\[[^\]\\]+\]\\?")  # «[GUID del volumen]\»


def valid_term(term: str) -> bool:
    return bool(_TERM.match(term)) and term.strip() != ""


def _sql_literal(text: str) -> str:
    return text.replace("'", "''")


def index_queries(scope: str, term: str, limit: int) -> dict[str, str]:
    """Consultas al catálogo SystemIndex para un nombre dentro de una carpeta.

    - `prefix`: palabras que empiezan por el término (lo que el Explorador usa para nombres).
    - `substring`: el término en cualquier parte del nombre (identificadores dentro del nombre),
      más lento porque el índice no lo resuelve con su tabla de palabras.
    - `scope`: si la carpeta tiene algo en el índice.
    El término se valida antes; el alcance es una ruta local.
    """
    if not valid_term(term):
        raise ValueError("término no válido")
    folder = str(PureWindowsPath(scope)).rstrip("\\").replace("\\", "/")
    where_scope = f"SCOPE='file:{_sql_literal(folder)}'"
    word = term.replace('"', "")
    top = max(1, min(limit, 5000))
    return {
        # El término ya pasó `valid_term` y las comillas se duplican: no hay inyección posible.
        "scope": f"SELECT TOP 1 System.ItemUrl FROM SYSTEMINDEX WHERE {where_scope}",  # noqa: S608
        "prefix": (
            f"SELECT TOP {top} System.ItemUrl FROM SYSTEMINDEX WHERE {where_scope} "  # noqa: S608
            f"AND CONTAINS(System.FileName, '\"{_sql_literal(word)}*\"')"
        ),
        "substring": (
            f"SELECT TOP {top} System.ItemUrl FROM SYSTEMINDEX WHERE {where_scope} "  # noqa: S608
            f"AND System.FileName LIKE '%{_sql_literal(word)}%'"
        ),
    }


@dataclass(frozen=True)
class ScopeRule:
    url: str
    include: bool
    default: bool  # regla de Windows; las del usuario (o de la UI de indexación) la reemplazan
    policy: bool = False


def _rule_pattern(url: str) -> str | None:
    """`file:///C:\\[GUID]\\Users\\*\\` → `c:\\users\\*\\` (solo reglas de archivos)."""
    if not url.lower().startswith("file:///"):
        return None
    body = url[len("file:///") :]
    drive, _, rest = body.partition("\\")
    rest = _VOLUME_GUID.sub("", rest)
    return (drive + "\\" + rest).lower().replace("/", "\\")


def _matches(pattern: str, path: str) -> bool:
    regex = "^" + re.escape(pattern).replace(r"\*", r"[^\\]*")
    return re.match(regex, path) is not None


def scope_included(rules: Sequence[ScopeRule], path: str) -> bool | None:
    """Si la carpeta queda dentro del índice según sus reglas: la regla más específica que la
    abarca decide, y a igual especificidad la del usuario gana a la de Windows. None si ninguna
    regla la abarca (fuera del índice)."""
    target = str(PureWindowsPath(path)).lower().rstrip("\\") + "\\"
    best: tuple[int, bool, ScopeRule] | None = None
    for rule in rules:
        pattern = _rule_pattern(rule.url)
        if pattern is None or not _matches(pattern, target):
            continue
        rank = (len(pattern.replace("*", "")), not rule.default)
        if best is None or rank > (best[0], best[1]):
            best = (rank[0], rank[1], rule)
    return None if best is None else best[2].include


@dataclass(frozen=True)
class IndexTiming:
    """Una consulta al catálogo: cuántos resultados y cuánto tardó (None si no respondió)."""

    ok: bool
    rows: int = 0
    first_ms: float | None = None
    total_ms: float | None = None
    error: str | None = None
    timed_out: bool = False


@dataclass(frozen=True)
class WalkTiming:
    """El mismo nombre buscado recorriendo la carpeta, como hace el Explorador fuera del índice."""

    entries: int
    matches: int
    seconds: float
    complete: bool
    skipped_online: int = 0  # carpetas en la nube sin descargar: no se abren


class SearchCause(StrEnum):
    NOT_INDEXED = "not_indexed"  # la carpeta no está en el índice: el Explorador la recorre
    INDEX_SLOW = "index_slow"  # el índice tarda o no responde
    INDEX_INCOMPLETE = "index_incomplete"  # el índice devuelve menos de lo que hay
    INDEX_UNAVAILABLE = "index_unavailable"  # servicio detenido o catálogo inaccesible
    SHELL = "shell"  # índice y disco responden: la demora está en el Explorador
    SLOW_DISK = "slow_disk"  # recorrer la carpeta es lento por sí mismo
    HEALTHY = "healthy"


_SLOW_INDEX_MS = 5000
_SLOW_WALK_RATE = 2000  # entradas por segundo: un disco sano recorre decenas de miles


@dataclass(frozen=True)
class SearchVerdict:
    cause: SearchCause
    detail: str


def search_verdict(
    *,
    service_running: bool,
    included: bool | None,
    index: IndexTiming | None,
    walk: WalkTiming | None,
    ui_hung: bool,
) -> SearchVerdict:
    """Diagnóstico diferencial: índice frente a recorrido frente al Explorador."""
    if not service_running:
        return SearchVerdict(
            SearchCause.INDEX_UNAVAILABLE,
            "Windows Search está detenido: el Explorador recorre cada carpeta en lugar de "
            "consultar el índice, y en carpetas grandes tarda minutos.",
        )
    if index is not None and not index.ok and not index.timed_out:
        return SearchVerdict(
            SearchCause.INDEX_UNAVAILABLE,
            "El servicio está en marcha pero el catálogo no responde a consultas "
            f"({index.error or 'sin detalle'}).",
        )
    if included is False:
        return SearchVerdict(
            SearchCause.NOT_INDEXED,
            "La carpeta está fuera del índice: el Explorador la recorre archivo por archivo "
            "en cada búsqueda.",
        )
    if index is not None and (index.timed_out or (index.total_ms or 0) > _SLOW_INDEX_MS):
        return SearchVerdict(
            SearchCause.INDEX_SLOW,
            "El índice tarda en responder: la demora está en Windows Search, no en el disco.",
        )
    if index is not None and walk is not None and walk.complete and walk.matches > index.rows:
        return SearchVerdict(
            SearchCause.INDEX_INCOMPLETE,
            f"Recorriendo la carpeta aparecen {walk.matches} coincidencias y el índice devuelve "
            f"{index.rows}: le faltan elementos de esta carpeta.",
        )
    if walk is not None and walk.seconds > 2 and walk.entries / walk.seconds < _SLOW_WALK_RATE:
        return SearchVerdict(
            SearchCause.SLOW_DISK,
            f"Recorrer la carpeta va a {walk.entries / walk.seconds:.0f} entradas por segundo: el "
            "disco o un filtro del sistema de archivos frena la lectura.",
        )
    if ui_hung:
        return SearchVerdict(
            SearchCause.SHELL,
            "El índice y el disco responden rápido, pero una ventana del Explorador no: la demora "
            "está en el Explorador o en una extensión cargada en él.",
        )
    return SearchVerdict(SearchCause.HEALTHY, "Índice, disco y Explorador responden a tiempo.")


# --- OneDrive: nombres, rutas y directivas --------------------------------------------------------

_INVALID_CHARS = re.compile(r'["*:<>?/\\|]')
_RESERVED = re.compile(r"^(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?$", re.IGNORECASE)
PATH_LIMIT = 400
FILE_LIMIT_BYTES = 250 * 1024**3
ITEMS_GUIDANCE = 300_000


def name_problem(name: str) -> str | None:
    """Por qué OneDrive no sube un archivo o carpeta con ese nombre (None si se puede)."""
    if _INVALID_CHARS.search(name):
        return 'Tiene un carácter no admitido (" * : < > ? / \\ |)'
    if name != name.strip(" "):
        return "Empieza o termina con un espacio"
    if _RESERVED.match(name):
        return "Es un nombre reservado de Windows"
    lower = name.lower()
    if lower == ".lock" or "_vti_" in lower:
        return "Es un nombre que OneDrive no admite"
    return None


def path_too_long(relative: str) -> bool:
    return len(relative) > PATH_LIMIT


@dataclass(frozen=True)
class PolicyValue:
    name: str
    scope: str  # "equipo" o "usuario"
    value: int


@dataclass(frozen=True)
class PolicyReading:
    name: str
    scope: str
    raw: str
    meaning: str
    limits: bool  # frena la sincronización


_KB_LIMITS = {"UploadBandwidthLimit": "subida", "DownloadBandwidthLimit": "descarga"}


def interpret_policy(policy: PolicyValue) -> PolicyReading:
    """Qué significa un valor de directiva de OneDrive, con sus unidades. Decimal y hexadecimal,
    y la equivalencia en Mbps solo para límites fijos en KB/s."""
    raw = f"{policy.value} (0x{policy.value:X})"
    name = policy.name
    if name in _KB_LIMITS:
        mbps = policy.value * 8 / 1000
        effective = min(max(policy.value, 50), 100_000)
        note = "" if effective == policy.value else f"; Windows aplica {effective} KB/s"
        return PolicyReading(
            name,
            policy.scope,
            raw,
            f"Límite fijo de {_KB_LIMITS[name]}: {policy.value} KB/s (unos {mbps:.1f} Mbps){note}",
            limits=effective <= 1000,
        )
    if name == "AutomaticUploadBandwidthPercentage":
        return PolicyReading(
            name,
            policy.scope,
            raw,
            f"La subida usa hasta el {policy.value} % del ancho de banda medido",
            limits=policy.value < 50,
        )
    if name == "EnableAutomaticUploadBandwidthManagement":
        on = policy.value == 1
        return PolicyReading(
            name,
            policy.scope,
            raw,
            "Ajuste automático de la subida (cede ante otras aplicaciones)"
            if on
            else "Ajuste automático de la subida desactivado",
            limits=False,
        )
    if name == "FilesOnDemandEnabled":
        return PolicyReading(
            name,
            policy.scope,
            raw,
            "Archivos a petición activados por la empresa"
            if policy.value == 1
            else "Archivos a petición desactivados por la empresa: todo se descarga",
            limits=False,
        )
    if name == "GPOSetUpdateRing":
        rings = {0: "Diferido", 4: "Producción", 5: "Insider"}
        return PolicyReading(
            name,
            policy.scope,
            raw,
            f"Canal de actualización del cliente: {rings.get(policy.value, 'desconocido')}",
            limits=False,
        )
    return PolicyReading(name, policy.scope, raw, "Directiva de OneDrive", limits=False)


# --- Resumen de un recorrido de OneDrive ----------------------------------------------------------


@dataclass
class SyncScan:
    """Lo que se vio recorriendo una carpeta sincronizada, sin abrir ni descargar nada."""

    files: int = 0
    folders: int = 0
    online_only: int = 0  # archivos solo en la nube (no ocupan espacio local)
    pinned: int = 0  # «Siempre mantener en este dispositivo»
    local_bytes: int = 0
    folders_not_downloaded: int = 0  # carpetas en la nube sin abrir: no se recorren
    other_links: int = 0  # uniones y vínculos: no se siguen
    open_documents: int = 0  # archivos «~$…» de Office: documento abierto o cierre a medias
    seconds: float = 0.0
    complete: bool = True
    problems: list[tuple[str, str]] = field(default_factory=list)  # (ruta relativa, motivo)
    problem_count: int = 0
    large_files: int = 0
    long_paths: int = 0
    matches: int = 0

    @property
    def items(self) -> int:
        return self.files + self.folders

    def add_problem(self, relative: str, reason: str, keep: int = 200) -> None:
        self.problem_count += 1
        if len(self.problems) < keep:
            self.problems.append((relative, reason))
