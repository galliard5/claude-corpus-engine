#!/usr/bin/env python3
"""
search_mcp_server.py — MCP server exposing FTS5 + semantic search over the corpus.

Provides three tools:
    search_corpus(query, limit, mode, ...filters) -> formatted ranked results
    get_section(path, heading, level) -> one section of an indexed document
    index_status() -> diagnostic info about the index

Three retrieval modes (the `mode` arg):
    "fts"     full-text BM25 only (default; original behaviour, unchanged)
    "vector"  semantic K-NN over embeddings (finds paraphrases / synonyms)
    "hybrid"  fuses fts + vector with Reciprocal Rank Fusion

The database path is hardcoded and opened read-only. The server has no SQL
passthrough, and outside the index databases it reads only build_history.jsonl,
at a fixed path, for index_status, and — for a chain (index_status or
search_corpus with campaign= or chain=) — indexer.cfg's [rules_layers] section,
the campaign's profile, its adaptation profile and sidecars, and each layer's
manifest and index.cfg, every one resolved by rules_chain inside the corpus with
links and junctions followed, and module databases only through the registry.
No tool argument is ever used as a path. get_section takes a `path`, but it is
an index key, not a filesystem path: it is matched for equality against
corpus_fts.path and the body is served from the stored `content` column, so
nothing outside the index is addressable and no traversal is possible.

Launched by Claude Desktop as a stdio subprocess via claude_desktop_config.json.
Not intended to be run manually.

changed 2026-05-19: fixed stale build_search_index.py reference in error messages
changed 2026-05-19: connections now closed via try/finally instead of inline close
changed 2026-06-25: added vector + hybrid (RRF) search modes via embedding.py;
    falls back to fts when fastembed/sqlite-vec or the corpus_vec table are absent
changed 2026-06-29: added runaway guards — a limit ceiling (_MAX_LIMIT) and a
    wall-clock query timeout (_QUERY_TIMEOUT_S); both return a diagnostic error
    naming the constant so the cap is easy to find and tune if it ever trips.
changed 2026-09-04: genericized docstring query examples and the FTS5 error hint
    for the public repo split (setting-specific names removed); category_filter
    now documents what a path segment is rather than naming two of them.
    Docstrings only — no behaviour change.
changed 2026-09-08: index_status now reports the last build's cost from
    Python/build_history.jsonl — runtime, cold/warm, fts vs embed split, and a
    median over recent builds. Read-only, tail-bounded, and fail-soft: a missing
    or corrupt log drops the extra lines and changes nothing else. The log line
    is labelled "last logged build" rather than "last build" when its timestamp
    does not match the DB's, so a stale or unrelated record cannot pass itself
    off as this index's provenance.

changed 2026-09-05: added section-level retrieval. search_corpus results now
    carry a `Sections:` manifest for documents large enough to be worth
    splitting, and the new get_section tool returns a single section. Both are
    derived on the fly from the stored `content` column — no schema change and
    no reindex. Motivation: a hit on a 30k-char toolkit used to force a
    whole-file read to reach one 1.5k-char section.

changed 2026-09-24: game-system module databases. search_corpus, get_section
    and index_status take `system` — a registered module id, resolved ONLY
    through index/systems/registry.json, never a path — and search_corpus takes
    `representation_filter` (verbatim | compact | dataset). New tool
    get_system_record fetches one whole structured record. Schema 2: every row
    has an entry_key, and joins and filters use it instead of path, because one
    dataset file yields one row per record. Corpus output is byte-identical to
    schema 1 (Python/test_system_index.py proves it on the same inputs); an
    index still at schema 1 gets a "rebuild" message instead of a SQL error.

changed 2026-11-12: chain-aware search stage 2 — index_status(campaign=... | chain=...)
  reports how a rules chain resolves (rules_chain.py): each layer's role, build and
  freshness, the snapshot token, the adaptation profile and sidecars, and why a
  chain search would refuse. Read-only. system= and the corpus status are unchanged.

changed 2026-11-12: chain-aware search stage 3 — search_corpus(campaign=... | chain=...,
  per_layer=...) searches each indexed layer's own database from the chain's ONE registry
  snapshot (never a generation published after it resolved), groups hits by layer, most
  specific first, with no cross-database score comparison, allocates within limit and
  per_layer (refusing, with the smallest workable limit, when limit cannot give every layer
  with a hit one slot), and annotates each hit with the relations layers DECLARED about it
  and their status. get_section and get_system_record take expected_build: a hit's Fetch
  line names its module and build, and a superseded build is refused, never answered from
  its replacement. The fetch tools read schema 3; single-system search and status still
  read schema 2 only and point a layered module at chain=. Calls without the new
  parameters are byte-identical (test_chain_search runs the committed server beside them).

changed 2026-11-12: Codex 957 — a chain search enforces containment at the open itself: a
  snapshot generation that has since become a link leading out of index/systems refuses
  the search and is never opened, and the path is re-checked once open, before anything is
  read. The registry is still never re-read.

changed 2026-11-13: Codex 959 — get_section and get_system_record enforce the same containment at
  their own open of a module database (_open_module), with or without expected_build: a
  generation that became a link leading out of index/systems after _resolve_system checked it
  is refused and never opened. Contained fetches and the corpus path are unchanged.

changed 2026-11-13: Codex 961 — every remaining module open takes the same check at the open:
  _resolve_system's db_info read and single-system search_corpus go through _open_module, and
  _snapshot_generation applies system_index.contained_real, the rule check_publication (behind
  chain status and chain search) now applies too. Contained outputs are unchanged.

changed 2026-11-14: audit batch 1 (Working_Documents/Chain_Search_Audit_Fable.md) — module databases
  are opened immutable (_open_readonly(generation=True), system_index.generation_uri), so a -wal
  or -journal beside a generation is never read; a connection whose sqlite-vec load fails is
  closed before the error propagates; chain search gains the single-system path's catch-all, so
  an embedding failure or a non-operational DatabaseError comes back as "[!] Unexpected error".

changed 2026-11-15: audit batch 3 — the two chain-search refusals that can only arise after
  resolution (a snapshot database changed; layer tables broke) carry the full resolution header.
  Resolution itself now refuses unreadable layer tables, so status reports them too.

changed 2026-12-18: type_filter documents "image" (images indexed by their stored prompt), and
  get_section says so when an image has no prompt instead of blaming the line limit.

changed 2026-12-28: exact names first — in a module or chain search (never the corpus, never a "vector" request) whose
  whole query is one name, rows with exactly that name come before all others, are marked, and are counted when they do
  not all fit. Decided before the list is cut (_exact_name_rows); any other output is byte-identical
  (test_exact_names.py runs the committed server beside this one).

changed 2026-11-15: audit batch 4 — a vector chain search gives a layer with no vector table
  any of the query's words (_query_words), quoted, instead of the query as FTS syntax, which
  aborted the whole search on an apostrophe (C2); the module registry is read with the corpus
  root, so an index/systems leading out of the corpus refuses (N1).

changed 2026-09-25: records with no source of their own but row references
    (see system_index.py) show "Source (via row reference): <file> #<anchors> —
    row line(s) N  (<index record>)", one line per table on get_system_record and
    a summary with a "+N more" count on search hits, so inherited provenance is
    never shown as the record's own.
"""

import datetime
import heapq
import json
import os
import re
import sqlite3
import statistics
import time
from pathlib import Path

from mcp.server.fastmcp import FastMCP

# Optional vector lane. embedding.AVAILABLE is False when fastembed / sqlite-vec
# aren't installed; vector/hybrid modes then degrade to fts with a note.
import embedding
import system_index
from cfg_loader import load_cfg
# rules_chain is imported where it is used (_chain_status), so a deployment whose image does not carry it yet loses
# only the chain status, never the server.

# CORPUS_ROOT env var allows Docker to override the path without editing this file.
# Falls back to the local Windows path when not set.
# DB_PATH must stay in lockstep with build_indexes.py and indexer.cfg index_directory.
_CORPUS_ROOT = Path(os.environ.get("CORPUS_ROOT", r"D:\claude\filesystem"))
DB_PATH = _CORPUS_ROOT / "index" / "search_index.db"
# Game-system module databases: immutable generations in index/systems/, reached ONLY through the registry there
# (system_index.py). A `system` argument is a registered module id, never a path.
SYSTEMS_DIR = system_index.systems_dir(_CORPUS_ROOT / "index")
_REPRESENTATIONS = system_index.REPRESENTATIONS

# Per-build telemetry written by build_indexes.py. Deliberately outside index/,
# so it survives the index being deleted. Read-only here, and only by
# index_status — a fixed path, never derived from any tool argument.
# The builder resolves this path from its own __file__; this end resolves it
# from CORPUS_ROOT. The two agree in both deployments (host and the /corpus
# mount) because the layout is fixed — same lockstep obligation as DB_PATH.
HISTORY_PATH = _CORPUS_ROOT / "Python" / "build_history.jsonl"
# The corpus config, read ONLY for its [rules_layers] section (private layer roots, not_searched), by the chain
# status. A fixed path from CORPUS_ROOT, never derived from a tool argument; same lockstep obligation as above.
RULES_CFG_PATH = _CORPUS_ROOT / "Python" / "indexer.cfg"
# The log is append-only and one record is a few hundred bytes; reading the
# tail bounds the work regardless of how long the history gets.
_HISTORY_TAIL_BYTES = 64 * 1024
# How many recent builds the median is taken over, after filtering to a single
# invocation path. _HISTORY_READ_N is the wider window read before filtering.
_HISTORY_RECENT_N = 10
_HISTORY_READ_N   = 50
# A logged build is treated as the one that produced the current DB only if the
# two timestamps are close. Wider than any plausible clock skew, far narrower
# than "someone rebuilt yesterday".
_HISTORY_MATCH_TOLERANCE_S = 300

# bm25 column weights for corpus_fts: (path, name, keywords, description, category, content).
# path is UNINDEXED (weight ignored); name/keywords/description are boosted over body.
_BM25_WEIGHTS = "bm25(corpus_fts, 0.0, 10.0, 5.0, 3.0, 0.0, 1.0)"

# Fetch this many times `limit` candidates from each lane before fusing/filtering,
# so post-filtering and RRF have enough depth to work with.
_OVERSAMPLE = 5

# RRF constant (Cormack 2009). Higher = flatter weighting across ranks.
_RRF_K = 60

# --- Runaway guards -----------------------------------------------------------
# Generous ceilings that exist to catch a pathological call (limit=100000, or a
# query that pins the CPU), not to constrain normal use. If one ever trips on a
# legitimate search, raise it here — the error messages point back to this file.
_MAX_LIMIT = 200          # hard cap on the `limit` arg
_QUERY_TIMEOUT_S = 15.0   # wall-clock abort for a single query
_PROGRESS_STEPS = 10_000  # SQLite VM steps between deadline checks

mcp = FastMCP(
    "corpus-search",
    host=os.environ.get("MCP_HOST", "127.0.0.1"),
    port=int(os.environ.get("MCP_PORT", "8000")),
)


