"""Reglas del Explorador, Windows Search y OneDrive (puras: sin Windows)."""

from __future__ import annotations

import pytest

from honey_support.domain.shell import (
    AppEvent,
    ExtensionRef,
    IndexTiming,
    PolicyValue,
    ScopeRule,
    SearchCause,
    WaitChain,
    WaitNode,
    WalkTiming,
    blocking_process,
    crash_modules,
    describe_chain,
    extension_for_module,
    index_queries,
    interpret_policy,
    name_problem,
    overlay_order,
    path_too_long,
    scope_included,
    search_verdict,
    valid_term,
)

# --- Cadenas de espera ------------------------------------------------------------------------------


def _chain(*nodes: WaitNode, pid: int = 10, cycle: bool = False) -> WaitChain:
    return WaitChain(pid, 1, nodes, cycle)


def test_a_thread_waiting_on_another_process_names_it() -> None:
    chain = _chain(
        WaitNode(8, 3, 10, 1, 7000),
        WaitNode(4, 3),
        WaitNode(8, 3, 77, 5, 9000),
    )
    assert chain.blocked
    text = describe_chain(chain, {77: "SearchProtocolHost.exe"})
    assert text == (
        "Espera una llamada ALPC (otro proceso o servicio) de SearchProtocolHost.exe "
        "desde hace 7.0 s."
    )
    assert blocking_process([chain, chain]) == 77


def test_a_thread_that_waits_inside_its_own_process_is_not_a_foreign_blocker() -> None:
    chain = _chain(WaitNode(8, 3, 10, 1, 500), WaitNode(1, 3), WaitNode(8, 3, 10, 2, 400))
    assert "de este mismo proceso" in describe_chain(chain, {})
    assert blocking_process([chain]) is None


def test_a_deadlock_is_reported_as_such() -> None:
    chain = _chain(WaitNode(8, 3, 10, 1), WaitNode(3, 3), cycle=True)
    assert describe_chain(chain, {}).startswith("Bloqueo mutuo")


def test_an_idle_thread_is_not_blocked() -> None:
    assert not _chain(WaitNode(8, 3, 10, 1, 999_999)).blocked


# --- Extensiones y eventos ------------------------------------------------------------------------


def test_only_the_first_fifteen_overlays_are_used_in_alphabetical_order() -> None:
    names = [f"Item{i:02}" for i in range(17)] + ["   Leading"]
    used, ignored = overlay_order(names)
    assert used[0] == "   Leading"
    assert len(used) == 15
    assert ignored == ["Item14", "Item15", "Item16"]


def test_extension_is_found_by_full_path_or_only_by_file_name() -> None:
    refs = [
        ExtensionRef("{A}", "Sync", r"C:\Program Files\Vendor\shellext.dll", False),
        ExtensionRef("{B}", "Windows", r"C:\Windows\System32\shell32.dll", True),
    ]
    assert extension_for_module(r"c:\program files\vendor\SHELLEXT.dll", refs) == refs[0]
    assert extension_for_module("shellext.dll", refs) == refs[0]
    assert extension_for_module("other.dll", refs) is None
    assert extension_for_module("", refs) is None


def test_crash_modules_counts_only_crashes_of_that_application() -> None:
    events = [
        AppEvent("crash", "explorer.exe", "a.dll", "t"),
        AppEvent("crash", "Explorer.EXE", "a.dll", "t"),
        AppEvent("hang", "explorer.exe", None, "t"),
        AppEvent("crash", "word.exe", "a.dll", "t"),
    ]
    assert crash_modules(events) == {"a.dll": 2}


# --- Windows Search -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "term", ["", " ", "a'b", 'x"y', "x;DROP", "%", "*", "a" * 81, "x\ny", "SCOPE='file:C:'"]
)
def test_search_terms_outside_plain_names_are_rejected(term: str) -> None:
    assert not valid_term(term)
    with pytest.raises(ValueError):
        index_queries(r"C:\Users", term, 10)


def test_index_queries_quote_the_scope_and_bound_the_rows() -> None:
    queries = index_queries(r"C:\Users\O'Brien\Docs\\", "Factura 2026", 99999)
    assert "SCOPE='file:C:/Users/O''Brien/Docs'" in queries["prefix"]
    assert "TOP 5000" in queries["prefix"]
    assert "CONTAINS(System.FileName, '\"Factura 2026*\"')" in queries["prefix"]
    assert "LIKE '%Factura 2026%'" in queries["substring"]
    assert queries["scope"].startswith("SELECT TOP 1 ")