def _open_readonly(load_vectors: bool = False, db_path: Path | None = None,
                   generation: bool = False) -> sqlite3.Connection:
    """Open the database in read-only mode using a SQLite URI.

    Rows come back as sqlite3.Row (name- and index-addressable). When
    load_vectors is True and the embedding deps are present, the sqlite-vec
    extension is loaded so corpus_vec K-NN queries work. db_path defaults to the
    corpus; a module database is passed in after _resolve_system, with
    generation=True, which opens it immutable (system_index.generation_uri: no
    sidecar file is ever read). The corpus database is rebuilt in place, so it
    is never opened immutable.

    If loading the extension fails, the connection is closed before the error
    propagates: the caller never received it, so nothing else would close it.
    """
    path = db_path or DB_PATH
    uri = system_index.generation_uri(path) if generation else f"{path.as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        conn.row_factory = sqlite3.Row
        if load_vectors and embedding.AVAILABLE:
            embedding.load_vec(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _schema_error(conn: sqlite3.Connection) -> str | None:
    """An index built before schema 2 has no entry_key; every query here joins on it. Say so plainly instead of
    surfacing a SQL error — the window between rebuilding this image and rebuilding the index is real."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(corpus_fts)")}
    if "entry_key" not in cols:
        return ("[!] The search index predates this server (schema 1, no entry_key). Rebuild it: "
                f"python {DB_PATH.parent.parent / 'Python' / 'build_indexes.py'}")
    return None


def _registered() -> str:
    try:
        names = sorted(system_index.read_registry(SYSTEMS_DIR, _CORPUS_ROOT)["systems"])
    except system_index.SystemIndexError:
        names = []
    return ", ".join(names) if names else "none"


def _resolve_system(system: str, schemas: tuple = (system_index.SCHEMA_VERSION,)):
    """(db_path, registry entry, None) for a registered module, or (None, None, error string).

    Registry-only: a generation file on disk that no registry entry names is never served, a registry entry
    naming a file outside index/systems is refused, and the database's own build id must equal the registry's —
    a mismatch means publication went wrong, and serving it would put the wrong rules in front of the GM.

    `schemas` are the database schemas the caller reads. Single-system search and status read schema 2 only (a
    layered, schema-3 module is searched and checked through chain=, which reports its relations); the two fetch
    tools read 2 and 3, because a chain hit in a layered module is fetched through them."""
    name = (system or "").strip()
    if not system_index.SYSTEM_NAME.match(name):
        return None, None, f"[!] Invalid system name {system!r}: use a registered module id ({_registered()})."
    try:
        reg = system_index.read_registry(SYSTEMS_DIR, _CORPUS_ROOT)
    except system_index.SystemIndexError as e:
        return None, None, f"[!] {e}"
    entry = reg["systems"].get(name)
    if entry is None:
        return None, None, f"[!] Unknown system {name!r}. Registered: {_registered()}."
    try:
        db = system_index.resolve_db(SYSTEMS_DIR, name, entry)
    except system_index.SystemIndexError as e:
        return None, None, f"[!] {e}"
    if not db.exists():
        return None, None, f"[!] The database registered for {name!r} is missing ({db.name}); rebuild the module."
    conn = None
    try:
        conn, refused = _open_module(db, name, verb="try")      # containment enforced at the open itself
        if refused:
            return None, None, refused
        row = conn.execute("SELECT build_id, module, schema_version FROM db_info LIMIT 1").fetchone()
    except sqlite3.Error as e:
        return None, None, f"[!] Could not read the database for {name!r}: {e}"
    finally:
        if conn:
            conn.close()
    if row is None or row["build_id"] != entry.get("build_id"):
        return None, None, (f"[!] Refusing a stale publication for {name!r}: the registry names build "
                            f"{entry.get('build_id')!r} but the database holds {row['build_id'] if row else None!r}. "
                            f"Rebuild with build_indexes.py --system {name}.")
    if row["module"] != name:
        return None, None, (f"[!] Refusing the database registered for {name!r}: it was built for module "
                            f"{row['module']!r}. Rebuild with build_indexes.py --system {name}.")
    if row["schema_version"] not in schemas:
        if row["schema_version"] == system_index.SCHEMA_LAYERED:
            return None, None, (f"[!] {name!r} is a layered module (schema 3), searched with its relations through a "
                                f"chain: search_corpus(query, chain=\"{name}\") or index_status(chain=\"{name}\"). "
                                f"get_section and get_system_record fetch from it as usual.")
        return None, None, (f"[!] Refusing the database registered for {name!r}: its schema is "
                            f"{row['schema_version']}, this server reads {', '.join(map(str, schemas))}. Rebuild it.")
    return db, entry, None


# A build id as a generation file name carries it (system_index.GENERATION); expected_build must look like one.
_BUILD_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def _expected_build_error(system: str, entry: dict, expected_build: str) -> str | None:
    """None when `expected_build` is the module's published build in the registry just read; otherwise the refusal.
    A superseded build is refused, never answered from its replacement: the caller's hit came from that build."""
    want = (expected_build or "").strip()
    if not _BUILD_ID.match(want):
        return (f"[!] Invalid expected_build {expected_build!r}: copy it from the Fetch line of a chain search "
                f"hit.")
    if entry.get("build_id") != want:
        return (f"[!] Refusing: build {want} is not the published build of {system!r} (now {entry.get('build_id')}) "
                f"— the module was rebuilt since that search, or the id is wrong. Search again; nothing from another "
                f"build is returned in place of the one asked for.")
    return None


def _open_module(db_path: Path, system: str, load_vectors: bool = False, verb: str = "fetch") -> tuple:
    """(open connection, None), or (None, refusal), for a module database about to be read. Containment is
    enforced HERE, at the open — the registry entry was checked earlier (resolve_db), but the file can become a link
    leading out of index/systems between that check and this open. The path is resolved (links and junctions
    followed) and must still lie inside index/systems; the resolved path is what is opened; and it is resolved again
    once open, before anything is read. Every module open outside the chain search comes through here:
    _resolve_system's db_info read (verb "try"), single-system search_corpus ("search"), get_section and
    get_system_record ("fetch")."""
    real, why = _snapshot_generation(db_path)
    if real is None:
        state = f" (index_status(system=\"{system}\") shows its state)" if verb != "try" else ""
        return None, (f"[!] Refusing the database registered for {system!r}: {why}. Nothing was read; {verb} "
                      f"again{state}.")
    conn = _open_readonly(load_vectors=load_vectors, db_path=real, generation=True)
    if _snapshot_generation(db_path)[0] != real:
        conn.close()
        return None, (f"[!] Refusing the database registered for {system!r}: it changed while being opened, so "
                      f"nothing was read from it. {verb.capitalize()} again.")
    return conn, None


def _connection_build_error(conn, system: str, expected_build: str) -> str | None:
    """The same check on the open connection the content is read from, so a generation replaced between the
    registry read and the open can never be served under the expected build's name."""
    row = conn.execute("SELECT build_id FROM db_info LIMIT 1").fetchone()
    if row is None or row[0] != expected_build.strip():
        return (f"[!] Refusing: {system!r} changed while this fetch ran (the database opened is not build "
                f"{expected_build.strip()}). Search again.")
    return None


def _parse_representations(raw: str):
    """(list, None) or (None, error). Comma list; spaces and duplicates tolerated; empty or unknown is an error."""
    parts = [p.strip() for p in raw.split(",")]
    wanted = []
    for p in parts:
        if p and p not in wanted:
            wanted.append(p)
    if not wanted:
        return None, f"[!] representation_filter is empty. Valid values: {', '.join(_REPRESENTATIONS)}."
    bad = [p for p in wanted if p not in _REPRESENTATIONS]
    if bad:
        return None, (f"[!] Invalid representation_filter value(s): {', '.join(bad)}. "
                      f"Valid values: {', '.join(_REPRESENTATIONS)}.")
    return wanted, None


def _has_vector_table(conn: sqlite3.Connection) -> bool:
    """True if the corpus_vec table exists (i.e. the index was built with vectors)."""
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='corpus_vec'"
    ).fetchone()
    return row is not None


def _wrap_query(query: str) -> str:
    """Wrap a user query in outer parens for FTS5 MATCH grouping.

    FTS5 phrase-query quotes are passed through unchanged so "exact phrase"
    syntax works as intended. Unbalanced quotes produce an FTS5 syntax error,
    caught by the OperationalError handler in search_corpus."""
    return f"({query.strip()})"


def _query_words(query: str) -> str:
    """A natural-language query as an FTS5 expression matching any of its words: each word (two characters or more)
    quoted, so no punctuation in the query can be read as FTS syntax, joined with OR, each once in order. "" when the
    query has no such word. Used only for a chain layer that a vector search falls back to FTS on (audit C2)."""
    words = dict.fromkeys(w.casefold() for w in re.findall(r"\w+", query or "") if len(w) > 1)
    return " OR ".join(f'"{w}"' for w in words)


# ---------------------------------------------------------------------------
# Exact names
#
# BM25 has no notion of "this IS the thing asked for": a short row whose longer name contains the words can outrank
# the row that has exactly that name. So when a whole query is one name, rows with that name go first. The rule knows
# nothing about any system's content. System_Documentation/Search_Server.md § Exact names first.
# ---------------------------------------------------------------------------

# The declaration build_indexes.py gives corpus_fts. The rule stays off for any other, because it relies on two things in
# it: the tokenizer, whose splitting _words reproduces without the stemming, and the order of the columns. The rule reads
# two of the tables FTS5 keeps its data in, which is far quicker than asking corpus_fts row by row: in corpus_fts_docsize,
# sz holds a word count per column (0 for an UNINDEXED one), so the name's is the second number; in corpus_fts_content the
# columns are c0, c1 ..., so the name is c1 and the entry key c6. Both layouts are FTS5's documented file format.
_FTS_DECLARATION = ("CREATE VIRTUAL TABLE corpus_fts USING fts5( path UNINDEXED, name, keywords, description, category, "
                    "content, entry_key UNINDEXED, tokenize = 'porter unicode61' )")
# A longer query is not a name. It also keeps every word of the query far below the 32,768 bytes SQLite cuts a token at.
_MAX_NAME_CHARS = 1000
_QUOTED_RE = re.compile(r'"((?:[^"]|"")+)"')
_BAREWORDS_RE = re.compile(r"[0-9A-Za-z_\x80-\U0010ffff]+(?:[ \t\r\n]+[0-9A-Za-z_\x80-\U0010ffff]+)*")


def _whole_name(query: str) -> str | None:
    """The name a query consists of, when the whole query is one complete quoted phrase (whose inside is plain text, a
    doubled quote being a quote mark) or plain words with no FTS5 operator; otherwise None. Judged on the user's text,
    and by FTS5's own word boundaries: only the four ASCII spaces separate words there, so U+00A0 does not."""
    q = (query or "").strip()
    m = _QUOTED_RE.fullmatch(q)
    if m:
        name = m[1].replace('""', '"')
    elif _BAREWORDS_RE.fullmatch(q) and not {"AND", "OR", "NOT", "NEAR"} & set(re.split(r"[ \t\r\n]+", q)):
        name = q
    else:
        return None
    return name if len(name) <= _MAX_NAME_CHARS else None


def _index_is_as_declared(conn) -> bool:
    """True if corpus_fts was created with exactly the declaration above, spacing aside."""
    row = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='corpus_fts'").fetchone()
    return bool(row) and " ".join(row["sql"].split()) == _FTS_DECLARATION


def _check_deadline(guard) -> None:
    """Abort as SQLite does when the search's one deadline has passed: SQLite itself looks only while a long statement
    runs, so a short last one could otherwise turn a late search into a success."""
    if guard is not None and guard():
        raise sqlite3.OperationalError("interrupted")


def _word_count_bytes(n: int) -> bytes:
    """n (below 16,384) as FTS5 writes a word count in corpus_fts_docsize: SQLite's variable-length integer."""
    return bytes([n]) if n < 128 else bytes([0x80 | n >> 7, n & 0x7F])


class _Folding(dict):
    """What the index's tokenizer makes of each character, as a str.translate table: a space for one that separates words,
    nothing for a combining mark, the folded character for the rest. It is ASKED of SQLite's own unicode61, at the
    defaults corpus_fts uses, a block of 256 characters at a time as blocks are first met, so case and accents are
    ignored exactly as the index ignores them and nothing else is. unicode61 treats every character on its own, which
    is what makes a table possible; test_exact_names.py checks the table and the tokenizer against each other."""
    _MOST = 1 << 17                                      # characters kept: far more than any real set of names uses

    def __missing__(self, char: int) -> str:
        block = [c for c in range(char & ~0xFF, (char | 0xFF) + 1) if not 0xD800 <= c < 0xE000]
        if char not in block:                            # half a surrogate pair: no stored text can hold one
            return " "
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize = 'unicode61')")
            conn.execute("CREATE VIRTUAL TABLE v USING fts5vocab(t, 'instance')")
            conn.execute("INSERT INTO t VALUES (?)", (" ".join(f"x{chr(c)}x" for c in block),))
            terms = iter([r[0] for r in conn.execute("SELECT term FROM v ORDER BY offset")])
        finally:
            conn.close()
        learned = {}
        for c in block:
            term = next(terms)
            if term == "x":                              # split in two, so c separates words
                next(terms)
                learned[c] = " "
            else:
                learned[c] = term[1:-1]
        if len(self) >= self._MOST:
            self.clear()
        self.update(learned)
        return learned[char]


_FOLDING = _Folding()


def _words(text: str) -> list:
    """A text's words as the index's tokenizer splits them, without its stemming step."""
    return text.translate(_FOLDING).split()


def _exact_name_rows(conn, query, match_expr, subquery_filters, subquery_params, limit) -> tuple | None:
    """(the first `limit` rows, how many there are) of the rows that match the user's query, pass every filter and have
    exactly the name the query consists of, by their full score for the USER'S query, then entry key. None when
    the rule doesn't apply: the query is not a name, or not this index. Every such row is considered, however far down the ordinary list it is.

    A common word can bring thousands of names to compare, so it is one pass over the matching rows, inside the search's
    own SQL and so under its deadline: the stored word count first, which rules out longer names unread, then the name,
    then a score for the rows that have it. Only the best `limit` are kept."""
    name = _whole_name(query)
    if name is None or not _index_is_as_declared(conn):
        return None
    want = _words(name)
    if not want:
        return None
    where = "".join(f"\n  AND {f}" for f in subquery_filters)
    size = _word_count_bytes(len(want))
    conn.create_function("same_name", 1, lambda text: _words(text) == want, deterministic=True)
    total = 0

    def same():
        nonlocal total
        # CROSS JOIN keeps the matching rows first. CASE, because SQLite is free to run the terms of an AND in any order
        # and could otherwise read and compare every name.
        for row in conn.execute(
                f"SELECT {_BM25_WEIGHTS} AS rank, c.c6 AS entry_key, f.rowid AS rowid FROM corpus_fts f\n"
                f"CROSS JOIN corpus_fts_docsize d ON d.id = f.rowid CROSS JOIN corpus_fts_content c ON c.id = f.rowid\n"
                f"WHERE corpus_fts MATCH ? AND CASE WHEN substr(d.sz, 2, ?) = ? THEN same_name(c.c1) END{where}",
                [match_expr, len(size), size] + subquery_params):
            total += 1
            yield row["rank"], row["entry_key"], row["rowid"]

    ids = [rowid for _, _, rowid in heapq.nsmallest(limit, same())]
    rows = _fts_lane(conn, match_expr, ["+f.rowid IN (SELECT value FROM json_each(?))"], [json.dumps(ids)], limit,
                     ties=", f.entry_key") if ids else []
    return rows, total


def _exact_names_first(exact, total, scored, limit) -> list:
    """The exact-name rows, then `scored` in its own order without them, cut to limit. An exact row keeps its lexical
    score and says so: in hybrid it may never have been in the fused list, so it has no fused score to show."""
    ids = {r["rowid"] for r in exact}
    first = [({**r, "exact_names": total, "score_label": "score"}, abs(r["rank"])) for r in exact]
    return (first + [(r, s) for r, s in scored if r["rowid"] not in ids])[:limit]


def _hidden_exact_names(rows) -> int:
    """How many rows with exactly the searched name are not among the rows shown."""
    shown = [r["exact_names"] for r in rows if r.get("exact_names")]
    return shown[0] - len(shown) if shown else 0


# ---------------------------------------------------------------------------
# Section parsing
#
# Sections are derived on demand from the stored `content` column, never from
# disk and never persisted. That keeps this a pure read-side view over the
# existing index: no schema change, no reindex, no effect on ranking.
#
# TODO — revisit once get_section and the manifest have some mileage: index at
# section granularity (one corpus_fts row per section rather than per file).
# It would sharpen BM25, which currently scores a 30k-char toolkit and a 2k-char
# character sheet on the same footing, and it would fix the vector lane, where a
# single 384-dim embedding averaged over a whole document loses whatever made
# any one section distinctive. The cost is real: a schema change, a full
# rebuild in build_indexes.py, a check_schema_drift.py update, and shifted
# ranking corpus-wide. Decide after seeing how often callers reach for a
# section vs the whole file. Notes in System_Documentation/Search_Server.md.
# ---------------------------------------------------------------------------

# ATX headings only ("## Title"); trailing closing hashes are tolerated.
_ATX_RE = re.compile(r"^(#{1,6})[ \t]+(\S.*?)[ \t]*#*$")
_FENCE_RE = re.compile(r"^\s{0,3}(```|~~~)")

# A manifest costs ~75 tokens per hit (measured across the corpus: the median
# sectioned document has 10 sections). At 10 hits that is ~750 tokens on every
# search, so it has to be pointed at documents where reading the whole file
# genuinely hurts. 12k chars (~3k tokens) is where that starts to be true —
# below it a whole-file read is cheap, and for the character sheets that
# dominate the 5-12k band it is also the *right* read, since you generally want
# the whole character rather than one heading of them.
_MANIFEST_MIN_CHARS = 12_000
_MANIFEST_MIN_SECTIONS = 2
# Guard against a pathological outline document turning one hit into a wall.
_MANIFEST_MAX_SECTIONS = 14


def _est_tokens(text: str) -> int:
    """Rough token count for display (~4 chars/token).

    Deliberately approximate — it exists so a caller can tell a 400-token
    section from a 4,000-token one, not to budget precisely.
    """
    return len(text) // 4


def _iter_headings(content: str, level: int):
    """Yield (line_index, title) for ATX headings at exactly `level`.

    Skips anything inside a fenced code block so a '## ' in an example block
    doesn't split the document.
    """
    in_fence = False
    fence = ""
    for i, line in enumerate(content.splitlines()):
        m = _FENCE_RE.match(line)
        if m:
            if not in_fence:
                in_fence, fence = True, m.group(1)
            elif line.strip().startswith(fence):
                in_fence, fence = False, ""
            continue
        if in_fence:
            continue
        h = _ATX_RE.match(line)
        if h and len(h.group(1)) == level:
            yield i, h.group(2).strip()


def _split_sections(
    content: str, level: int = 2, lead_title: str | None = None
) -> list[tuple[str, str]]:
    """Split `content` into [(title, body)] at ATX headings of `level`.

    Deeper headings stay inside their parent section — splitting on ## keeps
    each ### with the ## it belongs to. Text before the first heading becomes a
    leading section; it is titled by the document's H1, falling back to
    `lead_title` (pass the frontmatter name) and then to a generic label, since
    220 of the indexed files have no H1 at all. Returns [] when the document
    has no headings at `level`.
    """
    lines = content.splitlines(keepends=True)
    marks = list(_iter_headings(content, level))
    if not marks:
        return []

    out: list[tuple[str, str]] = []
    first = marks[0][0]
    if first > 0:
        preamble = "".join(lines[:first])
        if preamble.strip():
            h1 = next((t for _, t in _iter_headings(content, 1)), None)
            out.append((h1 or lead_title or "(opening)", preamble))

    starts = [i for i, _ in marks]
    for (start, title), end in zip(marks, starts[1:] + [len(lines)]):
        out.append((title, "".join(lines[start:end])))
    return out


def _norm_heading(s: str) -> str:
    """Normalize a heading for matching.

    Casefolds, collapses whitespace, and folds the typography that makes
    headings painful to retype exactly (em/en dashes, curly quotes) down to
    ASCII, so 'estate's week - supply cadence' finds "The Estate's Week —
    Supply Cadence".
    """
    for a, b in (("—", "-"), ("–", "-"), ("’", "'"),
                 ("‘", "'"), ("“", '"'), ("”", '"')):
        s = s.replace(a, b)
    return " ".join(s.casefold().split()).strip(" -:#")


def _match_section(sections, wanted: str):
    """Resolve `wanted` against section titles.

    Tiers, first unambiguous one wins: exact (normalized) -> prefix ->
    substring. Returns (index, None) on a hit, or (None, candidates) when the
    request is ambiguous or matches nothing, so the caller can show options
    rather than guessing.
    """
    titles = [t for t, _ in sections]
    norm = [_norm_heading(t) for t in titles]
    w = _norm_heading(wanted)
    if not w:
        return None, titles
    for test in (lambda n: n == w, lambda n: n.startswith(w), lambda n: w in n):
        hits = [i for i, n in enumerate(norm) if test(n)]
        if len(hits) == 1:
            return hits[0], None
        if len(hits) > 1:
            return None, [titles[i] for i in hits]
    return None, titles


def _section_manifest(content: str, level: int = 2, lead_title: str | None = None) -> str:
    """One-line 'Title (~tok) | Title (~tok)' summary of a document.

    Returns '' when the document is too small or too flat for the manifest to
    pay for itself — see _MANIFEST_MIN_CHARS. Overlong outlines are truncated
    to the biggest sections, since those are the ones worth not reading.
    """
    if len(content) < _MANIFEST_MIN_CHARS:
        return ""
    sections = _split_sections(content, level, lead_title)
    if len(sections) < _MANIFEST_MIN_SECTIONS:
        return ""

    shown, overflow = sections, 0
    if len(sections) > _MANIFEST_MAX_SECTIONS:
        biggest = sorted(range(len(sections)), key=lambda i: -len(sections[i][1]))
        keep = set(biggest[:_MANIFEST_MAX_SECTIONS])
        shown = [sections[i] for i in sorted(keep)]  # keep document order
        overflow = len(sections) - len(shown)

    line = " | ".join(f"{t} (~{_est_tokens(b)})" for t, b in shown)
    if overflow:
        line += f" | +{overflow} smaller (call get_section without a heading to list all)"
    return line


def _fetch_manifests(conn, keys) -> dict[str, str]:
    """Build {entry_key: manifest} for the document hits about to be displayed.

    Deliberately runs after scoring: `content` is the one heavy column in the
    table, so it is only pulled for the handful of rows that will be shown.
    Rows with no indexed content (indexer context_limits = 0) and documents
    with no usable sections simply don't appear in the result. Keyed by entry
    rather than path, because every record in a dataset file shares its path;
    callers pass only document rows, since a record has no sections.
    """
    if not keys:
        return {}
    placeholders = ",".join("?" * len(keys))
    out: dict[str, str] = {}
    for row in conn.execute(
        f"SELECT entry_key, name, content FROM corpus_fts WHERE entry_key IN ({placeholders})",
        list(keys),
    ):
        manifest = _section_manifest(row["content"] or "", lead_title=row["name"])
        if manifest:
            out[row["entry_key"]] = manifest
    return out


# ---------------------------------------------------------------------------
# Runaway guards
# ---------------------------------------------------------------------------

class _QueryGuard:
    """Aborts a SQLite query that overruns a wall-clock deadline.

    Installed via Connection.set_progress_handler: SQLite invokes it every
    _PROGRESS_STEPS VM instructions and aborts the running statement when it
    returns non-zero. `fired` lets the caller tell a timeout abort (surfaced as
    OperationalError "interrupted") apart from a genuine SQL error.
    """

    def __init__(self, seconds: float):
        self._deadline = time.monotonic() + seconds
        self.seconds = seconds
        self.fired = False

    def __call__(self) -> int:
        if time.monotonic() > self._deadline:
            self.fired = True
            return 1
        return 0


def _install_query_guard(conn: sqlite3.Connection) -> _QueryGuard:
    """Attach a wall-clock deadline guard to a connection and return it."""
    guard = _QueryGuard(_QUERY_TIMEOUT_S)
    conn.set_progress_handler(guard, _PROGRESS_STEPS)
    return guard


def _check_limit(limit: int) -> str | None:
    """Validate `limit` against the runaway ceiling.

    Returns an error string to hand straight back to the caller, or None when
    acceptable. The message names the constant and file so the cap is easy to
    locate and tune if it ever fires on legitimate use.
    """
    if limit < 1:
        return f"[!] limit must be >= 1 (got {limit})."
    if limit > _MAX_LIMIT:
        return (
            f"[!] limit {limit} exceeds the safety ceiling of {_MAX_LIMIT}. "
            f"This guard catches runaway calls; if you genuinely need more, "
            f"raise _MAX_LIMIT in {Path(__file__).name}."
        )
    return None