_RULES = [
    ScopeRule("file:///C:\\[guid]\\Users\\", True, True),
    ScopeRule("file:///C:\\[guid]\\Users\\*\\AppData\\", False, True),
    ScopeRule("file:///C:\\[guid]\\Users\\ana\\AppData\\Local\\Proyecto\\", True, False),
    ScopeRule("file:///C:\\[guid]\\Users\\ana\\Grande\\", False, False),
    ScopeRule("iehistory://{S-1-5}/", True, True),
]


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        (r"C:\Users\ana\Documents", True),
        (r"C:\Users\ana\AppData\Local", False),
        (r"C:\Users\ana\AppData\Local\Proyecto\src", True),
        (r"C:\Users\ana\Grande", False),
        (r"D:\Datos", None),
    ],
)
def test_the_most_specific_scope_rule_decides(path: str, expected: bool | None) -> None:
    assert scope_included(_RULES, path) is expected


def test_a_user_rule_wins_over_a_default_rule_of_the_same_length() -> None:
    rules = [
        ScopeRule("file:///C:\\Datos\\", True, True),
        ScopeRule("file:///C:\\Datos\\", False, False),
    ]
    assert scope_included(rules, r"C:\Datos\x") is False


_FAST = IndexTiming(True, rows=5, first_ms=20, total_ms=200)
_WALK = WalkTiming(entries=50_000, matches=5, seconds=1.0, complete=True)


@pytest.mark.parametrize(
    ("kwargs", "cause"),
    [
        ({"service_running": False}, SearchCause.INDEX_UNAVAILABLE),
        ({"index": IndexTiming(False, error="0x80040E37")}, SearchCause.INDEX_UNAVAILABLE),
        ({"included": False}, SearchCause.NOT_INDEXED),
        ({"index": IndexTiming(False, timed_out=True)}, SearchCause.INDEX_SLOW),
        ({"index": IndexTiming(True, rows=5, total_ms=9000)}, SearchCause.INDEX_SLOW),
        ({"walk": WalkTiming(50_000, 9, 1.0, True)}, SearchCause.INDEX_INCOMPLETE),
        ({"walk": WalkTiming(3000, 5, 10.0, True)}, SearchCause.SLOW_DISK),
        ({"ui_hung": True}, SearchCause.SHELL),
        ({}, SearchCause.HEALTHY),
    ],
)
def test_search_verdict_separates_index_disk_and_explorer(
    kwargs: dict[str, object], cause: SearchCause
) -> None:
    arguments: dict[str, object] = {
        "service_running": True,
        "included": True,
        "index": _FAST,
        "walk": _WALK,
        "ui_hung": False,
    }
    arguments.update(kwargs)
    assert search_verdict(**arguments).cause is cause  # type: ignore[arg-type]


def test_an_incomplete_walk_never_accuses_the_index() -> None:
    walk = WalkTiming(400_000, 99, 15.0, complete=False)
    verdict = search_verdict(
        service_running=True, included=True, index=_FAST, walk=walk, ui_hung=False
    )
    assert verdict.cause is SearchCause.HEALTHY


# --- OneDrive -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "problem"),
    [
        ("informe.docx", None),
        ("año 2026 (copia).xlsx", None),
        ("a:b.txt", "carácter"),
        ("¿qué?.txt", "carácter"),
        (" espacio.txt", "espacio"),
        ("final ", "espacio"),
        ("CON", "reservado"),
        ("com1.txt", "reservado"),
        (".lock", "no admite"),
        ("x_vti_y", "no admite"),
    ],
)
def test_onedrive_names(name: str, problem: str | None) -> None:
    found = name_problem(name)
    assert (found is None) if problem is None else (problem in (found or ""))


def test_paths_over_400_characters_do_not_sync() -> None:
    assert not path_too_long("a" * 400)
    assert path_too_long("a" * 401)


def test_bandwidth_limits_are_shown_in_kbs_and_mbps_and_clamped_like_windows() -> None:
    upload = interpret_policy(PolicyValue("UploadBandwidthLimit", "equipo", 0x7D))
    assert upload.raw == "125 (0x7D)"
    assert "125 KB/s (unos 1.0 Mbps)" in upload.meaning
    assert upload.limits
    tiny = interpret_policy(PolicyValue("DownloadBandwidthLimit", "usuario", 10))
    assert "Windows aplica 50 KB/s" in tiny.meaning
    wide = interpret_policy(PolicyValue("UploadBandwidthLimit", "equipo", 50_000))
    assert not wide.limits


def test_percentage_and_switch_policies() -> None:
    assert interpret_policy(PolicyValue("AutomaticUploadBandwidthPercentage", "equipo", 10)).limits
    assert not interpret_policy(
        PolicyValue("AutomaticUploadBandwidthPercentage", "equipo", 90)
    ).limits
    off = interpret_policy(PolicyValue("FilesOnDemandEnabled", "equipo", 0))
    assert "desactivados" in off.meaning
    unknown = interpret_policy(PolicyValue("Otra", "usuario", 1))
    assert not unknown.limits