# ---------------------------------------------------------------------------
# Retrieval lanes — each returns result rows keyed by rowid
# ---------------------------------------------------------------------------

# Columns selected for display. Shared by both lanes so formatting is uniform.
# The fts lane adds a `preview` from snippet(); the vector lane derives one from
# a content prefix (no matched terms to highlight).
_DISPLAY_COLS = """
    f.rowid AS rowid, f.path AS path, f.name AS name, f.keywords AS keywords,
    f.description AS description,
    COALESCE(m.doc_type, '')            AS doc_type,
    COALESCE(m.missing_name, 0)         AS missing_name,
    COALESCE(m.missing_keywords, 0)     AS missing_keywords,
    COALESCE(m.missing_description, 0)  AS missing_description,
    COALESCE(m.missing_type, 0)         AS missing_type,
    f.entry_key                         AS entry_key,
    COALESCE(m.representation, '')      AS representation,
    COALESCE(m.authority, '')           AS authority,
    COALESCE(m.source_path, '')         AS source_path,
    COALESCE(m.source_json, '')         AS source_json
"""


def _fts_lane(conn, match_expr, subquery_filters, subquery_params, limit, ties=""):
    """Lexical BM25 lane. Returns ordered list of row dicts with a `preview`
    (highlighted snippet) and `rank` (bm25; more negative = better). `ties` adds a second sort key."""
    where_clause = "WHERE corpus_fts MATCH ?"
    if subquery_filters:
        where_clause += "\n  AND " + "\n  AND ".join(subquery_filters)
    cur = conn.execute(
        f"""
        SELECT {_DISPLAY_COLS},
            snippet(corpus_fts, 5, '**', '**', '...', 24) AS preview,
            {_BM25_WEIGHTS} AS rank
        FROM corpus_fts f
        LEFT JOIN corpus_meta m ON f.entry_key = m.entry_key
        {where_clause}
        ORDER BY rank{ties}
        LIMIT ?
        """,
        [match_expr] + subquery_params + [limit],
    )
    return [dict(r) for r in cur.fetchall()]


def _vector_lane(conn, query_vec, limit):
    """Semantic K-NN lane over corpus_vec. Returns ordered (rowid, distance)
    pairs — metadata is fetched separately so we don't carry a join through
    the K-NN query (sqlite-vec's join + k constraint footgun)."""
    serialized = embedding.serialize(query_vec)
    rows = conn.execute(
        """
        SELECT rowid, distance
        FROM corpus_vec
        WHERE embedding MATCH ? AND k = ?
        ORDER BY distance
        """,
        (serialized, limit),
    ).fetchall()
    return [(r["rowid"], r["distance"]) for r in rows]


def _fetch_display(conn, rowids, subquery_filters, subquery_params):
    """Fetch display metadata for a set of rowids, honouring structured filters.

    Returns {rowid: row_dict}. `preview` is derived from a content prefix since
    vector hits have no matched terms to highlight. Filters are applied here so
    vector-only candidates respect type/missing/category just like fts hits.
    """
    if not rowids:
        return {}
    placeholders = ",".join("?" * len(rowids))
    where = f"WHERE f.rowid IN ({placeholders})"
    if subquery_filters:
        where += "\n  AND " + "\n  AND ".join(subquery_filters)
    cur = conn.execute(
        f"""
        SELECT {_DISPLAY_COLS},
            substr(f.content, 1, 240) AS preview
        FROM corpus_fts f
        LEFT JOIN corpus_meta m ON f.entry_key = m.entry_key
        {where}
        """,
        list(rowids) + subquery_params,
    )
    out = {}
    for r in cur.fetchall():
        d = dict(r)
        # Collapse whitespace in the raw content prefix for a tidy one-liner.
        if d.get("preview"):
            d["preview"] = " ".join(d["preview"].split())
        out[d["rowid"]] = d
    return out


def _rrf_fuse(fts_rows, vec_pairs, limit, vec_meta):
    """Reciprocal Rank Fusion of the two lanes.

    Each rowid scores sum(1 / (_RRF_K + rank)) over the lists it appears in,
    rewarding documents both lanes rank well. Returns ordered list of
    (row_dict, score), trimmed to `limit`, preferring the fts row dict (it
    carries a highlighted snippet) and falling back to vec_meta otherwise.
    """
    scores: dict[int, float] = {}
    fts_by_id = {r["rowid"]: r for r in fts_rows}
    for rank, r in enumerate(fts_rows, start=1):
        rid = r["rowid"]
        scores[rid] = scores.get(rid, 0.0) + 1.0 / (_RRF_K + rank)
    for rank, (rid, _dist) in enumerate(vec_pairs, start=1):
        scores[rid] = scores.get(rid, 0.0) + 1.0 / (_RRF_K + rank)

    ordered = sorted(scores, key=lambda rid: -scores[rid])
    result = []
    for rid in ordered:
        row = fts_by_id.get(rid) or vec_meta.get(rid)
        if row is None:
            # Candidate dropped by a structured filter during metadata fetch.
            continue
        result.append((row, scores[rid]))
        if len(result) >= limit:
            break
    return result


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

_VIA = "Source (via row reference): "


def _anchor_text(src) -> str:
    anchors = src.get("anchors") if isinstance(src, dict) else None
    return " #" + ", #".join(str(v) for v in anchors.values()) if isinstance(anchors, dict) and anchors else ""


def _row_text(rows) -> str:
    """'row line 7' or 'row lines 6–7, 9': sorted lines, consecutive runs compacted."""
    runs = []
    for n in rows:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    text = ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in runs)
    return f"row line{'s' if len(rows) > 1 else ''} {text}"


def _inherited(source_json):
    """The via_row_refs list of a record whose provenance is inherited from table rows, else None."""
    try:
        src = json.loads(source_json or "null")
    except ValueError:
        return None
    via = src.get("via_row_refs") if isinstance(src, dict) else None
    return via if isinstance(via, list) and via else None

def _format_results(query, header_suffix, scored_rows, score_label, manifests=None, system=None):
    """Render scored result rows into the text block returned to the client.

    scored_rows: list of (row_dict, score_float). score_label tags the score
    so the meaning (bm25 / similarity / rrf) is visible. manifests maps
    entry_key -> section manifest for the documents big enough to be worth
    splitting; a trailing hint points at get_section only when at least one hit
    has one. Module hits (system set) also carry their entry key, module,
    representation, authority and source; corpus hits are printed exactly as
    before the module databases existed.
    """
    if not scored_rows:
        return f"No results for: {query}{header_suffix}"

    lines = [f"Found {len(scored_rows)} result(s) for: {query}{header_suffix}", ""]
    records = False
    for i, (row, score) in enumerate(scored_rows, 1):
        lines.append(f"{i}. [{row.get('score_label', score_label)}: {score:.2f}] {row['path']}")
        body, is_record = _hit_lines(row, system, manifests)
        lines += body
        records = records or is_record
        lines.append("")

    hidden = _hidden_exact_names([row for row, _ in scored_rows])
    if hidden:
        lines.append(f"(+{hidden} more with exactly this name, not shown. Raise limit, or narrow with a filter.)")
    if manifests:
        lines.append(
            "(~N = estimated tokens. For the files listing Sections, "
            "get_section(path, heading) returns one section instead of the "
            "whole file.)"
        )
    if records:
        lines.append(f"(Records: get_system_record(system=\"{system}\", entry_key=\"...\") returns the whole "
                     "structured record with its source. Never read stats from a Match line.)")
    return "\n".join(lines)


def _hit_lines(row, system, manifests) -> tuple:
    """(the lines of one hit after its numbered first line, whether it is a dataset record). Shared by the single
    search and the chain search, so a hit reads the same in both."""
    lines = []
    records = False
    if system and row.get("representation"):
        lines.append(f"   Entry: {row['entry_key']}  [{system} · {row['representation']} · {row['authority']}]")
        via = _inherited(row.get("source_json"))
        if via:
            first, more = via[0], len(via) - 1
            extra = f" (+{more} more table{'s' if more > 1 else ''})" if more else ""
            lines.append(f"   {_VIA}{first['source'].get('file', '?')}{_anchor_text(first['source'])} — "
                         f"{_row_text(first['rows'])}{extra}")
        elif row.get("source_path") or row.get("source_json"):
            anchors = ""
            try:
                src = json.loads(row.get("source_json") or "null")
                if isinstance(src, dict) and isinstance(src.get("anchors"), dict):
                    anchors = " #" + ", #".join(f"{v}" for v in src["anchors"].values())
            except ValueError:
                pass
            lines.append(f"   Source: {row.get('source_path') or '?'}{anchors}")
        records = row["representation"] == "dataset"
    if row.get("name"):
        lines.append(f"   Name: {row['name']}")
    if row.get("exact_names"):
        lines.append("   Exact name match")
    if row.get("keywords"):
        lines.append(f"   Keywords: {row['keywords']}")
    if row.get("description"):
        lines.append(f"   Description: {row['description']}")
    if row.get("doc_type"):
        lines.append(f"   Type: {row['doc_type']}")
    missing_parts = [
        field for field in ("name", "keywords", "description", "type")
        if row.get(f"missing_{field}")
    ]
    if missing_parts:
        lines.append(f"   Missing: {', '.join(missing_parts)}")
    if row.get("preview"):
        lines.append(f"   Match: {' '.join(row['preview'].split())}")
    manifest = (manifests or {}).get(row["entry_key"])
    if manifest:
        lines.append(f"   Sections: {manifest}")
    return lines, records


@mcp.tool()
def search_corpus(
    query: str,
    limit: int = 10,
    mode: str = "fts",
    category_filter: str | None = None,
    type_filter: str | None = None,
    missing_filter: str | None = None,
    show_sections: bool = True,
    system: str | None = None,
    representation_filter: str | None = None,
    campaign: str | None = None,
    chain: str | None = None,
    per_layer: int | None = None,
) -> str:
    """Ranked search over the worldbuilding corpus, over one game-system module's rules, or over a rules chain.

    Modes:
        "fts"    (default) full-text BM25. Exact terms, FTS5 query syntax, fast.
        "vector" semantic K-NN — finds documents close in meaning even with no
                 shared words ("supply lines collapsed" ~ "logistics broke
                 down"). Query is free text, not FTS5 syntax.
        "hybrid" fuses fts + vector with Reciprocal Rank Fusion — best general
                 recall; rewards documents both lanes agree on.

    With system, campaign or chain, a query that is just a name (plain words, or one "quoted phrase") lists the rows
    with exactly that name first, marked "Exact name match" ("fts" and "hybrid" only).

    If vector/hybrid is requested but the embedding deps or the corpus_vec table
    aren't present, the search falls back to fts and says so in the output.

    Query syntax (fts / hybrid lexical lane):
        Kestrel                    - single term (porter stem)
        Kestrel security           - both words present (implicit AND)
        Kestrel OR Vance           - either term
        "Autumn Accord"            - exact phrase (wrap in double quotes)
        petition NOT rejected      - boolean exclusion
        transform*                 - prefix match
    (Vector lane treats the query as plain text; FTS operators are ignored there.)

    Args:
        query: Search expression (see syntax above).
        limit: Max results. Default 10.
        mode: "fts" | "vector" | "hybrid". Default "fts".
        category_filter: Path-segment filter — matches any single segment of a
            file's corpus-relative path (e.g. "Factions", "Locations").
        type_filter: Exact match against the type: frontmatter field. "image"
            finds images, searchable by the generation prompt stored in them.
        missing_filter: Find files where a frontmatter field is absent or empty.
            One of: name, keywords, description, type.
        show_sections: Add a `Sections:` line to hits that are large enough to
            be worth splitting, listing each section and its rough token cost.
            Feed one of those headings to get_section to read just that part
            instead of the whole file. Default True; turn it off if you intend
            to read the full documents anyway.
        system: A registered game-system module id (e.g. "eclipsephase") to
            search that module's own database instead of the corpus. Hits then
            show each row's entry key, module, representation and authority.
            Omit it to search the corpus. index_status lists what is registered.
        representation_filter: With `system` only. One representation, or a
            comma list, of "verbatim" (the source text — authoritative),
            "compact" (condensed rules — derived; where they disagree, the
            verbatim source wins) and "dataset" (structured records — fetch one
            whole with get_system_record, never read stats from a Match line).
            Dataset records are full-text only: mode="vector" over datasets alone
            returns nothing, by design. With campaign or chain it applies to every
            searched layer.
        campaign: A campaign folder name: search that campaign's rules chain (its
            Campaign_Profile.md `chain`), layer by layer. Or instead:
        chain: Layer names, lowest first, comma-separated (e.g. "basesys,house").
            A chain search queries each indexed layer's own database with its own
            ranking and groups the hits by layer, most specific first; raw scores
            are never compared across layers, so none are shown. The header reports
            the resolved chain, each layer's role, build and freshness, the snapshot
            token, the adaptation profile and sidecars, and how many hits each layer
            gave. Every hit carries the relations that layers have DECLARED about it,
            with their status — or "no override recorded", which is not a claim that
            it governs — and a Fetch line naming its module and build. Layers declared
            loaded are listed but not searched. It refuses, searching nothing, when
            the chain cannot be searched as declared (index_status(campaign=... |
            chain=...) shows the same resolution). Give at most one of system,
            campaign and chain.
        per_layer: With campaign or chain only: the most hits one layer may give.
            Default min(5, limit). `limit` stays the total cap. Each layer with a
            hit gets at least one slot; when limit is smaller than the number of
            layers with hits, the search refuses and names the smallest limit that
            covers them all.

    Returns:
        Formatted ranked results, a 'no results' message, or an error string.
    """
    if sum(x is not None for x in (campaign, chain)) + bool(system) > 1:
        return "[!] Give at most one of system, campaign or chain."
    if campaign is not None or chain is not None:
        return _chain_search(query, limit, per_layer, mode, category_filter, type_filter, missing_filter,
                             show_sections, representation_filter, campaign, chain)
    if per_layer is not None:
        return "[!] per_layer needs campaign or chain: it caps each layer of a chain search."
    db_path, reps = DB_PATH, None
    if representation_filter is not None and not system:
        return "[!] representation_filter needs a system — the corpus has no representations."
    if system:
        db_path, _entry, err = _resolve_system(system)
        if err:
            return err
        system = system.strip()
        if representation_filter is not None:
            reps, err = _parse_representations(representation_filter)
            if err:
                return err
    elif not DB_PATH.exists():
        rebuild_path = DB_PATH.parent / "build_indexes.py"
        return (
            f"[!] Search index not found at {DB_PATH}.\n"
            f"Run: python {rebuild_path}"
        )

    mode = (mode or "fts").lower().strip()
    if mode not in ("fts", "vector", "hybrid"):
        return f"[!] Invalid mode: '{mode}'. Valid values: fts, vector, hybrid"

    limit_err = _check_limit(limit)
    if limit_err:
        return limit_err

    # Validate missing_filter before touching the DB
    _valid_missing = {"name", "keywords", "description", "type"}
    if missing_filter:
        _field = missing_filter.lower().strip()
        if _field not in _valid_missing:
            return (
                f"[!] Invalid missing_filter: '{missing_filter}'. "
                f"Valid values: {', '.join(sorted(_valid_missing))}"
            )

    match_expr, subquery_filters, subquery_params, vec_filters, vec_params = _filters(
        query, category_filter, type_filter, missing_filter, reps)

    # Header suffix listing active filters
    suffixes = _filter_suffixes(category_filter, type_filter, missing_filter, reps)
    if system:
        suffixes.insert(0, f"system: {system}")

    # Dataset rows carry no vectors. Say so rather than returning a silent empty list, or falling back.
    dataset_only = bool(reps) and set(reps) == {"dataset"}
    if mode == "vector" and dataset_only:
        return (f"No vector-eligible rows for: {query} [system: {system}, representation: dataset] — dataset "
                f"records are indexed for full-text search only. Use mode=\"fts\" or \"hybrid\".")
    fallback_note = ""
    # Hybrid over datasets alone IS the lexical lane: go straight to it, without embedding the query, so a broken
    # or absent model cannot defeat a result that never needed it.
    if mode == "hybrid" and dataset_only:
        mode = "fts"
        fallback_note = "dataset records are full-text only - lexical lane"

    exact_names = bool(system) and mode != "vector"        # the mode ASKED FOR: a vector request stays one on fallback
    needs_vectors = mode in ("vector", "hybrid")
    if needs_vectors and not embedding.AVAILABLE:
        fallback_note = "vector lane unavailable (deps not installed) - using fts"
        mode = "fts"
        needs_vectors = False

    conn = None
    guard = None
    try:
        if system:                          # a module: containment enforced at the open itself
            conn, refused = _open_module(db_path, system, load_vectors=needs_vectors, verb="search")
            if refused:
                return refused
        else:
            conn = _open_readonly(load_vectors=needs_vectors, db_path=db_path)
        schema_err = _schema_error(conn)
        if schema_err:
            return schema_err
        guard = _install_query_guard(conn)

        if needs_vectors and not _has_vector_table(conn):
            fallback_note = "index has no vector table (rebuild to enable) - using fts"
            mode = "fts"
            needs_vectors = False

        scored, score_label = _run_lanes(conn, mode, query, match_expr, subquery_filters, subquery_params,
                                         vec_filters, vec_params, limit, exact_names, guard)

        # Must happen before the connection closes; only touches displayed rows.
        manifests = (
            _fetch_manifests(conn, [r["entry_key"] for r, _ in scored if r.get("representation") != "dataset"])
            if show_sections else {}
        )

    except sqlite3.OperationalError as e:
        if guard is not None and guard.fired:
            return (
                f"[!] Search aborted: query exceeded the {_QUERY_TIMEOUT_S:.0f}s "
                f"timeout guard — likely a pathological query, not a normal search. "
                f"If this trips on legitimate use, raise _QUERY_TIMEOUT_S in "
                f"{Path(__file__).name}."
            )
        return (
            f"[!] Search error: {e}\n\n"
            "Hint: FTS5 has special syntax. Wrap problematic terms in double "
            'quotes (e.g. "Kestrel\'s") or use prefix matching (Kestrel*).'
        )
    except Exception as e:
        return f"[!] Unexpected error: {e}"
    finally:
        if conn:
            conn.close()

    # Header: mode (when not plain fts) + filters + any fallback note
    header_bits = [] if (mode == "fts" and not fallback_note) else [f"mode: {mode}"]
    header_bits += suffixes
    if fallback_note:
        header_bits.append(fallback_note)
    header_suffix = f" [{', '.join(header_bits)}]" if header_bits else ""

    return _format_results(query, header_suffix, scored, score_label, manifests, system=system)


def _filters(query, category_filter, type_filter, missing_filter, reps) -> tuple:
    """(match_expr, subquery_filters, subquery_params, vec_filters, vec_params) for one search, shared by the single
    search and every layer of a chain search. missing_filter must already be validated."""
    # FTS5 MATCH expression — category stays here; type/missing use SQL below
    conditions = []
    if category_filter:
        cat_clean = category_filter.strip().replace('"', '""')
        conditions.append(f'category:"{cat_clean}"')
    conditions.append(_wrap_query(query))
    match_expr = " AND ".join(conditions)

    # Structured field filters as IN-subqueries against corpus_meta (avoids an
    # FTS5 quirk where non-MATCH WHERE clauses on joined tables are dropped).
    # Reused by both lanes so vector hits respect the same filters.
    subquery_filters: list[str] = []
    subquery_params: list = []
    if type_filter:
        subquery_filters.append(
            "f.entry_key IN (SELECT entry_key FROM corpus_meta WHERE doc_type = ?)"
        )
        subquery_params.append(type_filter.strip())
    if missing_filter:
        field = missing_filter.lower().strip()
        subquery_filters.append(
            f"f.entry_key IN (SELECT entry_key FROM corpus_meta WHERE missing_{field} = 1)"
        )
    if reps:
        subquery_filters.append(
            f"f.entry_key IN (SELECT entry_key FROM corpus_meta WHERE representation IN "
            f"({', '.join('?' * len(reps))}))"
        )
        subquery_params.extend(reps)
    # category_filter is enforced via the FTS MATCH expr for the lexical lane;
    # for the vector lane we add an equivalent path-segment check at fetch time.
    vec_filters = list(subquery_filters)
    vec_params = list(subquery_params)
    if category_filter:
        vec_filters.append("instr('/' || f.category || '/', ?) > 0")
        vec_params.append("/" + category_filter.strip() + "/")
    return match_expr, subquery_filters, subquery_params, vec_filters, vec_params


def _filter_suffixes(category_filter, type_filter, missing_filter, reps) -> list:
    suffixes = []
    if category_filter:
        suffixes.append(f"category: {category_filter}")
    if type_filter:
        suffixes.append(f"type: {type_filter}")
    if missing_filter:
        suffixes.append(f"missing: {missing_filter}")
    if reps:
        suffixes.append(f"representation: {', '.join(reps)}")
    return suffixes


def _run_lanes(conn, mode, query, match_expr, subquery_filters, subquery_params, vec_filters, vec_params,
               limit, exact_names=False, guard=None) -> tuple:
    """(scored rows, score label) from ONE open database, in its own ranking. A chain search calls this once per
    layer and never compares the scores it returns across layers. exact_names (off unless the caller says so: the
    corpus shares this function) puts rows named exactly what the query says first, within the search's own deadline,
    `guard`; a vector lane ignores it."""
    exact = None
    if exact_names and mode != "vector":
        exact = _exact_name_rows(conn, query, match_expr, subquery_filters, subquery_params, limit)

    if mode == "fts":
        # When rows with the exact name fill the whole list, nothing from the ordinary one can appear.
        scored = [] if exact and len(exact[0]) >= limit else [
            (r, abs(r["rank"]))
            for r in _fts_lane(conn, match_expr, subquery_filters, subquery_params, limit)
        ]
        score_label = "score"

    elif mode == "vector":
        query_vec = embedding.embed_query(query)
        pairs = _vector_lane(conn, query_vec, limit * _OVERSAMPLE)
        meta = _fetch_display(conn, [rid for rid, _ in pairs], vec_filters, vec_params)
        scored = []
        for rid, dist in pairs:
            if rid in meta:  # survived filters
                similarity = max(0.0, 1.0 - dist / 2.0)  # L2 on unit vectors -> 0..1
                scored.append((meta[rid], similarity))
            if len(scored) >= limit:
                break
        score_label = "similarity"

    else:  # hybrid
        fts_rows = _fts_lane(
            conn, match_expr, subquery_filters, subquery_params, limit * _OVERSAMPLE
        )
        query_vec = embedding.embed_query(query)
        vec_pairs = _vector_lane(conn, query_vec, limit * _OVERSAMPLE)
        # Fetch metadata for vector-only candidates (fts rows already have it),
        # applying filters so they match the lexical lane's constraints.
        fts_ids = {r["rowid"] for r in fts_rows}
        vec_only_ids = [rid for rid, _ in vec_pairs if rid not in fts_ids]
        vec_meta = _fetch_display(conn, vec_only_ids, vec_filters, vec_params)
        scored = _rrf_fuse(fts_rows, vec_pairs, limit, vec_meta)
        score_label = "rrf"

    if exact is not None:
        _check_deadline(guard)
        if exact[0]:
            scored = _exact_names_first(*exact, scored, limit)
    return scored, score_label


# ---------------------------------------------------------------------------
# Chain search (chain-aware search, stage 3)
# ---------------------------------------------------------------------------

def _snapshot_generation(db: str) -> tuple:
    """(its real path, None) when a snapshot's generation file still resolves inside index/systems, with links and
    junctions followed; otherwise (None, why). Called at the open itself, and again once the file is open. The rule
    is system_index.contained_real, the one check_publication applies too."""
    real, why = system_index.contained_real(Path(db), SYSTEMS_DIR)
    return (real, None) if real is not None else (None, f"it {why}")


def _chain_search(query, limit, per_layer, mode, category_filter, type_filter, missing_filter, show_sections,
                  representation_filter, campaign, chain) -> str:
    """search_corpus(campaign=... | chain=...). Resolves the chain once (rules_chain.resolve: ONE registry
    snapshot), opens every indexed layer's generation from that snapshot, checks each database still is the build
    the snapshot named, and only then queries — so a chain search never mixes builds, and never switches to a
    generation published after it resolved. Refuses, searching nothing, when the chain cannot be searched as
    declared, a snapshot database has gone, or limit cannot cover every layer with a hit (refinement A)."""
    mode = (mode or "fts").lower().strip()
    if mode not in ("fts", "vector", "hybrid"):
        return f"[!] Invalid mode: '{mode}'. Valid values: fts, vector, hybrid"
    limit_err = _check_limit(limit)
    if limit_err:
        return limit_err
    if per_layer is None:
        per_layer = min(5, limit)
    if isinstance(per_layer, bool) or not isinstance(per_layer, int) or per_layer < 1:
        return f"[!] per_layer must be a whole number >= 1 (got {per_layer!r})."
    if per_layer > _MAX_LIMIT:
        return f"[!] per_layer {per_layer} exceeds the safety ceiling of {_MAX_LIMIT} (_MAX_LIMIT)."
    _valid_missing = {"name", "keywords", "description", "type"}
    if missing_filter and missing_filter.lower().strip() not in _valid_missing:
        return (f"[!] Invalid missing_filter: '{missing_filter}'. "
                f"Valid values: {', '.join(sorted(_valid_missing))}")
    reps = None
    if representation_filter is not None:
        reps, err = _parse_representations(representation_filter)
        if err:
            return err

    res, err = _resolve_chain(campaign, chain, "Chain search")
    if err:
        return err
    import rules_chain
    head = _chain_lines(res)
    if res.refused:
        return "\n".join([f"No search was run for: {query}", ""] + head)

    suffixes = _filter_suffixes(category_filter, type_filter, missing_filter, reps)
    dataset_only = bool(reps) and set(reps) == {"dataset"}
    if mode == "vector" and dataset_only:
        return (f"No vector-eligible rows for: {query} [representation: dataset] — dataset records are indexed for "
                f"full-text search only. Use mode=\"fts\" or \"hybrid\".")
    exact_names = mode != "vector"                  # the mode ASKED FOR: a vector request stays one on fallback
    notes = []
    if mode == "hybrid" and dataset_only:
        mode = "fts"
        notes.append("dataset records are full-text only - lexical lane")
    if mode in ("vector", "hybrid") and not embedding.AVAILABLE:
        notes.append("vector lane unavailable (deps not installed) - using fts")
        mode = "fts"
    header = f"Chain search for: {query} [" + ", ".join([f"mode: {mode}"] + suffixes + notes) + "]"

    searched = [l for l in res.layers if l.role == rules_chain.ROLE_INDEXED]       # chain order, lowest first
    if not searched:
        return "\n".join([header, ""] + head + ["", "Nothing was searched: no layer in this chain is indexed "
                                                "(a layer declared loaded is never searched)."])
    order = list(reversed(searched))                                                # most specific first
    filters = _filters(query, category_filter, type_filter, missing_filter, reps)
    builds = {l.module: l.build_id for l in searched}
    chain_modules = [l.module for l in res.layers if l.module]
    conns, results, lane_notes = {}, {}, {}
    guard = _QueryGuard(_QUERY_TIMEOUT_S)          # one deadline for the whole chain, not one per layer
    try:
        # Open every layer from the snapshot BEFORE querying any: a database that has gone, or is not the build the
        # snapshot named, refuses the whole search. Nothing is ever re-resolved against a newer registry.
        for l in searched:
            # Containment is enforced HERE, at the open, not only when the snapshot was resolved: a generation that
            # has since become a link leading out of index/systems is never opened. Re-checked once open, before
            # anything is read, so a swap during the open is refused too.
            real, why = _snapshot_generation(l.db)
            row = None
            if real is not None:
                try:
                    conn = _open_readonly(load_vectors=mode != "fts", db_path=real, generation=True)
                    conns[l.module] = conn
                    if _snapshot_generation(l.db)[0] != real:
                        why = "it changed while being opened, so nothing was read from it"
                    else:
                        row = conn.execute("SELECT build_id, module, schema_version FROM db_info LIMIT 1").fetchone()
                        why = "it is no longer that build"
                except sqlite3.Error as e:
                    row, why = None, f"it can no longer be opened ({e})"
            if row is None or (row["build_id"], row["module"], row["schema_version"]) != (l.build_id, l.module,
                                                                                          l.schema):
                return "\n".join([f"No search was run for: {query}", "",
                                  f"[!] Chain search refused — the database the snapshot named for {l.module} "
                                  f"(build {l.build_id}) changed after the chain was resolved: {why}. The layer was "
                                  f"rebuilt or removed meanwhile; search again (index_status shows the new build).",
                                  ""] + head)
            conn.set_progress_handler(guard, _PROGRESS_STEPS)
        declarations = []
        for l in searched:                                                         # chain order
            if l.schema == system_index.SCHEMA_LAYERED:
                declarations += rules_chain.read_declarations(conns[l.module], l.module)
        inside, outside = rules_chain.scope(declarations, chain_modules)

        for l in order:
            conn, lane_mode, lane_filters = conns[l.module], mode, filters
            if lane_mode != "fts" and not _has_vector_table(conn):
                lane_mode = "fts"
                lane_notes[l.module] = "no vector table - fts"
                if mode == "vector":
                    # A vector query is natural language, not FTS syntax (audit C2, 2026-11-15): handed to FTS as
                    # written, an apostrophe aborted the WHOLE chain search with an fts5 syntax error, and plain
                    # text became an implicit AND that usually matched nothing. This layer is searched for any of
                    # the query's words instead, each quoted, and says so.
                    words = _query_words(query)
                    if not words:
                        lane_notes[l.module] = "no vector table, and the query has no words to match lexically"
                        results[l.module] = []
                        continue
                    lane_filters = _filters(words, category_filter, type_filter, missing_filter, reps)
                    lane_notes[l.module] = "no vector table - fts on any of the query's words"
            results[l.module] = _run_lanes(conn, lane_mode, query, *lane_filters, per_layer + 1, exact_names, guard)[0]
        counts = [min(len(results[l.module]), per_layer) for l in order]
        slots, need = rules_chain.allocate(counts, limit, per_layer)
        given = dict(zip([l.module for l in order], slots or counts))
        coverage = []
        for l in reversed(res.layers):                                             # every layer, most specific first
            if l.role == rules_chain.ROLE_LOADED:
                coverage.append(f"    {l.module}: not searched (declared loaded) — its content, and any change to "
                                f"it, are invisible to this search")
                continue
            note = f" ({lane_notes[l.module]})" if l.module in lane_notes else ""
            if slots is None:
                coverage.append(f"    {l.module}: {'has hits' if given[l.module] else 'no hits'}{note}")
            else:
                more = ", more matched" if len(results[l.module]) > given[l.module] else ""
                coverage.append(f"    {l.module}: {given[l.module]} hit(s) shown{more}{note}")
        if slots is None:
            return "\n".join([f"No results were returned for: {query}", "",
                              f"[!] Chain search refused — {need} searched layers have hits, but limit is {limit}: "
                              f"one hit from each cannot be shown within the cap, and no matching layer is dropped "
                              f"silently. Search again with limit={need} or more (or narrow the query).",
                              "  Layers with hits (most specific first):"] + coverage)

        shown = {l.module: results[l.module][:n] for l, n in zip(order, slots)}
        manifests = {}
        if show_sections:
            for l in order:
                manifests.update({(l.module, k): v for k, v in _fetch_manifests(
                    conns[l.module], [r["entry_key"] for r, _ in shown[l.module]
                                      if r.get("representation") != "dataset"]).items()})
        total = sum(slots)
        lines = [header, ""] + head
        lines.append("  Searched (most specific first; each layer ranked by its own database — scores are never "
                     "compared across layers, so none are shown):")
        lines += coverage
        lines.append(f"  Bounds:     limit {limit}, per_layer {per_layer}; {total} hit(s) shown")
        lines.append(f"  Relations:  {len(inside)} declaration(s) within this chain, {outside} outside it (ignored). "
                     f"Each is self-declared by its layer's author and reported as declared, never verified; search "
                     f"never decides which rule governs, and \"extended by\", \"added to by\", \"partitioned with\" "
                     f"and \"falls through\" never mean an entry is displaced.")
        if res.sidecars:
            lines.append("  Sidecars:   declared loaded and not searched — their content, and any change to them, are "
                         "invisible to this search.")
        if not total:
            lines += ["", f"No results for: {query} in any searched layer."]
        n = 0
        for idx, l in enumerate(order):
            higher = [h.module for h in order[:idx]]
            lines += ["", f"== {l.module} — {l.kind}, schema {l.schema}, build {l.build_id}: "
                          f"{len(shown[l.module])} hit(s)"]
            if l.freshness == "CHANGED":
                lines.append("   [!] SOURCES CHANGED since this build — its hits may not match the files")
            elif l.freshness.startswith("unknown"):
                lines.append(f"   [!] sources {l.freshness}")
            lines += [f"   [!] {note}" for note in l.notes]
            for rank, (row, _score) in enumerate(shown[l.module], 1):
                n += 1
                lines.append(f"{n}. {row['path']}  [{l.module} rank {rank}]")
                body, _rec = _hit_lines(row, l.module, {row["entry_key"]: manifests.get((l.module, row["entry_key"]))})
                lines += body
                rel = rules_chain.target_lines(l.module, row["entry_key"], inside, conns, builds, higher)
                lines.append(f"   Relations: {rel[0]}")
                lines += [f"              {x}" for x in rel[1:]]
                lines += [f"   Declares: {x}" for x in rules_chain.entry_lines(l.module, row["entry_key"], inside,
                                                                              conns, builds)]
                if row.get("representation") == "dataset":
                    lines.append(f"   Fetch: get_system_record(system=\"{l.module}\", entry_key=\"{row['entry_key']}\", "
                                 f"expected_build=\"{l.build_id}\")")
                else:
                    lines.append(f"   Fetch: get_section(path=\"{row['path']}\", system=\"{l.module}\", "
                                 f"expected_build=\"{l.build_id}\")")
            hidden = _hidden_exact_names([row for row, _ in shown[l.module]])
            if hidden:
                lines.append(f"   (+{hidden} more with exactly this name, not shown. Raise limit or per_layer, or "
                             f"narrow with a filter.)")
        if any(manifests.values()):
            lines += ["", "(~N = estimated tokens. For the files listing Sections, get_section(path, heading, system, "
                          "expected_build) returns one section instead of the whole file.)"]
        return "\n".join(lines)
    except (sqlite3.OperationalError, system_index.SystemIndexError) as e:
        # The guard is checked first, whichever error carried its interrupt: a read of a layer's relation tables
        # that the deadline aborts is a timeout, never a "broken" database.
        if guard.fired:
            return (f"[!] Search aborted: query exceeded the {_QUERY_TIMEOUT_S:.0f}s timeout guard — likely a "
                    f"pathological query, not a normal search. If this trips on legitimate use, raise "
                    f"_QUERY_TIMEOUT_S in {Path(__file__).name}.")
        if isinstance(e, system_index.SystemIndexError):
            # Resolution already refuses unreadable layer tables (so index_status reports them too); reaching this
            # means the tables broke between resolving the chain and reading them. The header still comes with it.
            return "\n".join([f"No search was run for: {query}", "", f"[!] Chain search refused — {e}", ""] + head)
        return (f"[!] Search error: {e}\n\n"
                "Hint: FTS5 has special syntax. Wrap problematic terms in double "
                'quotes (e.g. "Kestrel\'s") or use prefix matching (Kestrel*).')
    except Exception as e:
        # The single-system path has the same arm: an embedding model that cannot load, or a sqlite3.DatabaseError
        # that is not an OperationalError (a corrupt layer), must come back as a message, not a raw exception.
        if guard.fired:
            return (f"[!] Search aborted: query exceeded the {_QUERY_TIMEOUT_S:.0f}s timeout guard — likely a "
                    f"pathological query, not a normal search. If this trips on legitimate use, raise "
                    f"_QUERY_TIMEOUT_S in {Path(__file__).name}.")
        return f"[!] Unexpected error: {e}"
    finally:
        for c in conns.values():
            c.close()


@mcp.tool()
def get_section(path: str, heading: str | None = None, level: int = 2, system: str | None = None,
                expected_build: str | None = None) -> str:
    """Return one section of an indexed document instead of the whole file.

    Pairs with the `Sections:` line in search_corpus output: the search says
    which sections a hit has and roughly what each costs, this pulls the one
    that answers the question. A 30k-char reference document becomes the
    1.5k-char section you actually needed, with the prose intact — this trims
    by selection, it does not summarise or rewrite anything.

    Content comes from the search index, not the filesystem, so it reflects the
    last index build (check index_status) and `path` must be one that appears
    in search results.

    Args:
        path: Corpus-relative path exactly as printed by search_corpus
            (e.g. "World_Building/Locations/Old_Mill.md").
        heading: Section title. Matched loosely — case, spacing, and dash style
            are normalized, and a unique prefix or substring is enough
            ("supply cadence" finds "The Estate's Week — Supply Cadence").
            Omit it to list the document's sections without pulling any body.
        level: Heading depth to split on. 2 (##) by default; pass 3 to break a
            long section down into its subsections.
        system: A registered game-system module id, to read a document from that
            module's database (the path is module-relative, as its search hits
            print it). Documents only: a dataset file's records come from
            get_system_record.
        expected_build: With `system` only: the build id a chain search hit's
            Fetch line names. The document is served only from that build; if the
            module has been rebuilt since, the call refuses (search again) rather
            than answer from the new build. Omit it for the current build.

    Returns:
        The section text with a short provenance header, a section listing when
        `heading` is omitted or ambiguous, or an error string.
    """
    if expected_build is not None and not system:
        return "[!] expected_build needs a system: it pins one module database's build."
    db_path, doc_filter = DB_PATH, ""
    if system:
        db_path, _entry, err = _resolve_system(system, system_index.SUPPORTED_DEPENDENCY_SCHEMAS)
        if err:
            return err
        system = system.strip()
        if expected_build is not None:
            err = _expected_build_error(system, _entry, expected_build)
            if err:
                return err
        doc_filter = " AND COALESCE(m.representation, '') != 'dataset'"
    elif not DB_PATH.exists():
        rebuild_path = DB_PATH.parent / "build_indexes.py"
        return (
            f"[!] Search index not found at {DB_PATH}.\n"
            f"Run: python {rebuild_path}"
        )

    if level not in range(1, 7):
        return f"[!] Invalid level: {level}. Valid values: 1-6."

    # Normalize separators so a Windows-style path from a human still resolves;
    # the lookup below is an equality match against an indexed path, so nothing
    # outside the index is reachable regardless of what arrives here.
    wanted = (path or "").strip().replace("\\", "/").lstrip("/")
    if not wanted:
        return "[!] path is required — copy it from a search_corpus result."

    conn = None
    try:
        if system:                                          # a module: containment enforced at the open itself
            conn, open_err = _open_module(db_path, system)
            if open_err:
                return open_err
        else:
            conn = _open_readonly(db_path=db_path)
        schema_err = _schema_error(conn)
        if schema_err:
            return schema_err
        if expected_build is not None:
            build_err = _connection_build_error(conn, system, expected_build)
            if build_err:
                return build_err
        row = conn.execute(
            f"""
            SELECT f.path AS path, f.name AS name, f.content AS content,
                   COALESCE(m.doc_type, '') AS doc_type,
                   COALESCE(m.representation, '') AS representation,
                   COALESCE(m.authority, '') AS authority
            FROM corpus_fts f
            LEFT JOIN corpus_meta m ON f.entry_key = m.entry_key
            WHERE f.path = ?{doc_filter}
            """,
            (wanted,),
        ).fetchone()
        if row is None and system:
            is_dataset = conn.execute(
                "SELECT 1 FROM corpus_meta WHERE path = ? AND representation = 'dataset' LIMIT 1", (wanted,)
            ).fetchone()
            if is_dataset:
                return (f"[!] {wanted} is a dataset file in {system!r}, not a document. Find a record with "
                        f"search_corpus(system=\"{system}\", representation_filter=\"dataset\") and fetch it "
                        f"whole with get_system_record(system=\"{system}\", entry_key=\"...\").")
        if row is None:
            # Offer near misses on the basename — the usual cause is a path
            # retyped from memory rather than copied from a result.
            near = conn.execute(
                "SELECT path FROM corpus_fts WHERE path LIKE ? LIMIT 5",
                (f"%{wanted.rsplit('/', 1)[-1]}%",),
            ).fetchall()
            hint = (
                "\nDid you mean:\n  " + "\n  ".join(r["path"] for r in near)
            ) if near else "\nRun search_corpus first and copy the path from a result."
            return f"[!] Not in the index: {wanted}{hint}"
    except Exception as e:
        return f"[!] Could not read index: {e}"
    finally:
        if conn:
            conn.close()

    content = row["content"] or ""
    if not content.strip() and row["doc_type"] == "image":
        return f"[!] {wanted} is an image with no generation prompt stored in it, so only its filename is indexed."
    if not content.strip():
        return (
            f"[!] {wanted} is indexed by path only — no content stored. "
            f"The indexer's [context_limits] in indexer.cfg sets this file "
            f"type to 0 lines."
        )

    sections = _split_sections(content, level, lead_title=row["name"])
    if not sections:
        return (
            f"{wanted} has no level-{level} headings "
            f"(~{_est_tokens(content)} tok whole file). Try a different level, "
            f"or just read the file — at this size there is nothing to trim."
        )

    listing = "\n".join(f"  {t}  (~{_est_tokens(b)} tok)" for t, b in sections)

    if heading is None:
        return (
            f"{wanted} — {len(sections)} section(s) at level {level}, "
            f"~{_est_tokens(content)} tok whole file:\n{listing}\n\n"
            f"Call again with heading=\"...\" for one of them."
        )

    idx, candidates = _match_section(sections, heading)
    if idx is None:
        if candidates and len(candidates) < len(sections):
            options = "\n".join(f"  {t}" for t in candidates)
            return (
                f"[!] '{heading}' is ambiguous in {wanted} — it matches:\n"
                f"{options}"
            )
        return (
            f"[!] No section matching '{heading}' in {wanted}.\n"
            f"Sections at level {level}:\n{listing}"
        )

    title, body = sections[idx]
    provenance = f"{wanted} § {title}"
    if row["name"]:
        tag = f"{row['name']}, {row['doc_type']}" if row["doc_type"] else row["name"]
        provenance += f"  [{tag}]"
    if system and row["representation"]:
        provenance += f"  [{system} · {row['representation']} · {row['authority']}]"
    if expected_build is not None:
        provenance += f"  [build {expected_build.strip()}]"
    return (
        f"{provenance}  (~{_est_tokens(body)} of ~{_est_tokens(content)} tok)\n"
        f"{'-' * 60}\n"
        f"{body.rstrip()}\n"
    )


@mcp.tool()
def get_system_record(system: str, entry_key: str | None = None, dataset: str | None = None,
                      record_id: str | None = None, expected_build: str | None = None) -> str:
    """Fetch one whole structured record from a game-system module's datasets.

    Search finds a record; this returns it exactly — every field, and its whole
    source object with all anchors — so stats are never read out of a search
    snippet. Give exactly ONE selector form:

    Args:
        system: A registered game-system module id (e.g. "eclipsephase").
        entry_key: The record's key exactly as a search hit prints it
            ("rec:<dataset>/<id>"). Or instead:
        dataset: The dataset's declared name (the record's own `dataset` field,
            e.g. "morphs" — not necessarily its file name), together with
        record_id: the record's id within the module (e.g. "morph/flat").
        expected_build: The build id a chain search hit's Fetch line names. The
            record is served only from that build; if the module has been rebuilt
            since, the call refuses (search again) rather than answer from the new
            build. Omit it for the current build.

    Returns:
        The record as pretty JSON under a provenance header, or an error string.
    """
    db_path, _entry, err = _resolve_system(system, system_index.SUPPORTED_DEPENDENCY_SCHEMAS)
    if err:
        return err
    system = system.strip()
    if expected_build is not None:
        err = _expected_build_error(system, _entry, expected_build)
        if err:
            return err
    by_key = entry_key is not None and dataset is None and record_id is None
    by_pair = entry_key is None and dataset is not None and record_id is not None
    if not (by_key or by_pair):
        return "[!] Give exactly one selector: entry_key, or dataset together with record_id."

    conn = None
    try:
        conn, open_err = _open_module(db_path, system)      # containment enforced at the open itself
        if open_err:
            return open_err
        if expected_build is not None:
            build_err = _connection_build_error(conn, system, expected_build)
            if build_err:
                return build_err
        if by_key:
            row = conn.execute("SELECT * FROM corpus_meta WHERE entry_key = ?", (entry_key.strip(),)).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM corpus_meta WHERE representation = 'dataset' AND dataset = ? AND record_id = ?",
                (dataset.strip(), record_id.strip()),
            ).fetchone()
    except sqlite3.Error as e:
        return f"[!] Could not read the database for {system!r}: {e}"
    finally:
        if conn:
            conn.close()

    what = entry_key if by_key else f"{dataset}/{record_id}"
    if row is None:
        return f"[!] No record {what!r} in {system!r}. Search with representation_filter=\"dataset\" for its key."
    if row["representation"] != "dataset":
        return (f"[!] {what!r} is a {row['representation'] or 'corpus'} document, not a record — read it with "
                f"get_section(path=\"{row['path']}\", system=\"{system}\").")
    try:
        record = json.dumps(json.loads(row["payload"]), indent=2, ensure_ascii=False)
    except ValueError:
        record = row["payload"]
    via = _inherited(row["source_json"])
    if via:
        provenance = "\n".join(
            f"{_VIA}{t['source'].get('file', '?')}{_anchor_text(t['source'])} — {_row_text(t['rows'])}  "
            f"({t['index']})  {json.dumps(t['source'], ensure_ascii=False)}" for t in via)
    else:
        provenance = f"Source: {row['source_path'] or '?'}  {row['source_json'] or '(none recorded)'}"
    build = f" · build {expected_build.strip()}" if expected_build is not None else ""
    return (
        f"{row['entry_key']}  [{system} · dataset {row['dataset']} · {row['record_kind'] or 'record'} · "
        f"{row['authority']}{build}]\n"
        f"{provenance}\n"
        f"{'-' * 60}\n"
        f"{record}\n"
    )


def _read_build_history(limit: int = _HISTORY_RECENT_N) -> list[dict]:
    """Return up to `limit` most recent build records, newest last.

    Reads only the tail of the file, so cost is constant no matter how long the
    history grows. Returns [] for every failure mode — no file (the log postdates
    this index, or the corpus predates the log), unreadable, or garbage lines.
    A missing history is a normal state, not an error: index_status must still
    answer without it.
    """
    try:
        size = HISTORY_PATH.stat().st_size
        with HISTORY_PATH.open("rb") as fh:
            if size > _HISTORY_TAIL_BYTES:
                fh.seek(size - _HISTORY_TAIL_BYTES)
                fh.readline()          # discard the partial line seek landed in
            raw = fh.read().decode("utf-8", errors="replace")
    except Exception:
        return []

    records = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue               # a sheared or hand-edited line skips, silently
        if isinstance(obj, dict):
            records.append(obj)
    return records[-limit:]


def _describe_build(rec: dict) -> str:
    """One line describing a logged build: runtime, phase split, cache behaviour.

    "Cold" is derived here rather than read from the log, which stores only the
    raw signals — so this definition can be changed without invalidating rows
    already written.
    """
    runtime = rec.get("runtime_s")
    parts = [f"{runtime:.1f}s" if isinstance(runtime, (int, float)) else "unknown duration"]

    embedded, reused = rec.get("embedded_new"), rec.get("reused")
    if not rec.get("vector_lane_available") or rec.get("no_vectors_flag"):
        parts.append("no vector lane")
    elif isinstance(embedded, int) and isinstance(reused, int):
        cold = reused == 0 and embedded == rec.get("files_indexed")
        parts.append(
            "cold — every document re-embedded" if cold
            else f"warm — {embedded} embedded, {reused} reused from cache"
        )

    # The split is only informative when both phases actually ran; on a
    # --no-vectors build "embed 0.0s" is noise dressed up as a measurement.
    embed_s, fts_s = rec.get("embed_s"), rec.get("fts_s")
    if isinstance(fts_s, (int, float)) and isinstance(embed_s, (int, float)) and embed_s > 0:
        parts.append(f"fts {fts_s:.1f}s / embed {embed_s:.1f}s")
    elif isinstance(fts_s, (int, float)):
        parts.append(f"fts {fts_s:.1f}s")

    invocation = rec.get("invocation")
    if invocation:
        parts.append(f"via {invocation}")
    if rec.get("vector_failed"):
        parts.append("[!] vector lane FAILED")
    return ", ".join(parts)


def _history_lines(db_mtime: datetime.datetime) -> list[str]:
    """Build-history lines for index_status, or [] when there is no usable log."""
    # Module builds share the log; they must not enter the corpus's trend. Rows without a target predate them.
    records = [r for r in _read_build_history(_HISTORY_READ_N) if r.get("target", "corpus") == "corpus"]
    if not records:
        return []

    last = records[-1]
    lines = []

    # Only claim the last logged build produced this DB when the timestamps
    # agree. They can diverge legitimately — a --console run logs without
    # writing the DB, and a build against a different cfg writes a different DB
    # into the same log. Saying "last build" in those cases would reintroduce
    # exactly the confident-but-wrong number this log exists to prevent.
    matches_db = False
    try:
        logged = datetime.datetime.fromisoformat(last["timestamp"])
        if logged.tzinfo is not None:
            logged = logged.astimezone().replace(tzinfo=None)
        delta = abs((logged - db_mtime).total_seconds())
        matches_db = delta <= _HISTORY_MATCH_TOLERANCE_S
    except Exception:
        pass

    # Value column 18 matches the lines above it ("  Files indexed:  ", etc.);
    # the longer stale label overruns it rather than shifting the whole block.
    label = "  Last build:" if matches_db else "  Last logged build:"
    lines.append(f"{label.ljust(17)} {_describe_build(last)}")
    if not matches_db:
        lines.append(" " * 18 + "(does not match this index's timestamp — the "
                     "current index was built before the log existed, or by a "
                     "run that did not write this DB)")

    # Compare like with like. A host build reads the corpus off local disk; a
    # container build reads it across a bind mount, and the two differ by an
    # order of magnitude on the same corpus. Pooling them produces a median that
    # describes neither — so the trend is reported for the last build's own
    # invocation path, and says which one it is.
    invocation = last.get("invocation")
    runtimes = [r["runtime_s"] for r in records
                if isinstance(r.get("runtime_s"), (int, float))
                and r.get("invocation") == invocation][-_HISTORY_RECENT_N:]
    if len(runtimes) >= 3:
        via = f" via {invocation}" if invocation else ""
        lines.append(f"{'  Recent builds:'.ljust(17)} {len(runtimes)}{via}, "
                     f"{statistics.median(runtimes):.1f}s median, "
                     f"{min(runtimes):.1f}–{max(runtimes):.1f}s range")
    return lines


def _system_status(system: str) -> str:
    """Publication consistency, and — separately — source freshness, recomputed from the module's sources."""
    db, entry, err = _resolve_system(system)
    if err:
        return err
    system = system.strip()
    try:
        # The registry's recorded cfg path is NOT used: a tampered one could point anywhere. The Game_Systems tree,
        # searched by module id and confined to it, decides which config describes this module.
        cfg_path = system_index.find_cfg(_CORPUS_ROOT, system)
        if cfg_path is None:
            raise system_index.SystemIndexError(f"no Game_Systems/*/index.cfg declares {system!r}")
        cfg = system_index.load_system_cfg(cfg_path)
        now = system_index.source_fingerprint(cfg)
        freshness = ("unchanged since the build" if now == entry.get("source_fingerprint") else
                     f"CHANGED since the build — rebuild with build_indexes.py --system {system}")
    except (system_index.SystemIndexError, OSError) as e:
        freshness = f"unknown — could not recompute ({e})"
    counts = entry.get("counts") or {}
    return "\n".join([
        f"Module database status: {system}",
        f"  Database:       {db.name} (schema {entry.get('schema_version')})",
        f"  Build:          {entry.get('build_id')}, built {entry.get('built_at')}",
        f"  Rows:           " + ", ".join(f"{k} {v}" for k, v in counts.items()),
        f"  Publication:    consistent (the registry and the database name the same build)",
        f"  Sources:        {freshness}",
    ])


def _resolve_chain(campaign: str | None, chain: str | None, what: str = "Chain status") -> tuple:
    """(rules_chain.Resolution, None), or (None, error): the one resolution behind the chain status and the chain
    search, so the two can never disagree about a chain."""
    try:
        import rules_chain
    except ImportError as e:
        return None, f"[!] {what} is unavailable in this deployment ({e}); the image needs rules_chain.py."
    try:
        rules_cfg = load_cfg(RULES_CFG_PATH) if RULES_CFG_PATH.exists() else {}
    except Exception as e:                                   # an unreadable config refuses; it never means "none"
        return None, f"[!] Chain refused — the corpus config {RULES_CFG_PATH.name} cannot be read: {e}"
    return rules_chain.resolve(_CORPUS_ROOT, SYSTEMS_DIR.parent, rules_cfg, campaign=campaign, chain=chain), None


def _chain_status(campaign: str | None, chain: str | None) -> str:
    """index_status(campaign=... | chain=...): the resolved rules chain, read-only (rules_chain.resolve)."""
    res, err = _resolve_chain(campaign, chain)
    if err:
        return err
    return "\n".join(_chain_lines(res))


def _chain_lines(res) -> list:
    """The chain header: every effective input of a resolution, and why it refuses when it does."""
    import rules_chain
    what = (f"campaign {res.campaign}" + (f" ({res.profile})" if res.profile else "")
            if res.selector == "campaign" else "explicit chain")
    lines = []
    if res.refused:
        lines += [f"[!] Chain refused — {len(res.refusals)} problem(s); a chain search would not run:"]
        lines += [f"    - {r}" for r in res.refusals]
        lines += [""]
    lines += [f"Rules chain status: {what}"]
    if res.layers:
        lines += ["  Chain (lowest first): " + " -> ".join(l.module or l.given for l in res.layers),
                  "  Layers:"]
        for i, l in enumerate(res.layers, 1):
            name = l.module or l.given
            if l.role == rules_chain.ROLE_INDEXED:
                fresh = ("sources unchanged since the build" if l.freshness == "unchanged" else
                         "[!] SOURCES CHANGED since the build" if l.freshness == "CHANGED" else
                         f"[!] sources {l.freshness}")
                lines.append(f"    {i}. {name}: indexed — build {l.build_id}, schema {l.schema}, built {l.built_at}; "
                             f"{fresh}")
            elif l.role == rules_chain.ROLE_LOADED:
                lines.append(f"    {i}. {name}: {l.role} — {l.reason}")
            else:
                lines.append(f"    {i}. {name}: [!] MISSING — {l.reason}")
            lines += [f"       [!] {n}" for n in l.notes]
        lines.append(f"  Snapshot:   {res.token}  (the registry, read once; "
                     f"{sum(l.role == rules_chain.ROLE_INDEXED for l in res.layers)} indexed layer(s))")
        lines.append(f"  Adaptation: {res.adaptation.status}")
        if res.selector == "campaign":
            if res.sidecars:
                lines.append("  Sidecars (declared loaded, not searched):")
                lines += [f"    - {s.path or s.given}: " + (f"sha256 {s.sha256}" if s.exists else "[!] MISSING")
                          for s in res.sidecars]
            else:
                lines.append("  Sidecars:   none declared")
        lines.append("  Retrieval:  " + ("adaptation inputs current" if res.authoritative_inputs else
                                         "[!] NON-AUTHORITATIVE — the chain's adaptation inputs are not current"))
    if res.warnings:
        lines += ["  Warnings:"] + [f"    [!] {w}" for w in res.warnings]
    return lines


@mcp.tool()
def index_status(system: str | None = None, campaign: str | None = None, chain: str | None = None) -> str:
    """Report the current state of the search index, or of one game-system module's database, or of a rules chain.

    With `system`, reports that module's published build, its row counts, whether
    the registry and database agree, and — recomputed from the module's own files,
    not trusted from the build — whether its sources have changed since. Without
    it, reports the corpus and lists the registered module databases.

    With `campaign` (a campaign folder name) or `chain` (layer names, lowest first,
    comma-separated), reports how that rules chain resolves: each layer's role
    (indexed, declared loaded and not searched, or missing), build and source
    freshness, the database snapshot token, the adaptation profile's state and the
    declared sidecars — and why a chain search would refuse, when it would.
    Read-only; it searches nothing. Give at most one of system, campaign or chain.

    Returns the database path, total indexed files, vector-lane availability,
    and last-built timestamp. Useful for checking whether the index is stale or
    whether semantic search is available before relying on results.

    When build_indexes.py has logged builds, also reports what the last one
    actually cost — runtime, whether it was cold or reused cached embeddings,
    the FTS/embed split — plus the median over recent builds, so "is the index
    healthy" and "is it getting slower" are answered with evidence rather than a
    bare timestamp. Absent or unreadable history is silently omitted.
    """
    if sum(x is not None for x in (system, campaign, chain)) > 1:
        return "[!] Give at most one of system, campaign or chain."
    if campaign is not None or chain is not None:
        return _chain_status(campaign, chain)
    if system:
        return _system_status(system)
    if not DB_PATH.exists():
        rebuild_path = DB_PATH.parent / "build_indexes.py"
        return (
            f"[!] Index not built yet.\n"
            f"Run: python {rebuild_path}"
        )

    conn = None
    try:
        # Load the vec extension so corpus_vec is countable (vec0 is a loadable
        # module — querying the table without it raises "no such module: vec0").
        conn = _open_readonly(load_vectors=True)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM corpus_fts")
        count = cur.fetchone()[0]
        has_vec = _has_vector_table(conn)
        # Counting needs the extension; only possible when the deps are present.
        vec_count = (
            conn.execute("SELECT COUNT(*) FROM corpus_vec").fetchone()[0]
            if has_vec and embedding.AVAILABLE else 0
        )
    except Exception as e:
        return f"[!] Could not read index: {e}"
    finally:
        if conn:
            conn.close()

    mtime = datetime.datetime.fromtimestamp(DB_PATH.stat().st_mtime)
    age = datetime.datetime.now() - mtime
    age_str = (
        f"{age.days}d ago" if age.days >= 1
        else f"{age.seconds // 3600}h ago" if age.seconds >= 3600
        else f"{age.seconds // 60}m ago"
    )

    if not has_vec:
        vec_line = "  Vector lane:    not built (rebuild to enable semantic/hybrid search)"
    elif not embedding.AVAILABLE:
        vec_line = f"  Vector lane:    {vec_count} vectors in index, but deps not installed here"
    else:
        vec_line = f"  Vector lane:    {vec_count} vectors [{embedding.MODEL_NAME}]"

    lines = [
        "Search index status:",
        f"  Path: {DB_PATH}",
        f"  Files indexed:  {count}",
        vec_line,
        f"  Last built:     {mtime.strftime('%Y-%m-%d %H:%M:%S')} ({age_str})",
    ]
    lines.extend(_history_lines(mtime))
    if (SYSTEMS_DIR / system_index.REGISTRY).exists():
        lines.append(f"  Module DBs:     {_registered()}  (index_status(system=...) for one)")
    return "\n".join(lines)


if __name__ == "__main__":
    mcp.run(transport=os.environ.get("MCP_TRANSPORT", "stdio"))
