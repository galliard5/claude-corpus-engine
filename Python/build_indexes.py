#!/usr/bin/env python3
"""
build_indexes.py — Unified index builder.

Single os.walk produces three outputs:
  1. directory_index.md              — compressed directory tree (YAML + dirs only)
  2. directory_index_with_files.md   — compressed directory + file tree (YAML + startup + tree)
  3. Python/search_index.db          — SQLite FTS5 full-text search index

All behaviour is driven by indexer.cfg via cfg_loader.py.
Both files must be in the same directory as this script.

Replaces: build_directory_indexes.py + build_search_index.py

# changed 2026-05-24: fix shallow-dir match for nested paths (e.g. Some_Dir/sub_dir/*.*);
#   walk_and_collect now checks normalized rel path in addition to dir_name;
#   all dir/search pattern comparisons are now case-insensitive (Windows FS is case-insensitive)
#
# changed 2026-06-29: vector lane now caches embeddings by content hash (embed_cache
#   table, persists across rebuilds) so a rebuild only runs the embedder on new or
#   changed docs; build summary reports embedded-new / reused-from-cache / pruned-stale.
#
# changed 2026-07-03: added --check-schemas flag — after building, runs
#   check_schema_drift.py and appends its report. Host-only (needs the MCP stack
#   reachable + docker); refresh_indexes.bat passes it. The in-container MCP rebuild
#   path (index_tools_mcp_server.py) does NOT pass it — it can't reach the servers.
#   Fail-soft: a missing/erroring linter never affects the index build.
#
# changed 2026-07-03: summary no longer hides embedding failures — errors print
#   whenever present (previously gated on skipped>0, which silently swallowed a
#   vector-lane crash), and a failed vector step reports "FAILED" instead of
#   an innocent-looking "Vectors indexed: 0".
#
# changed 2026-09-08: added a build-history log — one JSON object per build
#   appended to Python/build_history.jsonl (gitignored). Motivation: every
#   performance figure in the docs was a hand-measured snapshot with no way to
#   notice it going stale, and no way to tell corpus growth apart from a
#   regression. Carries a walk / dir-index / fts / embed phase split, which did
#   not exist before (one perf_counter pair for the whole run), and the volume
#   of content actually indexed. build_search_db now returns a SearchStats
#   dataclass rather than a 7-tuple. The log records raw signals, not
#   classifications: "cold build" is derived by the reader, so the definition
#   can change later without invalidating rows. Writing it can never fail a
#   build. Surfaced to chat by search_mcp_server.index_status.
#
# changed 2026-09-24: game-system module databases (--system MODULE / --all-systems), built from a
#   module's strict Game_Systems/<dir>/index.cfg and published as immutable generations
#   (index/systems/<module>.<build_id>.db) behind an atomically replaced registry.json — see
#   system_index.py. Schema 2 for every database: corpus_meta keyed by entry_key, corpus_fts gains
#   entry_key as its LAST column (so ranking weights and snippet columns are unchanged), and a db_info
#   row. Dataset records are indexed one row each, full-text only. An ordinary run still builds only
#   the corpus. Build history schema 2 adds "target".
# changed 2026-09-25: a dataset's row_refs resolve provenance for records read from table rows, one hop
#   at build time, into source_json as via_row_refs (source_path stays empty: it is a direct source's
#   file only). Records are read in full before insertion, since a reference may cross files.
# changed 2026-10-18: layers (chain-aware search stage 1; see system_index.py). [rules_layers] private_roots in the
#   cfg declares private layer roots: discovered as module roots beside Game_Systems, and excluded from the corpus
#   search index (FTS and vector) by exact path prefix — still listed in the directory indexes. A layered module
#   (extends or relations.yaml) builds at schema 3 with relations and layer_info tables, validated against the
#   layers it depends on from one registry snapshot, and refuses to publish if one of them was rebuilt meanwhile;
#   --all-systems builds in dependency order. Legacy modules build exactly as before. --relations MODULE reports each
#   declared relation's pin state and current target hash, read-only. With no private roots declared, every output
#   is unchanged. Review fixes (Codex 940): a [rules_layers] section that is present is strict (a misspelled key, a
#   bare line or an empty private_roots fails the build instead of silently disabling the exclusion); an existing
#   private root may hold only layer folders (system_index); a dependency's schema must be supported and agree
#   between the registry and its database.
# changed 2026-11-12: chain-aware search stage 2 — the [rules_layers] section is parsed by the shared
#   system_index.parse_rules_layers, which also accepts not_searched (known module ids, case-insensitive); a section
#   may declare either key, and each key present must name something.
# changed 2026-11-13: the builder's three read-only opens of published module databases (the dependency snapshot's
#   db_info read, each relation target's database in check_relations, and the module's own database in
#   relations_report) are contained at the open itself, through system_index.open_contained (Codex 965). A
#   generation that turns into a link leading out of index/systems after it was resolved is refused before it is
#   opened, and one that changes while being opened is closed unread. Contained builds and reports are unchanged.
# changed 2026-11-13: the embedding-cache seed's read-only ATTACH of the live generation is contained the same way
#   (Codex 967): checked at the attach, the resolved path attached, re-checked before any query, detached unread on
#   refusal. A refusal is reported in the build's errors and the build embeds every document afresh.
# changed 2026-11-14: published generations are opened and attached immutable (system_index.generation_uri), so a
#   sidecar file beside one is never read (audit batch 1, Working_Documents/Chain_Search_Audit_Fable.md N2).
# changed 2026-11-14: --all-systems safety (audit batch 2, B1/B2/B4/B5). prune_registry returns (unregistered, held,
#   refused): it holds a module a published dependent still needs, and prunes nothing on an empty discovery, both
#   reported as failures. --all-systems claims each module through find_cfg, as --system does. _dependency_snapshot
#   refuses a cycle through the published builds (_published_cycle).
# changed 2026-11-15: audit batch 4. An extends parent declared [rules_layers] not_searched and not built is loaded by
#   declaration: accepted, and left out of depends_on; a relation into one refuses (B8, ruled by the user). main()
#   passes not_searched through run_systems and run_relations. Every registry read before the lock passes the corpus
#   root, and prune checks the systems directory before taking the lock, so an index/systems leading out of the
#   corpus refuses before anything is read or written there (N1). The lock and temp-file fixes are in system_index.
# changed 2026-11-15: B2's folder variant. prune_registry returns (unregistered, held, refused, unreachable) and keeps
#   a module whose recorded folder, index.cfg or discovery root now leads out of the corpus (unreachable_folder),
#   which --all-systems reports as a failure; --system names that cause instead of "no index.cfg".
# changed 2026-12-18: [context_limits] values image_prompt and image_prompt_only index the generation prompt stored
#   inside an image (image_metadata.py) as the row's content, with doc_type "image". image_prompt_only leaves an
#   image with no prompt out of the search index altogether. The summary reports how many prompts were indexed.

Usage:
    python build_indexes.py                   # reads indexer.cfg, writes all outputs
    python build_indexes.py --cfg other.cfg   # use a different cfg file
    python build_indexes.py --system MODULE   # build one game-system module's database, not the corpus
    python build_indexes.py --all-systems     # every module with an index.cfg; unregister removed ones
    python build_indexes.py --relations MODULE   # read-only: a layered module's relations and their pin states
    python build_indexes.py --console         # print trees to console, skip file writes
    python build_indexes.py --no-pause        # unattended run (used by refresh_indexes.bat)
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

# cfg_loader.py lives alongside this script
sys.path.insert(0, str(Path(__file__).parent))
from cfg_loader import load_cfg
import system_index

# Optional vector-search lane. embedding.AVAILABLE is False when fastembed /
# sqlite-vec aren't installed (e.g. an older Docker image) — the FTS5 build
# proceeds unchanged in that case.
import embedding
import image_metadata


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_CFG     = Path(__file__).parent / "indexer.cfg"
OUTPUT_DIRS_ONLY  = "directory_index.md"
OUTPUT_WITH_FILES = "directory_index_with_files.md"
DB_FILENAME       = "search_index.db"

# All three outputs (the two .md indexes and search_index.db) are written
# to the same directory, controlled by [paths] index_directory in indexer.cfg.
# The MCP servers (search_mcp_server.py, index_tools_mcp_server.py) hardcode
# their copy of this path — update them in lockstep if the layout changes.

# --- Build history ------------------------------------------------------------
# One JSON object per build, appended. Deliberately NOT in index_directory: the
# log's whole purpose is to outlive the index, and index_directory is both
# gitignored and freely configurable to an absolute path anywhere. It lives
# beside this script instead, which also puts it inside the corpus mount — and
# index-tools mounts /corpus read-write, so container-invoked rebuilds append to
# the same file the host .bat writes rather than splitting the history in two.
HISTORY_PATH   = Path(__file__).parent / "build_history.jsonl"
# Schema 2 adds "target": "corpus" or "system:<module>". Rows without it predate module databases and are corpus
# builds; readers must filter by target so a module build never enters the corpus's timing trend.
HISTORY_SCHEMA = 2
# Not rotation — at ~300 bytes a build this is decades away. It exists so a
# runaway loop announces itself instead of quietly filling the disk.
HISTORY_WARN_BYTES = 5 * 1024 * 1024


# ---------------------------------------------------------------------------
# Cfg interpretation
# ---------------------------------------------------------------------------

def _resolve_index_dir(root: Path, raw_index: str) -> Path:
    r"""
    Apply [paths] index_directory resolution rules against a given root.
        blank              -> root  (legacy default)
        starts with / or \ -> root-relative
        anything else      -> absolute path
    """
    raw_index = raw_index.strip()
    if not raw_index:
        return root
    if raw_index[0] in ("/", "\\"):
        return root / raw_index.lstrip("/\\")
    return Path(raw_index)


def resolve_paths(cfg: dict) -> tuple[Path, Path]:
    """
    Determine root and index_dir.

    Root resolution:
        1. CORPUS_ROOT env var — allows Docker to override without editing cfg
        2. root_directory in [paths] cfg section

    index_dir resolution always reads [paths] index_directory from cfg, regardless
    of whether root came from env var or cfg. The env var only controls where the
    corpus is mounted; the cfg controls layout inside it.
    """
    settings = cfg.get("paths", {}).get("settings", {})
    raw_index = str(settings.get("index_directory", ""))

    # 1. Env var override for root
    env_root = os.environ.get("CORPUS_ROOT", "").strip()
    if env_root:
        root = Path(env_root)
        return root, _resolve_index_dir(root, raw_index)

    # 2. Pure cfg path
    raw_root = str(settings.get("root_directory", "")).strip()
    if not raw_root:
        raise ValueError("[paths] root_directory is required but not set in cfg")
    root = Path(raw_root)
    return root, _resolve_index_dir(root, raw_index)


def parse_dir_patterns(cfg: dict) -> tuple[str, set, set]:
    """
    Parse [directory_index] section.

    Pattern syntax (after comment stripping):
        dirname/      -> fully excluded from all outputs
        dirname/*.*   -> shallow: directory visible in tree, contents suppressed

    Returns:
        mode          'blacklist' | 'whitelist'
        dir_excluded  set of directory names
        dir_shallow   set of directory names
    """
    section  = cfg.get("directory_index", {})
    mode     = str(section.get("settings", {}).get("mode", "blacklist")).strip().lower()

    dir_excluded: set[str] = set()
    dir_shallow:  set[str] = set()

    for pattern in section.get("patterns", []):
        p = pattern.strip()
        if not p:
            continue
        if p.endswith("/*.*"):
            dir_shallow.add(p[:-4].strip("/\\").lower())    # 'Trash/*.*'  -> 'trash'
        elif p.endswith("/") or p.endswith("\\"):
            dir_excluded.add(p.rstrip("/\\").lower())        # '.obsidian/' -> '.obsidian'
        else:
            dir_excluded.add(p.lower())                      # bare name, full exclude

    return mode, dir_excluded, dir_shallow


def parse_search_excluded(cfg: dict) -> set:
    """
    Parse [search_index] patterns.
    Returns the set of directory names excluded from search_index.db.
    Always additive on top of dir_excluded.
    """
    patterns = cfg.get("search_index", {}).get("patterns", [])
    return {p.strip().rstrip("/\\").lower() for p in patterns if p.strip()}


def parse_private_roots(cfg: dict, root: Path) -> tuple:
    """[rules_layers] private_roots: a comma list of corpus-relative folders holding the user's own rules layers.

    No [rules_layers] section means no roots: every output is then exactly what it was before layers existed. A
    section that IS present is strict, so a typo can never silently switch the exclusion off: an unknown key (e.g.
    the singular private_root), a line that is not key = value, a key present but empty, or a section declaring
    neither key — each raises SystemIndexError naming the problem and the fix. The roots themselves are validated
    by system_index.validate_private_roots, and not_searched names by known_modules. Only this section is strict;
    the rest of the cfg is read as before."""
    # The whole section is parsed and validated here (system_index.parse_rules_layers), not_searched included, so a
    # build and the search server can never disagree about it. main() takes not_searched from the same parse, for
    # an extends parent loaded by declaration (_dependency_snapshot, audit B8).
    return system_index.parse_rules_layers(cfg, root)[0]


def parse_file_types(cfg: dict) -> tuple[str, list[str]]:
    """
    Parse [file_types].
    Returns (mode, [fnmatch_patterns]) e.g. ('whitelist', ['*.md', '*.txt']).
    """
    section  = cfg.get("file_types", {})
    mode     = str(section.get("settings", {}).get("mode", "whitelist")).strip().lower()
    patterns = [p.strip() for p in section.get("patterns", []) if p.strip()]
    return mode, patterns


def parse_context_limits(cfg: dict) -> tuple[int, list[tuple[str, object]]]:
    """
    Parse [context_limits].

    Returns:
        default_limit   int (−1 = full file, 0 = no content, N = first N lines)
        limits          [(fnmatch_pattern, value), ...] in cfg order

    When matching a file, iterate limits in order and keep overwriting —
    last match wins — so general patterns should precede specific ones in the cfg.
    Values are int, ('line', N) tuple or an image sentinel string, as produced by cfg_loader.
    """
    settings = cfg.get("context_limits", {}).get("settings", {})

    raw_default = settings.get("default", -1)
    default = raw_default if isinstance(raw_default, int) else -1

    limits = [
        (key, value)
        for key, value in settings.items()
        if key != "default"
    ]
    return default, limits


# ---------------------------------------------------------------------------
# File type matching
# ---------------------------------------------------------------------------

def matches_file_type(filename: str, mode: str, patterns: list[str]) -> bool:
    """True if filename should be included given mode and fnmatch patterns."""
    fname   = filename.lower()
    matched = any(fnmatch.fnmatch(fname, p.lower()) for p in patterns)
    return matched if mode == "whitelist" else not matched


# ---------------------------------------------------------------------------
# Context limit resolution and file reading
# ---------------------------------------------------------------------------

# [context_limits] values that index an image's embedded prompt instead of lines of text.
IMAGE_PROMPT      = "image_prompt"         # an image without a prompt is still indexed by filename
IMAGE_PROMPT_ONLY = "image_prompt_only"    # an image without a prompt is left out of the search index

def _read_line_limit(path: Path, line_num: int) -> int:
    """
    Read line line_num (1-based) from path and return the first integer found.
    Returns -1 (full file) if the line is missing or contains no integer.
    Used to resolve ('line', N) context limit sentinels.
    """
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f, start=1):
                if i == line_num:
                    m = re.search(r"\d+", line)
                    return int(m.group()) if m else -1
    except Exception:
        pass
    return -1


def resolve_limit(filename: str, default: int, limits: list) -> object:
    """
    Determine the effective context limit for a file.
    Iterates limits in cfg order; last fnmatch hit wins.
    Returns the raw value (int or ('line', N) tuple) for read_file_content to act on.
    """
    effective = default
    for pattern, value in limits:
        if fnmatch.fnmatch(filename.lower(), pattern.lower()):
            effective = value
    return effective


def read_file_content(path: Path, limit: object) -> str:
    """
    Read file content up to the configured limit.

        limit == 0             -> return '' (path/name only, no content stored)
        limit == -1            -> return full file
        limit == ('line', N)   -> read line N of the file to get actual int limit, then apply
        limit == N (int > 0)   -> return first N lines
        limit == 'image_prompt' or 'image_prompt_only' -> the prompt inside an image, '' if none

    Tries UTF-8 then latin-1; returns '' if both fail.
    """
    if limit == 0:
        return ""

    if limit in (IMAGE_PROMPT, IMAGE_PROMPT_ONLY):
        return image_metadata.read_image_text(path)

    if isinstance(limit, tuple) and limit[0] == "line":
        limit = _read_line_limit(path, limit[1])

    for encoding in ("utf-8", "latin-1"):
        try:
            if limit == -1:
                return path.read_text(encoding=encoding)
            lines = []
            with path.open(encoding=encoding) as f:
                for i, line in enumerate(f):
                    if i >= limit:
                        break
                    lines.append(line)
            return "".join(lines)
        except UnicodeDecodeError:
            continue
        except Exception:
            return ""

    return ""


# ---------------------------------------------------------------------------
# Single unified walk
# ---------------------------------------------------------------------------

def walk_and_collect(
    root:            Path,
    dir_excluded:    set,
    dir_shallow:     set,
    search_excluded: set,
    file_mode:       str,
    file_patterns:   list,
    search_excluded_prefixes: tuple = (),
) -> tuple[list, list]:
    """
    Walk the corpus once with os.walk, building all three output datasets.

    search_excluded_prefixes are corpus-relative folders (the declared private layer roots) whose files are kept
    out of search_files — and so out of both the FTS and the vector lane — by exact path prefix, never by a
    directory name matching anywhere. They stay in dir_entries: the directory indexes still list them.

    Directory ordering per iteration:
        1. Directory entry added to dir_entries first.
        2. Files in that directory processed for search_files second.
    If a directory is blocked (excluded or shallow), its files are never seen.

    Returns:
        dir_entries   [(depth, name, [filenames]), ...]
                      depth 0 = root itself; shallow dirs have empty filename list.
        search_files  [Path, ...]  files to index in search_index.db
    """
    dir_entries:  list[tuple[int, str, list]] = []
    search_files: list[Path] = []
    prefixes = tuple(p.replace("\\", "/").strip("/").lower() for p in search_excluded_prefixes)

    for dirpath, dirnames, filenames in os.walk(root):

        rel      = Path(dirpath).relative_to(root)   # Path('.') at root
        depth    = len(rel.parts)                     # 0 at root
        dir_name = Path(dirpath).name

        # ----------------------------------------------------------------
        # 1. Shallow dir: add to tree as a leaf, suppress all contents
        # ----------------------------------------------------------------
        rel_str = str(rel).replace("\\", "/").lower()   # lowercase for case-insensitive cfg match
        if rel_str in dir_shallow:
            dirnames[:] = []                              # prevent descent
            dir_entries.append((depth, dir_name, []))    # no files listed
            continue

        # ----------------------------------------------------------------
        # 2. Prune dirs fully excluded from the directory index.
        #    Sorting here gives alphabetical output for free.
        # ----------------------------------------------------------------
        dirnames[:] = sorted(
            (d for d in dirnames if d.lower() not in dir_excluded),
            key=str.lower,
        )

        # ----------------------------------------------------------------
        # 3. Directory entry — always added (for both directory index outputs)
        # ----------------------------------------------------------------
        sorted_files = sorted(filenames, key=str.lower)
        dir_entries.append((depth, dir_name, sorted_files))

        # ----------------------------------------------------------------
        # 4. Files — only queued for search if this dir isn't search-excluded.
        #    Checking rel.parts catches both the excluded dir itself and any
        #    descendant that slipped past the pruning step.
        # ----------------------------------------------------------------
        if any(part.lower() in search_excluded for part in rel.parts):
            continue
        if any(rel_str == p or rel_str.startswith(p + "/") for p in prefixes):
            continue

        for filename in sorted_files:
            if matches_file_type(filename, file_mode, file_patterns):
                search_files.append(Path(dirpath) / filename)

    return dir_entries, search_files


# ---------------------------------------------------------------------------
# Directory index rendering
# ---------------------------------------------------------------------------

def render_dirs_only(dir_entries: list) -> list[str]:
    """
    Compressed directory-only tree.
    One space per depth level, no decorators.
    """
    lines = []
    for depth, name, _files in dir_entries:
        lines.append(" " * depth + name)
    return lines


def render_with_files(dir_entries: list) -> list[str]:
    """
    Compressed tree including files.
    Directories end with '/'; files indented one level deeper.
    Shallow dirs (empty file list) appear as childless leaf nodes.
    """
    lines = []
    for depth, name, files in dir_entries:
        lines.append(" " * depth + name + ("/" if depth > 0 else ""))
        for filename in files:
            lines.append(" " * (depth + 1) + filename)
    return lines


# ---------------------------------------------------------------------------
# Directory index file assembly
# ---------------------------------------------------------------------------

_YAML_LINE_COUNT    = 8

_STARTUP_BLOCK = (
    "## STARTUP PROCEDURE FOR CLAUDE\n"
    "\n"
    "CHECK 1: Is directory_index.md loaded in this session?\n"
    "  - NO: Skip remaining checks. Use this file normally.\n"
    "  - YES: Proceed to CHECK 2.\n"
    "\n"
    "CHECK 2: Compare scan_utc timestamps (YAML header).\n"
    "  - This file NEWER: Discard directory_index.md. Use this file only.\n"
    "  - directory_index.md NEWER: Proceed to CHECK 3.\n"
    "\n"
    "CHECK 3: Compare compressed sections for structural differences.\n"
    "  - IDENTICAL directories: Discard directory_index.md. Use this file only.\n"
    "  - DIFFERENT directories: Keep both loaded.\n"
    "    \u26a0\ufe0f Directory structures may be inconsistent (one file is stale).\n"
    "    ACTION: Recommend user run: python build_indexes.py\n"
    "\n"
)

# Derived (not hand-counted) so it can't drift from the block above.
_STARTUP_LINE_COUNT = _STARTUP_BLOCK.count("\n")


def _yaml_block(name: str, description: str,
                now_utc: datetime, now_local: datetime,
                claude_section_end: int) -> str:
    return (
        "---\n"
        f"name: {name}\n"
        "keywords: [index, directory, structure, map]\n"
        f"description: {description}\n"
        f"scan_utc: {now_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}\n"
        f"scan_local: {now_local.strftime('%Y-%m-%d %H:%M:%S %Z')}\n"
        f"claude_section_end: {claude_section_end}\n"
        "---\n"
    )


def assemble_dirs_only(compressed: list[str],
                       now_utc: datetime, now_local: datetime) -> tuple[str, int]:
    """Returns (file_content, claude_section_end)."""
    claude_end = _YAML_LINE_COUNT + len(compressed)
    yaml = _yaml_block(
        "Directory Index",
        "Auto-generated directory tree snapshot (directories only)",
        now_utc, now_local, claude_end,
    )
    return yaml + "\n".join(compressed) + "\n", claude_end


def assemble_with_files(compressed: list[str],
                        now_utc: datetime, now_local: datetime) -> tuple[str, int]:
    """Returns (file_content, claude_section_end)."""
    claude_end = _YAML_LINE_COUNT + _STARTUP_LINE_COUNT + len(compressed)
    yaml = _yaml_block(
        "Directory Index with Files",
        "Auto-generated directory tree snapshot including files",
        now_utc, now_local, claude_end,
    )
    return yaml + _STARTUP_BLOCK + "\n".join(compressed) + "\n", claude_end


# ---------------------------------------------------------------------------
# Search index (SQLite FTS5)
# ---------------------------------------------------------------------------

def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """
    Extract YAML frontmatter from markdown. Returns (metadata, body).
    Falls back gracefully on missing or malformed frontmatter.
    """
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    try:
        meta = yaml.safe_load(parts[1]) or {}
        if not isinstance(meta, dict):
            meta = {}
        return meta, parts[2].lstrip("\n")
    except yaml.YAMLError:
        return {}, text


def _keywords_str(kw) -> str:
    if isinstance(kw, list):
        return " ".join(str(k) for k in kw)
    return str(kw) if kw else ""


def _embed_hash(text: str) -> str:
    """Stable content key for the embedding cache: sha256 of the exact text fed
    to the model. Identical content (even across files) maps to one cache entry,
    so duplicate bodies are embedded once."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _ensure_embed_cache(cur) -> None:
    """Create the persistent embedding cache and guard its model identity.

    embed_cache survives rebuilds (unlike corpus_fts/_meta/_vec), so a model or
    dimension change must invalidate it — otherwise we'd reuse vectors of the
    wrong shape. The one-row embed_cache_info table records what produced the
    cached vectors; a mismatch wipes the cache so it rebuilds cleanly.
    """
    cur.execute(
        "CREATE TABLE IF NOT EXISTS embed_cache ("
        "  hash TEXT PRIMARY KEY,"
        "  embedding BLOB NOT NULL"
        ")"
    )
    cur.execute("CREATE TABLE IF NOT EXISTS embed_cache_info (model TEXT, dim INTEGER)")
    row = cur.execute("SELECT model, dim FROM embed_cache_info LIMIT 1").fetchone()
    if row != (embedding.MODEL_NAME, embedding.EMBED_DIM):
        cur.execute("DELETE FROM embed_cache")
        cur.execute("DELETE FROM embed_cache_info")
        cur.execute(
            "INSERT INTO embed_cache_info(model, dim) VALUES (?, ?)",
            (embedding.MODEL_NAME, embedding.EMBED_DIM),
        )


def _build_vectors(cur, pending_vectors: list) -> tuple[int, int, int]:
    """Populate corpus_vec for this build, reusing cached embeddings.

    pending_vectors is a list of (rowid, content_hash, embed_text). Vectors are
    cached in embed_cache keyed by content_hash, so the embedder only runs on
    hashes not already cached — i.e. new or changed documents. corpus_vec is
    still fully rebuilt (one row per doc, by shared rowid), so rowids stay in
    lockstep with corpus_fts; only the expensive embedding step is skipped.

    Returns (vectors_inserted, embeddings_computed, embeddings_reused,
    embeddings_pruned). The middle two count unique content hashes (actual vs
    avoided model calls); pruned counts stale cache entries evicted this build
    (deleted files plus the superseded versions of edited files).
    """
    _ensure_embed_cache(cur)

    # Stage the hashes this build needs in a temp table so the IN / NOT IN
    # queries below never bump against SQLite's bound-variable limit.
    cur.execute("DROP TABLE IF EXISTS _wanted_hashes")
    cur.execute("CREATE TEMP TABLE _wanted_hashes (hash TEXT PRIMARY KEY)")
    cur.executemany(
        "INSERT OR IGNORE INTO _wanted_hashes(hash) VALUES (?)",
        [(h,) for _, h, _ in pending_vectors],
    )

    # Pull the embeddings we already have for the needed hashes.
    cached: dict[str, bytes] = {
        h: blob
        for h, blob in cur.execute(
            "SELECT hash, embedding FROM embed_cache "
            "WHERE hash IN (SELECT hash FROM _wanted_hashes)"
        )
    }

    # Embed only the misses, deduped by hash (one model call per unique content).
    text_by_hash = {h: t for _, h, t in pending_vectors}
    miss_hashes = [h for h in text_by_hash if h not in cached]
    if miss_hashes:
        vectors = embedding.embed_documents([text_by_hash[h] for h in miss_hashes])
        new_rows = []
        for h, vec in zip(miss_hashes, vectors):
            blob = embedding.serialize(vec)
            cached[h] = blob
            new_rows.append((h, blob))
        cur.executemany(
            "INSERT OR REPLACE INTO embed_cache(hash, embedding) VALUES (?, ?)",
            new_rows,
        )

    # One corpus_vec row per document, by shared rowid.
    cur.executemany(
        "INSERT INTO corpus_vec(rowid, embedding) VALUES (?, ?)",
        [(rid, cached[h]) for rid, h, _ in pending_vectors],
    )

    # Drop cache entries no longer referenced by any current document, so the
    # cache stays bounded to the live corpus rather than growing with every edit.
    # rowcount is the number of stale vectors evicted — capture it before the
    # DROP, which would reset it.
    cur.execute(
        "DELETE FROM embed_cache WHERE hash NOT IN (SELECT hash FROM _wanted_hashes)"
    )
    pruned = cur.rowcount
    cur.execute("DROP TABLE IF EXISTS _wanted_hashes")

    embedded = len(miss_hashes)
    reused = len(text_by_hash) - embedded
    return len(pending_vectors), embedded, reused, pruned


@dataclass
class SearchStats:
    """Everything the search-index build learned about itself.

    Replaces what used to be a 7-tuple return. The tuple was already at the
    edge of readability, and the build log needs several more numbers out of
    this function — named fields keep the call site honest as that list grows.
    """
    indexed:       int = 0
    vec_indexed:   int = 0
    vec_embedded:  int = 0
    vec_reused:    int = 0
    vec_pruned:    int = 0
    skipped:       int = 0
    errors:        list = field(default_factory=list)
    # Bytes of body text actually inserted into the index, post-truncation —
    # not bytes on disk. A better predictor of embed cost than file count,
    # since a corpus can grow in volume without gaining files.
    content_bytes: int = 0
    # Images whose embedded generation prompt was indexed as their content.
    image_prompts: int = 0
    # Phase split. fts_s covers read + parse + insert; embed_s covers the
    # vector lane alone, which is the expensive half and the one that would
    # explain a regression.
    fts_s:         float = 0.0
    embed_s:       float = 0.0

    @property
    def vector_failed(self) -> bool:
        return any(path == "<vector index>" for path, _ in self.errors)


# Schema 2 is shared by the corpus database and every module database, so the search server has one query
# path. corpus_meta is keyed by entry_key rather than path, because one dataset file yields one row per
# record; the system columns stay empty for corpus rows. corpus_fts keeps its original column order and gains
# entry_key LAST, so the bm25 column weights and the snippet column index in search_mcp_server.py still point
# at the same columns and corpus ranking is unchanged.
META_COLUMNS = (
    "entry_key", "path", "doc_type", "missing_name", "missing_keywords", "missing_description", "missing_type",
    "representation", "authority", "dataset", "record_id", "record_kind", "source_path", "source_json", "payload",
)


def _create_search_schema(cur) -> None:
    cur.execute("DROP TABLE IF EXISTS corpus_meta")
    cur.execute(
        """
        CREATE TABLE corpus_meta (
            entry_key           TEXT    PRIMARY KEY,
            path                TEXT    NOT NULL,
            doc_type            TEXT    NOT NULL DEFAULT '',
            missing_name        INTEGER NOT NULL DEFAULT 0,
            missing_keywords    INTEGER NOT NULL DEFAULT 0,
            missing_description INTEGER NOT NULL DEFAULT 0,
            missing_type        INTEGER NOT NULL DEFAULT 0,
            representation      TEXT    NOT NULL DEFAULT '',
            authority           TEXT    NOT NULL DEFAULT '',
            dataset             TEXT    NOT NULL DEFAULT '',
            record_id           TEXT    NOT NULL DEFAULT '',
            record_kind         TEXT    NOT NULL DEFAULT '',
            source_path         TEXT    NOT NULL DEFAULT '',
            source_json         TEXT    NOT NULL DEFAULT '',
            payload             TEXT    NOT NULL DEFAULT ''
        )
        """
    )
    cur.execute("DROP TABLE IF EXISTS corpus_fts")
    cur.execute(
        """
        CREATE VIRTUAL TABLE corpus_fts USING fts5(
            path        UNINDEXED,
            name,
            keywords,
            description,
            category,
            content,
            entry_key   UNINDEXED,
            tokenize = 'porter unicode61'
        )
        """
    )
    cur.execute("DROP TABLE IF EXISTS db_info")
    cur.execute(
        """
        CREATE TABLE db_info (
            schema_version     INTEGER NOT NULL,
            module             TEXT    NOT NULL DEFAULT '',
            build_id           TEXT    NOT NULL DEFAULT '',
            built_at           TEXT    NOT NULL DEFAULT '',
            cfg_sha256         TEXT    NOT NULL DEFAULT '',
            source_fingerprint TEXT    NOT NULL DEFAULT '',
            counts             TEXT    NOT NULL DEFAULT '{}'
        )
        """
    )


def _insert_row(cur, meta: dict, name, keywords, description, category, content) -> int:
    """Insert one searchable row into corpus_meta and corpus_fts; returns the FTS rowid."""
    cols = [c for c in META_COLUMNS if c in meta]
    cur.execute(
        f"INSERT INTO corpus_meta({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        [meta[c] for c in cols],
    )
    cur.execute(
        "INSERT INTO corpus_fts(path, name, keywords, description, category, content, entry_key) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (meta["path"], name, keywords, description, category, content, meta["entry_key"]),
    )
    return cur.lastrowid


def build_search_db(
    search_files:    list[Path],
    root:            Path,
    db_path:         Path,
    context_default: int,
    context_limits:  list,
    build_vectors:   bool = True,
) -> SearchStats:
    """
    Drop and rebuild the FTS5 search index from scratch.

    Parameterised SQL throughout — safe against crafted YAML frontmatter.
    path column is UNINDEXED so folder names don't inflate match scores.
    category IS indexed for location-aware search (e.g. category_filter).

    When build_vectors is True and the embedding deps are installed, a parallel
    corpus_vec (sqlite-vec) table is built, sharing each row's rowid with
    corpus_fts so the two lanes can be fused at query time. Embedding is batched
    after the FTS inserts, reusing cached vectors for unchanged content. If the
    deps are absent, the vector step is skipped and only the FTS index is produced.

    Returns a SearchStats carrying the counts, the error list, indexed content
    volume, and the FTS / embed phase split.
    """
    stats = SearchStats()
    fts_start = time.perf_counter()

    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    # Ride out a concurrent reader's lock (the search MCP server opens the DB
    # read-only) instead of failing the rebuild with "database is locked".
    conn.execute("PRAGMA busy_timeout=5000")
    cur  = conn.cursor()

    want_vectors = build_vectors and embedding.AVAILABLE
    # When the deps are present, always drop any prior corpus_vec so we never
    # leave stale vectors whose rowids no longer line up with the rebuilt
    # corpus_fts (e.g. after a --no-vectors run). Dropping a vec0 table needs the
    # extension loaded. Recreate only when we're actually building vectors.
    if embedding.AVAILABLE:
        embedding.load_vec(conn)
        cur.execute("DROP TABLE IF EXISTS corpus_vec")
        if want_vectors:
            cur.execute(
                f"CREATE VIRTUAL TABLE corpus_vec USING vec0(embedding float[{embedding.EMBED_DIM}])"
            )

    _create_search_schema(cur)

    errors = stats.errors
    # (fts_rowid, content_hash, embed_text) collected during the loop, then turned
    # into vectors in one batch after all FTS rows are inserted — reusing cached
    # embeddings for unchanged content. corpus_vec shares corpus_fts's rowid.
    pending_vectors: list[tuple[int, str, str]] = []

    for full_path in search_files:
        try:
            rel_path = full_path.relative_to(root)
        except ValueError:
            continue

        filename = full_path.name
        limit    = resolve_limit(filename, context_default, context_limits)

        try:
            raw = read_file_content(full_path, limit)
        except Exception as e:
            errors.append((str(rel_path), f"Read error: {e}"))
            stats.skipped += 1
            continue

        is_image = limit in (IMAGE_PROMPT, IMAGE_PROMPT_ONLY)
        if is_image and raw:
            stats.image_prompts += 1
        elif limit == IMAGE_PROMPT_ONLY:
            continue

        # Frontmatter only meaningful for markdown
        if full_path.suffix.lower() == ".md":
            meta, body = _parse_frontmatter(raw)
        else:
            meta, body = {}, raw

        name        = str(meta.get("name") or full_path.stem)
        keywords    = _keywords_str(meta.get("keywords"))
        description = str(meta.get("description") or "")
        category    = "/".join(rel_path.parts[:-1])
        path_str    = str(rel_path).replace("\\", "/")

        is_md            = full_path.suffix.lower() == ".md"
        doc_type         = str(meta.get("type") or "") if is_md else ("image" if is_image else "")
        missing_name     = int(is_md and not meta.get("name"))
        missing_keywords = int(is_md and not meta.get("keywords"))
        missing_desc     = int(is_md and not meta.get("description"))
        missing_type     = int(is_md and not meta.get("type"))

        try:
            _insert_row(cur, {
                "entry_key": "doc:" + path_str, "path": path_str, "doc_type": doc_type,
                "missing_name": missing_name, "missing_keywords": missing_keywords,
                "missing_description": missing_desc, "missing_type": missing_type,
            }, name, keywords, description, category, body)
            stats.indexed += 1
            stats.content_bytes += len(body.encode("utf-8"))
            if want_vectors:
                # corpus_fts is an FTS5 virtual table: rowids are assigned
                # sequentially on insert, so lastrowid is this doc's rowid.
                embed_text = embedding.build_embed_text(name, keywords, description, body)
                pending_vectors.append((cur.lastrowid, _embed_hash(embed_text), embed_text))
        except sqlite3.Error as e:
            errors.append((str(rel_path), f"DB insert error: {e}"))
            stats.skipped += 1

    # --- Vector lane: turn each indexed doc into a corpus_vec row, reusing cached
    #     embeddings for unchanged content so the model only runs on new/changed
    #     docs (the expensive step). ---
    stats.fts_s = time.perf_counter() - fts_start
    if want_vectors and pending_vectors:
        embed_start = time.perf_counter()
        try:
            (stats.vec_indexed, stats.vec_embedded,
             stats.vec_reused, stats.vec_pruned) = _build_vectors(cur, pending_vectors)
        except Exception as e:
            # Embedding/vector failure must not lose the FTS index — warn and
            # leave corpus_vec empty so search falls back to FTS cleanly.
            errors.append(("<vector index>", f"Embedding error: {e}"))
        finally:
            # Timed in `finally` so a failed embed still records how long it
            # burned before failing — a slow failure and a fast one are
            # different diagnoses.
            stats.embed_s = time.perf_counter() - embed_start

    cur.execute("INSERT INTO db_info(schema_version) VALUES (?)", (system_index.SCHEMA_VERSION,))

    # Guarantee the connection closes even if commit fails, so a failed rebuild
    # never leaks the handle (which would block the next run's writes).
    # NOTE: the DROP/CREATE + inserts are still not one atomic transaction — a
    # hard crash mid-rebuild can leave corpus_fts/_meta/_vec empty until the next
    # successful run. Full atomicity needs transactional DDL (unverified with the
    # vec0/FTS5 virtual tables) or a rebuild that preserves the in-DB embed_cache.
    try:
        conn.commit()
    finally:
        conn.close()
    return stats


# ---------------------------------------------------------------------------
# Module (game-system) databases
# ---------------------------------------------------------------------------

@dataclass
class SystemBuild:
    module:      str
    build_id:    str = ""
    db:          str = ""
    counts:      dict = field(default_factory=dict)
    stats:       SearchStats = field(default_factory=SearchStats)
    collected:   list = field(default_factory=list)
    runtime_s:   float = 0.0


def _seed_embed_cache(conn, live_db, sdir: Path = None):
    """Copy the live generation's embedding cache into a new one, so unchanged documents are not re-embedded.

    Returns None when the cache was copied or is simply unavailable (the build then embeds everything, as before),
    or why the live generation was refused. The read-only ATTACH is contained at the attach itself (Codex 967):
    the generation must still resolve inside `sdir`, the resolved path is what is attached, and it is checked again
    once attached, before anything is queried or copied; a refused attachment is detached unread."""
    if live_db is None or not Path(live_db).exists():
        return None
    if sdir is None:
        raise ValueError("_seed_embed_cache needs the index/systems directory the live generation lies in")
    real, why = system_index.contained_real(live_db, sdir)
    if real is None:
        return why
    try:
        conn.execute("ATTACH DATABASE ? AS live", (system_index.generation_uri(real),))
    except sqlite3.Error:
        return None
    try:
        if system_index.contained_real(live_db, sdir)[0] != real:
            return system_index.CHANGED_DURING_OPEN
        have = {r[0] for r in conn.execute("SELECT name FROM live.sqlite_master WHERE type = 'table'")}
        if {"embed_cache", "embed_cache_info"} <= have:
            conn.execute("CREATE TABLE IF NOT EXISTS embed_cache (hash TEXT PRIMARY KEY, embedding BLOB NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS embed_cache_info (model TEXT, dim INTEGER)")
            conn.execute("INSERT OR IGNORE INTO embed_cache SELECT hash, embedding FROM live.embed_cache")
            conn.execute("INSERT INTO embed_cache_info SELECT model, dim FROM live.embed_cache_info")
        conn.commit()
    finally:
        conn.execute("DETACH DATABASE live")


def _create_layer_tables(cur) -> None:
    """Schema 3 only: a layered module's declarations, as validated at build."""
    cur.execute(
        """
        CREATE TABLE layer_info (
            kind              TEXT NOT NULL,
            extends           TEXT NOT NULL DEFAULT '',
            manifest_sha256   TEXT NOT NULL,
            relations_sha256  TEXT NOT NULL DEFAULT '',
            depends_on        TEXT NOT NULL DEFAULT '{}'
        )
        """
    )
    cur.execute(
        """
        CREATE TABLE relations (
            item            INTEGER NOT NULL,
            entry_key       TEXT    NOT NULL,
            entry_section   TEXT    NOT NULL DEFAULT '',
            target_layer    TEXT    NOT NULL,
            target_key      TEXT    NOT NULL,
            target_section  TEXT    NOT NULL DEFAULT '',
            mode            TEXT    NOT NULL,
            status          TEXT    NOT NULL,
            decided         TEXT    NOT NULL DEFAULT '',
            decider         TEXT    NOT NULL DEFAULT '',
            declared_sha256 TEXT    NOT NULL DEFAULT '',
            current_sha256  TEXT    NOT NULL,
            pin_state       TEXT    NOT NULL
        )
        """
    )


def _section_json(address) -> str:
    return json.dumps({"heading": address.section[0], "level": address.section[1]}, ensure_ascii=False) \
        if address.section else ""


def _open_published_ro(real: Path):
    """The read-only opener for system_index.open_contained: a published generation, at its resolved path."""
    return sqlite3.connect(system_index.generation_uri(real), uri=True)


def check_relations(cfg: "system_index.SystemCfg", own_conn, dep_dbs: dict, sdir: Path) -> list:
    """Resolve every declared relation: its entry in this layer's own database (open on `own_conn`), its target in
    the target layer's published database (`dep_dbs`: {layer: path}, from one registry snapshot, each inside
    `sdir`). Returns [(Relation, current target hash, pin state)]; pin state is pinned (matches target_sha256),
    unpinned (none declared) or changed (declared but different). An entry or target that does not resolve is an
    orphan, and the whole check fails naming each one and the fix — a relation never publishes pointing at nothing.
    Each target database is opened contained (system_index.open_contained): one that has become a link out of
    index/systems, or changes while being opened, fails the check without being read."""
    if dep_dbs and sdir is None:
        raise ValueError("check_relations needs the index/systems directory its target databases lie in")
    out, problems = [], []
    conns, refused = {}, set()
    try:
        for r in cfg.relations:
            at = f"{system_index.RELATIONS_FILE} item {r.index}"
            _h, why = system_index.resolve_unit(own_conn, r.entry)
            if why:
                problems.append(f"{at}: entry does not resolve in this layer: {why}")
                continue
            path = dep_dbs.get(r.target.layer)
            if path is None:
                problems.append(f"{at}: target layer {r.target.layer!r} is not built; build it first "
                                f"(build_indexes.py --system {r.target.layer})")
                continue
            if r.target.layer in refused:
                continue
            if r.target.layer not in conns:
                conn, why = system_index.open_contained(path, sdir, _open_published_ro)
                if conn is None:            # containment enforced at the open itself (Codex 965)
                    refused.add(r.target.layer)
                    problems.append(f"the database of target layer {r.target.layer!r} {why}; no relation targeting "
                                    f"it was checked — build again")
                    continue
                conns[r.target.layer] = conn
            current, why = system_index.resolve_unit(conns[r.target.layer], r.target)
            if why:
                problems.append(f"{at}: target is orphaned: {why}")
                continue
            state = "unpinned" if not r.target_sha256 else ("pinned" if r.target_sha256 == current else "changed")
            out.append((r, current, state))
    finally:
        for c in conns.values():
            c.close()
    if problems:
        raise system_index.SystemIndexError(f"{cfg.module}: " + "; ".join(problems))
    return out


def build_system_db(cfg: "system_index.SystemCfg", gen_path: Path, live_db, build_id: str,
                    fingerprint: str, build_vectors: bool, depends_on: dict = None, dep_dbs: dict = None,
                    sdir: Path = None) -> tuple:
    """Build one module's database into a new generation file. Raises on any failure; the caller removes the
    file. Returns (SearchStats, counts per representation). A layered module's database is schema 3 and also
    holds layer_info and its validated relations; `depends_on` ({layer: build_id}) and `dep_dbs` ({layer: path})
    come from the caller's one registry snapshot, and `sdir` is the index/systems directory they lie in."""
    stats = SearchStats()
    fts_start = time.perf_counter()
    conn = sqlite3.connect(f"{gen_path.as_uri()}?mode=rwc", uri=True)
    try:
        cur = conn.cursor()
        want_vectors = build_vectors and embedding.AVAILABLE
        if embedding.AVAILABLE:
            embedding.load_vec(conn)
        refused = _seed_embed_cache(conn, live_db if want_vectors else None, sdir)
        if refused:                         # not fatal: nothing was read, and every document is embedded afresh
            stats.errors.append(("<embedding cache>", f"previous embedding cache not reused: the live database "
                                                      f"{refused}; unchanged documents are embedded again"))
        _create_search_schema(cur)
        if want_vectors:
            cur.execute(f"CREATE VIRTUAL TABLE corpus_vec USING vec0(embedding float[{embedding.EMBED_DIM}])")

        counts = {rep.name: 0 for rep in cfg.representations}
        pending_vectors: list[tuple[int, str, str]] = []
        for rep in cfg.representations:
            if rep.name == "dataset":
                continue
            for f in rep.files:
                rel = system_index.rel_path(cfg, f)
                raw = f.read_text(encoding="utf-8")
                meta, body = _parse_frontmatter(raw) if f.suffix.lower() == ".md" else ({}, raw)
                is_md = f.suffix.lower() == ".md"
                name = str(meta.get("name") or f.stem)
                keywords = _keywords_str(meta.get("keywords"))
                description = str(meta.get("description") or "")
                rowid = _insert_row(cur, {
                    "entry_key": "doc:" + rel, "path": rel, "doc_type": str(meta.get("type") or "") if is_md else "",
                    "missing_name": int(is_md and not meta.get("name")),
                    "missing_keywords": int(is_md and not meta.get("keywords")),
                    "missing_description": int(is_md and not meta.get("description")),
                    "missing_type": int(is_md and not meta.get("type")),
                    "representation": rep.name, "authority": rep.authority,
                }, name, keywords, description, str(Path(rel).parent.as_posix()), body)
                counts[rep.name] += 1
                stats.indexed += 1
                stats.content_bytes += len(body.encode("utf-8"))
                if want_vectors:
                    embed_text = embedding.build_embed_text(name, keywords, description, body)
                    pending_vectors.append((rowid, _embed_hash(embed_text), embed_text))

        # Dataset rows: FTS only. Flattened records are poor embedding text, and families of near-identical rows
        # would crowd prose neighbours in the vector lane.
        for rep in cfg.representations:
            if rep.name != "dataset":
                continue
            # Read every record first: a row reference may point into any file of the representation.
            records = list(system_index.read_records(cfg, rep))
            inherited = system_index.resolve_row_refs(rep, records)
            for rel, dataset, raw, rec in records:
                # source_path is only ever a DIRECT source's file; inherited provenance lives in source_json alone,
                # under via_row_refs, so nothing can mistake a table's lines for the record's own.
                source = rec["source"] if "source" in rec else inherited.get(rec["id"])
                content = system_index.project_record(rec, rep.exclude_keys)
                _insert_row(cur, {
                    "entry_key": f"rec:{dataset}/{rec['id']}", "path": rel, "doc_type": "dataset-record",
                    "representation": rep.name, "authority": rep.authority, "dataset": dataset,
                    "record_id": rec["id"], "record_kind": str(rec.get("kind") or ""),
                    "source_path": str(source.get("file") or "") if isinstance(source, dict) else "",
                    "source_json": json.dumps(source, ensure_ascii=False) if source is not None else "",
                    "payload": raw,
                }, rec["name"], " ".join(str(rec.get(k)) for k in ("kind", "category") if rec.get(k)),
                    "", f"data/{dataset}", content)
                counts[rep.name] += 1
                stats.indexed += 1
                stats.content_bytes += len(content.encode("utf-8"))

        empty = [name for name, n in counts.items() if n == 0]
        if empty:
            raise system_index.SystemIndexError(f"representation(s) produced no rows: {', '.join(empty)}")

        if cfg.layered:
            _create_layer_tables(cur)
            cur.execute(
                "INSERT INTO layer_info(kind, extends, manifest_sha256, relations_sha256, depends_on) "
                "VALUES (?, ?, ?, ?, ?)",
                (cfg.effective_kind, cfg.extends, cfg.manifest_sha256, cfg.relations_sha256,
                 json.dumps(depends_on or {}, sort_keys=True)),
            )
            for r, current, state in check_relations(cfg, conn, dep_dbs or {}, sdir):
                cur.execute(
                    "INSERT INTO relations(item, entry_key, entry_section, target_layer, target_key, target_section, "
                    "mode, status, decided, decider, declared_sha256, current_sha256, pin_state) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (r.index, r.entry.key, _section_json(r.entry), r.target.layer, r.target.key,
                     _section_json(r.target), r.mode, r.status, r.decided, r.decider, r.target_sha256, current,
                     state),
                )
        stats.fts_s = time.perf_counter() - fts_start

        if want_vectors and pending_vectors:
            # The vector lane is optional, as in the corpus build: embedding.AVAILABLE only means the imports
            # succeeded, not that the model can run. A model, cache or download failure publishes the full-text
            # database without vectors — search falls back to FTS — and is reported, never fatal.
            embed_start = time.perf_counter()
            try:
                (stats.vec_indexed, stats.vec_embedded,
                 stats.vec_reused, stats.vec_pruned) = _build_vectors(cur, pending_vectors)
            except Exception as e:
                stats.errors.append(("<vector index>", f"Embedding error: {e}"))
                stats.vec_indexed = stats.vec_embedded = stats.vec_reused = stats.vec_pruned = 0
                cur.execute("DROP TABLE IF EXISTS corpus_vec")
                cur.execute("DROP TABLE IF EXISTS _wanted_hashes")
            finally:
                stats.embed_s = time.perf_counter() - embed_start

        cur.execute(
            "INSERT INTO db_info(schema_version, module, build_id, built_at, cfg_sha256, source_fingerprint, counts) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (cfg.schema_version, cfg.module, build_id, datetime.now(timezone.utc).isoformat(timespec="seconds"),
             cfg.cfg_sha256, fingerprint, json.dumps(counts, sort_keys=True)),
        )
        conn.commit()
        check = cur.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise system_index.SystemIndexError(f"integrity check failed: {check}")
    finally:
        conn.close()
    return stats, counts


def _dependency_snapshot(cfg: "system_index.SystemCfg", sdir: Path, reg: dict, not_searched=()) -> tuple:
    """({layer: build_id}, {layer: database path}) for every layer `cfg` depends on, from ONE registry snapshot.
    Each must be registered, its generation file present, its own db_info must agree with the registry (build id,
    module and schema version), and that schema must be one this builder can validate against
    (SUPPORTED_DEPENDENCY_SCHEMAS); otherwise the build refuses before anything publishes, naming the layer and the
    fix. The db_info read is contained at the open itself (system_index.open_contained, Codex 965).

    One exception (audit B8, ruled 2026-11-15): an extends parent that is not built but is declared under indexer.cfg
    [rules_layers] not_searched is loaded by declaration, the way the design recommends for a base system, so there
    is nothing to build it from and the old "build it first" could never succeed. Extends alone reads nothing from
    the parent, so it is accepted and left out of depends_on; the registry still records it as layer.extends. A
    relation INTO such a module stays refused: with no database, its target unit cannot be validated."""
    depends_on, dbs, problems = {}, {}, []
    targets = {r.target.layer for r in cfg.relations}
    for layer in cfg.dependencies():
        entry = reg["systems"].get(layer)
        if entry is None and layer in not_searched:
            if layer in targets:
                problems.append(f"{cfg.module} declares relations into {layer!r}, which indexer.cfg [rules_layers] "
                                f"declares not_searched: it has no database, so their targets cannot be validated; "
                                f"drop those relations, or index {layer} and remove it from not_searched")
            continue                        # an extends parent loaded by declaration: nothing to validate against
        if entry is None:
            problems.append(f"{layer!r}, which {cfg.module} depends on, is not built; build it first "
                            f"(build_indexes.py --system {layer})")
            continue
        try:
            path = system_index.resolve_db(sdir, layer, entry)
        except system_index.SystemIndexError as e:
            problems.append(str(e))
            continue
        row = None
        if path.exists():
            conn, why = system_index.open_contained(path, sdir, _open_published_ro)
            if conn is None:                # containment enforced at the open itself
                problems.append(f"the database registered for {layer!r} {why}; nothing was validated against it — "
                                f"build again")
                continue
            try:
                row = conn.execute("SELECT build_id, module, schema_version FROM db_info LIMIT 1").fetchone()
            except sqlite3.Error:
                row = None
            finally:
                conn.close()
        if row is None or row[0] != entry.get("build_id") or row[1] != layer:
            problems.append(f"the database registered for {layer!r} is missing or does not match the registry; "
                            f"rebuild it (build_indexes.py --system {layer})")
            continue
        if row[2] != entry.get("schema_version"):
            problems.append(f"the registry says {layer!r} is schema {entry.get('schema_version')!r} but its database "
                            f"says {row[2]!r}; rebuild it (build_indexes.py --system {layer})")
            continue
        if row[2] not in system_index.SUPPORTED_DEPENDENCY_SCHEMAS:
            problems.append(f"{layer!r} is schema {row[2]!r}, which this builder cannot validate against (supported: "
                            f"{', '.join(map(str, system_index.SUPPORTED_DEPENDENCY_SCHEMAS))}); rebuild it with this "
                            f"code (build_indexes.py --system {layer})")
            continue
        depends_on[layer] = entry["build_id"]
        dbs[layer] = path
    cycle = _published_cycle(cfg.module, cfg.dependencies(), reg)
    if cycle:
        keeper = cycle[-2] if len(cycle) > 1 else cfg.module
        problems.append(f"dependency cycle through the published builds: {' -> '.join([cfg.module] + cycle)} — a "
                        f"layer may not extend or relate to a layer that depends on it; drop that declaration, or "
                        f"first rebuild {keeper} without its dependency on {cfg.module}")
    if problems:
        raise system_index.SystemIndexError(f"{cfg.module}: " + "; ".join(problems))
    return depends_on, dbs


def _published_deps(entry) -> set:
    """The layers a registry entry's published build depends on (layer.depends_on); empty for a legacy module or a
    malformed entry."""
    layer = entry.get("layer") if isinstance(entry, dict) else None
    deps = layer.get("depends_on") if isinstance(layer, dict) else None
    return set(deps) if isinstance(deps, dict) else set()


def _published_cycle(module: str, deps, reg: dict):
    """The path [dep, ..., module] by which one of `deps` leads back to `module` through registered builds, each
    depending (as published) on the next; None when there is none.

    WHY (audit B4, 2026-11-14). --all-systems refuses a cycle from the configs (dependency_order), but a --system
    build sees only its own config. Without this, hb extending basesys and basesys then gaining a relation to hb
    published both ways round with exit 0, each rebuild leaving the other 'validated against an older build', and
    --all-systems afterwards refused both while both stayed served."""
    seen, stack = set(), [(d, [d]) for d in sorted(deps, reverse=True)]
    while stack:
        m, path = stack.pop()
        if m == module:
            return path
        if m in seen:
            continue
        seen.add(m)
        stack += [(d, path + [d]) for d in sorted(_published_deps(reg["systems"].get(m)), reverse=True)]
    return None


def build_and_publish(root: Path, index_dir: Path, cfg_path: Path, build_vectors: bool,
                      not_searched: tuple = ()) -> SystemBuild:
    """Validate, build, verify and publish one module's database.

    The build writes a temp file garbage collection can never match (system_index.temp_path). Only then, under the
    registry lock, is it renamed to its immutable generation name and the registry replaced — so the window in
    which a generation exists but is unregistered is inside the lock, where no other build's collection can run.
    Before publishing, the config and sources are re-read and the fingerprint recomputed: if anything changed while
    the build ran, the database may not match what it would claim to be built from, and nothing is published.
    Anything that fails before the registry swap leaves the registry byte-identical and removes both files; after
    the swap the generation is published and is never removed here."""
    start = time.perf_counter()
    cfg = system_index.load_system_cfg(cfg_path)
    result = SystemBuild(cfg.module)
    sdir = system_index.systems_dir(index_dir)
    sdir.mkdir(parents=True, exist_ok=True)
    reg_now = system_index.read_registry(sdir, root)
    # One registry snapshot decides every dependency a layered module is validated against (legacy: none).
    depends_on, dep_dbs = _dependency_snapshot(cfg, sdir, reg_now, not_searched) if cfg.layered else ({}, {})
    fingerprint = system_index.fingerprint(cfg, depends_on)
    build_id = system_index.new_build_id()
    tmp = system_index.temp_path(sdir, cfg.module, build_id)
    final = sdir / f"{cfg.module}.{build_id}.db"
    live = None
    if cfg.module in reg_now["systems"]:
        try:
            live = system_index.resolve_db(sdir, cfg.module, reg_now["systems"][cfg.module])
        except system_index.SystemIndexError:
            live = None
    published = False
    try:
        stats, counts = build_system_db(cfg, tmp, live, build_id, fingerprint, build_vectors, depends_on, dep_dbs,
                                        sdir)
        after = system_index.fingerprint(system_index.load_system_cfg(cfg_path), depends_on)
        if after != fingerprint:
            raise system_index.SystemIndexError(
                f"{cfg.module}: the config or sources changed during the build, so the database may not match "
                f"its recorded fingerprint; nothing published — rebuild")
        with system_index.registry_lock(sdir):
            reg = system_index.read_registry(sdir, root)
            moved = sorted(layer for layer, build in depends_on.items()
                           if (reg["systems"].get(layer) or {}).get("build_id") != build)
            if moved:
                raise system_index.SystemIndexError(
                    f"{cfg.module}: {', '.join(moved)} was rebuilt or removed during this build, so the relations "
                    f"were validated against a superseded build; nothing published — rebuild")
            os.replace(tmp, final)
            reg["schema_version"] = system_index.SCHEMA_VERSION
            entry = {
                "module": cfg.module,
                "db": final.name,
                "build_id": build_id,
                "schema_version": cfg.schema_version,
                "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "module_dir": cfg.module_dir.relative_to(Path(root).resolve()).as_posix(),
                "cfg": cfg.cfg_path.relative_to(Path(root).resolve()).as_posix(),
                "cfg_sha256": cfg.cfg_sha256,
                "source_fingerprint": fingerprint,
                "counts": counts,
            }
            if cfg.layered:
                entry["layer"] = {"kind": cfg.effective_kind, "extends": cfg.extends, "depends_on": depends_on,
                                  "manifest_sha256": cfg.manifest_sha256, "relations_sha256": cfg.relations_sha256,
                                  "relations": len(cfg.relations)}
            reg["systems"][cfg.module] = entry
            system_index.write_registry(sdir, reg)
            published = True
            # Collection is housekeeping: best-effort, and never able to undo a publication.
            try:
                result.collected = system_index.collect_garbage(sdir, reg)
            except Exception:
                result.collected = []
    finally:
        # The flag alone cannot decide: a KeyboardInterrupt or SystemExit can land after write_registry has
        # swapped the registry but before `published = True` runs. The registry on disk is the pointer, so it
        # decides whether `final` is published and must survive.
        if not published:
            doomed = [tmp] if _registry_names(sdir, cfg.module, build_id, final.name) else [tmp, final]
            for f in doomed:
                try:
                    f.unlink(missing_ok=True)
                except OSError:
                    pass
    result.build_id, result.db, result.counts, result.stats = build_id, final.name, counts, stats
    result.runtime_s = time.perf_counter() - start
    return result


def _registry_names(sdir: Path, module: str, build_id: str, db_name: str) -> bool:
    """Whether the registry on disk publishes this generation. An unreadable registry answers yes: keeping the
    file leaves at worst an orphan that collection removes later, while deleting it could leave the registry
    pointing at nothing."""
    try:
        entry = system_index.read_registry(sdir)["systems"].get(module)
    except Exception:
        return True
    return isinstance(entry, dict) and entry.get("build_id") == build_id and entry.get("db") == db_name


def _unreachable_registered(root: Path, index_dir: Path, module: str, private_roots: tuple = ()):
    """Why a registered module's folder leads out (system_index.unreachable_folder), or None, for --system's message.
    Best effort: a registry that cannot be read here just leaves the message as it was."""
    try:
        entry = system_index.read_registry(system_index.systems_dir(index_dir), root)["systems"].get(module)
    except Exception:
        return None
    return system_index.unreachable_folder(root, entry, private_roots) if entry else None


def prune_registry(root: Path, index_dir: Path, private_roots: tuple = ()) -> tuple:
    """(unregistered, held, refused, unreachable). Drop registry entries whose module no index.cfg claims any more,
    then collect their generations. The registry's own cfg path is not trusted for this: only the Game_Systems tree
    and the declared private roots decide what exists. The recorded module_dir is consulted for one thing only, to
    KEEP a registration (below).

    Three guards (audit B1 and B2, 2026-11-14; B2's folder variant 2026-11-15):
    - HELD. A module whose index.cfg is gone stays registered while a module that stays registered depends on it
      (layer.depends_on as published, followed transitively). Unregistering it deleted its generation and left the
      dependent naming a build that no longer exists, with exit 0. `held` maps each such module to its dependents.
    - REFUSED. When discovery finds no index.cfg at all but the registry is not empty, nothing is unregistered. A
      missing, renamed or containment-refused Game_Systems tree is far likelier than every module going at once,
      and pruning would delete every generation along with its embedding cache. `refused` says why; to retire every
      module on purpose, delete index/systems/registry.json by hand.
    - UNREACHABLE. A module whose recorded folder is still there but now leads out of the corpus (the folder, its
      index.cfg or its whole discovery root turned into a link or junction) stays registered. discover treats it as
      absent, rightly for reading, but a junction is far likelier to be transient or a mistake than a retirement, and
      pruning would delete its generation and embedding cache. `unreachable` maps each such module to why
      (system_index.unreachable_folder); it is unregistered once the folder is removed or made a plain folder again.
      What it depends on stays registered with it, through the HELD rule."""
    sdir = system_index.systems_dir(index_dir)
    outside = system_index.systems_dir_problem(sdir, root)       # before the lock: nothing is written out there
    if outside:
        return [], {}, f"{outside}; nothing was pruned", {}
    if not (sdir / system_index.REGISTRY).exists():
        return [], {}, None, {}
    with system_index.registry_lock(sdir):
        reg = system_index.read_registry(sdir, root)
        if reg["systems"] and not system_index.discover(root, private_roots):
            return [], {}, (f"no index.cfg was found under Game_Systems or the private roots, but "
                            f"{len(reg['systems'])} module(s) are registered, so nothing was unregistered. If every "
                            f"module really was removed, delete index/systems/{system_index.REGISTRY} by hand"), {}
        unclaimed = {m for m in reg["systems"] if not system_index.cfgs_for(root, m, private_roots)}
        unreachable = {m: why for m in sorted(unclaimed)
                       if (why := system_index.unreachable_folder(root, reg["systems"][m], private_roots))}
        unclaimed -= set(unreachable)
        gone = set(unclaimed)
        while True:
            keep = {d for m, e in reg["systems"].items() if m not in gone for d in _published_deps(e) & gone}
            if not keep:
                break
            gone -= keep
        held = {d: sorted(m for m, e in reg["systems"].items() if m not in gone and d in _published_deps(e))
                for d in sorted(unclaimed - gone)}
        for m in gone:
            del reg["systems"][m]
        if gone:
            system_index.write_registry(sdir, reg)
        try:
            system_index.collect_garbage(sdir, reg)
        except Exception:
            pass
    return sorted(gone), held, None, unreachable


def _ordered_targets(paths: list) -> tuple:
    """(cfg paths in dependency order, failures). Each config is loaded strictly so its dependencies are known; a
    config that does not load, or a layer caught in a dependency cycle (with every layer depending on one), is
    reported and left out — nothing is published for it."""
    loaded, failures = [], 0
    for p in paths:
        try:
            loaded.append((system_index.load_system_cfg(p), p))
        except system_index.SystemIndexError as e:
            failures += 1
            print(f"\n[!] FAILED — nothing published for {p.parent.name}: {e}")
    by_module = {c.module: p for c, p in loaded}
    cfgs = [c for c, _ in loaded]
    try:
        return [by_module[c.module] for c in system_index.dependency_order(cfgs)], failures
    except system_index.DependencyCycle as e:
        stuck = set(e.members)
        failures += len(stuck)
        print(f"\n[!] FAILED — nothing published for {', '.join(sorted(stuck))}: {e}")
        rest = [c for c in cfgs if c.module not in stuck]
        return [by_module[c.module] for c in system_index.dependency_order(rest)], failures


def run_systems(args, root: Path, index_dir: Path, private_roots: tuple = (), not_searched: tuple = ()) -> int:
    """--system / --all-systems. Builds only module databases; the corpus is untouched. --all-systems builds every
    discovered module (Game_Systems and the private roots) in dependency order."""
    failures = 0
    if args.all_systems:
        # Each discovered index.cfg builds the module it declares (or its folder's name), and only when --system for
        # that module would pick this same file: find_cfg is the one claim rule, the one known_modules and chain
        # resolution follow too. A module claimed twice — by declaration, or by a folder named like it while another
        # index.cfg declares it — refuses here exactly as --system refuses it (audit B5: --all-systems used to
        # publish such a module, which chain resolution then called ambiguous and never reached).
        targets = []
        claims = {}
        for cfg_path in system_index.discover(root, private_roots):
            claims.setdefault(system_index.declared_module(cfg_path) or cfg_path.parent.name.lower(), []).append(cfg_path)
        for module, paths in sorted(claims.items()):
            try:
                found = system_index.find_cfg(root, module, private_roots)
            except system_index.SystemIndexError as e:
                failures += 1
                print(f"\n[!] FAILED — nothing published for {module!r}: {e}")
                continue
            if found is not None and paths == [found]:
                targets.append(found)
            else:
                failures += 1
                print(f"\n[!] FAILED — nothing published for {module!r}: --system {module} would build "
                      f"{found.parent.name + '/' + found.name if found else 'nothing'}, not "
                      + ", ".join(f"{p.parent.name}/{p.name}" for p in paths))
        if not claims:
            print(f"No Game_Systems/*/index.cfg (or private-root layer) under {root}.")
        targets, more = _ordered_targets(targets)
        failures += more
    else:
        name = args.system.strip()
        if not system_index.SYSTEM_NAME.match(name):
            print(f"Error: invalid module name {name!r}")
            return 1
        try:
            found = system_index.find_cfg(root, name, private_roots)
        except system_index.SystemIndexError as e:
            print(f"Error: {e}")
            return 1
        if found is None:
            why = _unreachable_registered(root, index_dir, name, private_roots)
            print(f"Error: no Game_Systems/*/index.cfg (or private-root layer) for module {name!r}"
                  + (f": {why}, so it is not read; make it a plain folder inside the corpus" if why else ""))
            return 1
        targets = [found]

    for cfg_path in targets:
        started = time.perf_counter()
        print(f"\nModule database: {cfg_path.parent.name}")
        try:
            b = build_and_publish(root, index_dir, cfg_path, build_vectors=not args.no_vectors,
                                  not_searched=not_searched)
        except Exception as e:
            failures += 1
            print(f"  [!] FAILED — nothing published: {e}")
            _log_build({"schema": HISTORY_SCHEMA, "target": f"system:{cfg_path.parent.name.lower()}",
                        "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
                        "runtime_s": round(time.perf_counter() - started, 3), "failed": True,
                        "error": str(e)[:500], "invocation": _detect_invocation()})
            continue
        s = b.stats
        print(f"  Published:  {b.db}")
        print(f"  Rows:       " + ", ".join(f"{k} {v}" for k, v in b.counts.items()))
        if args.no_vectors:
            print("  Vectors:    skipped (--no-vectors)")
        elif not embedding.AVAILABLE:
            print("  Vectors:    skipped (deps not installed)")
        elif s.vector_failed:
            print("  Vectors:    [!] FAILED — the full-text database was published without vectors; vector and "
                  "hybrid search fall back to full-text until a rebuild succeeds")
            for _path, err in s.errors:
                print(f"    {err}")
        else:
            print(f"  Vectors:    {s.vec_indexed} indexed, {s.vec_embedded} newly embedded, "
                  f"{s.vec_reused} reused (documents only; dataset rows are full-text only)")
            for path, err in s.errors:
                if path == "<embedding cache>":
                    print(f"    [!] {err}")
        if b.collected:
            print(f"  Collected:  {', '.join(b.collected)}")
        print(f"  Runtime:    {b.runtime_s:.2f}s")
        _log_build({"schema": HISTORY_SCHEMA, "target": f"system:{b.module}", "build_id": b.build_id,
                    "timestamp": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "runtime_s": round(b.runtime_s, 3), "fts_s": round(s.fts_s, 3), "embed_s": round(s.embed_s, 3),
                    "files_indexed": s.indexed, "counts": b.counts, "embedded_new": s.vec_embedded,
                    "reused": s.vec_reused, "vectors_indexed": s.vec_indexed,
                    "vector_lane_available": embedding.AVAILABLE, "no_vectors_flag": args.no_vectors,
                    "vector_failed": s.vector_failed, "error_count": len(s.errors),
                    "invocation": _detect_invocation()})
    if args.all_systems:
        gone, held, refused, unreachable = prune_registry(root, index_dir, private_roots)
        if refused:
            failures += 1
            print(f"\n[!] Not pruned: {refused}.")
        for module, why in unreachable.items():
            failures += 1
            print(f"\n[!] Still registered: {module} — {why}, so its index.cfg cannot be read, and a link is not "
                  f"taken for a removal. Make it a plain folder inside the corpus again, or remove it to retire "
                  f"{module}, then run --all-systems again.")
        if gone:
            print(f"\nUnregistered (index.cfg removed): {', '.join(gone)}")
        for module, dependents in held.items():
            failures += 1
            print(f"\n[!] Still registered: {module} — its index.cfg is gone, but {', '.join(dependents)} "
                  f"depend{'s' if len(dependents) == 1 else ''} on it as published. Rebuild "
                  f"{'that' if len(dependents) == 1 else 'those'} without it (or restore its index.cfg), then run "
                  f"--all-systems again.")
    return 1 if failures else 0


# ---------------------------------------------------------------------------
# Optional schema-drift check (host-only rebuild hook)
# ---------------------------------------------------------------------------

def _run_schema_check() -> None:
    """Run check_schema_drift.py and print its report under a header.

    Host-only: the linter reaches the MCP servers over localhost and spawns a
    docker probe, so it only works where those are available (the refresh_indexes.bat
    path). When run in-container it would fail-soft inside the linter. Isolated in a
    subprocess and fully guarded — a missing or erroring linter never touches the
    index build's own outcome.
    """
    checker = Path(__file__).parent / "check_schema_drift.py"
    if not checker.exists():
        return
    print()
    print("=" * 50)
    print("  SCHEMA DRIFT CHECK")
    print("=" * 50)
    try:
        result = subprocess.run(
            [sys.executable, str(checker), "--no-pause"],
            capture_output=True, text=True, timeout=120,
            cwd=str(Path(__file__).parent), stdin=subprocess.DEVNULL,
        )
        out = (result.stdout or "").rstrip()
        print(out if out else "  (no output)")
        if result.returncode != 0:
            print(f"  [!] drift check exit code {result.returncode} — review the lines above")
    except Exception as e:
        print(f"  [!] schema drift check could not run: {e}")


# ---------------------------------------------------------------------------
# Build history log
# ---------------------------------------------------------------------------

def _detect_invocation() -> str:
    """Who launched this build: "host" (refresh_indexes.bat / CLI) or "container".

    index_tools_mcp_server.py sets CORPUS_BUILD_INVOCATION explicitly, which is
    the authoritative signal — that server is the one caller we actually want to
    distinguish. /.dockerenv is the fallback for anything else running inside a
    container, and "host" is the default. Setting the env var is not a second
    write site: the log is still written here and only here.
    """
    declared = os.environ.get("CORPUS_BUILD_INVOCATION", "").strip().lower()
    if declared in ("host", "container"):
        return declared
    return "container" if Path("/.dockerenv").exists() else "host"


def _log_build(record: dict) -> None:
    """Append one build record to HISTORY_PATH. Never raises.

    Telemetry must not be able to fail a build that otherwise succeeded — a
    logging fault that returned a non-zero exit would make refresh_indexes.bat
    report failure over a perfectly good index. Every error here is swallowed
    after a one-line notice.

    The write is a single write() of one complete line in append mode, so the
    .bat double-clicked while chat calls rebuild_indexes interleaves whole
    records instead of shearing one in half.
    """
    try:
        if HISTORY_PATH.exists() and HISTORY_PATH.stat().st_size > HISTORY_WARN_BYTES:
            print(f"  [!] {HISTORY_PATH.name} is over "
                  f"{HISTORY_WARN_BYTES // (1024 * 1024)} MB - trim or archive it.")
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with HISTORY_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line)
    except Exception as e:
        print(f"  [!] build history not written: {e}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Unified index builder — directory trees and search index."
    )
    parser.add_argument(
        "--cfg", default=str(DEFAULT_CFG),
        help=f"Path to cfg file (default: {DEFAULT_CFG.name})"
    )
    parser.add_argument(
        "--console", action="store_true",
        help="Print directory trees to console; skip writing index files"
    )
    parser.add_argument(
        "--no-pause", action="store_true",
        help="Skip end-of-run pause prompt (used by refresh_indexes.bat)"
    )
    parser.add_argument(
        "--no-vectors", action="store_true",
        help="Skip the semantic vector index (FTS5 only). Also skipped automatically "
             "if fastembed/sqlite-vec are not installed."
    )
    parser.add_argument(
        "--check-schemas", action="store_true",
        help="After building, run check_schema_drift.py and append its report. "
             "Host-only (needs the MCP stack reachable); used by refresh_indexes.bat."
    )
    which = parser.add_mutually_exclusive_group()
    which.add_argument(
        "--system", metavar="MODULE",
        help="Build and publish one game-system module's search database (index/systems/), not the corpus."
    )
    which.add_argument(
        "--all-systems", action="store_true",
        help="Build every module with a Game_Systems/*/index.cfg (and every private-root layer), in dependency "
             "order, and unregister modules whose index.cfg is gone."
    )
    which.add_argument(
        "--relations", metavar="MODULE",
        help="Read-only: report each relation a layered module declares, its pin state and the current hash of "
             "its target (the value to put in target_sha256). Builds nothing."
    )
    return parser.parse_args()


def relations_report(root: Path, index_dir: Path, module: str, private_roots: tuple = (),
                     not_searched: tuple = ()) -> list:
    """Read-only. [(Relation, current target hash, pin state)] for a layered module, resolving its entries in its
    own PUBLISHED database and its targets in theirs, from one registry snapshot. Raises SystemIndexError naming
    what to build or fix first."""
    found = system_index.find_cfg(root, module, private_roots)
    if found is None:
        raise system_index.SystemIndexError(f"no index.cfg for module {module!r}")
    cfg = system_index.load_system_cfg(found)
    if not cfg.layered:
        raise system_index.SystemIndexError(f"{module} declares no relations or extends; there is nothing to report")
    sdir = system_index.systems_dir(index_dir)
    reg = system_index.read_registry(sdir, root)
    entry = reg["systems"].get(module)
    if entry is None:
        raise system_index.SystemIndexError(f"{module} is not built; build it first (build_indexes.py --system "
                                            f"{module}), or fix the errors that build reports")
    own = system_index.resolve_db(sdir, module, entry)
    _deps, dep_dbs = _dependency_snapshot(cfg, sdir, reg, not_searched)
    conn, why = system_index.open_contained(own, sdir, _open_published_ro)
    if conn is None:                        # containment enforced at the open itself (Codex 965)
        raise system_index.SystemIndexError(f"{module}: its published database {why}; nothing was reported — run "
                                            f"the report again")
    try:
        return check_relations(cfg, conn, dep_dbs, sdir)
    finally:
        conn.close()


def run_relations(args, root: Path, index_dir: Path, private_roots: tuple, not_searched: tuple = ()) -> int:
    start = time.perf_counter()
    try:
        rows = relations_report(root, index_dir, args.relations.strip(), private_roots, not_searched)
    except system_index.SystemIndexError as e:
        print(f"Error: {e}")
        print(f"Runtime: {time.perf_counter() - start:.2f}s")
        return 1
    for r, current, state in rows:
        print(f"item {r.index}: {r.entry.label()} --{r.mode}/{r.status}--> {r.target.label()}")
        print(f"  pin: {state}   current target_sha256: {current}")
        if r.decider:
            print(f"  decider (self-declared): {r.decider}, {r.decided}")
    print(f"{len(rows)} relation(s); {sum(1 for _r, _c, s in rows if s != 'pinned')} not pinned to the current "
          f"target")
    print(f"Runtime: {time.perf_counter() - start:.2f}s")
    return 0


def main() -> int:
    args  = parse_args()
    start = time.perf_counter()

    # --- Load cfg ---
    try:
        cfg = load_cfg(args.cfg)
    except FileNotFoundError as e:
        print(f"Error: {e}")
        if not args.no_pause:
            input("\nPress Enter to exit...")
        return 1

    try:
        root, index_dir = resolve_paths(cfg)
    except ValueError as e:
        print(f"Error: {e}")
        return 1
    try:
        private_roots, not_searched = system_index.parse_rules_layers(cfg, root)
    except system_index.SystemIndexError as e:
        print(f"Error: [rules_layers] in {Path(args.cfg).name}: {e}")
        return 1

    if args.relations:
        code = run_relations(args, root, index_dir, private_roots, not_searched)
        if not args.no_pause:
            input("\nPress Enter to exit...")
        return code

    # Module databases are a separate build: an ordinary run (the lore refresh) never rebuilds rulebooks.
    if args.system or args.all_systems:
        code = run_systems(args, root, index_dir, private_roots, not_searched)
        if not args.no_pause:
            input("\nPress Enter to exit...")
        return code

    _mode_dir, dir_excluded, dir_shallow = parse_dir_patterns(cfg)
    search_excluded                       = parse_search_excluded(cfg)
    file_mode, file_patterns              = parse_file_types(cfg)
    context_default, context_limits       = parse_context_limits(cfg)

    db_path = index_dir / DB_FILENAME
    # Sampled before the build, not after — build_search_db creates the file, so
    # asking afterwards would always answer yes. This is the raw signal behind
    # "was it a cold build"; the classification is left to whoever reads the log.
    db_existed_at_start = db_path.exists()

    # --- Walk (single pass) ---
    walk_start = time.perf_counter()
    dir_entries, search_files = walk_and_collect(
        root, dir_excluded, dir_shallow,
        search_excluded, file_mode, file_patterns,
        search_excluded_prefixes=private_roots,
    )
    walk_s = time.perf_counter() - walk_start

    now_utc   = datetime.now(timezone.utc)
    now_local = datetime.now().astimezone()

    # --- Directory index outputs ---
    dir_index_start  = time.perf_counter()
    dirs_only_lines  = render_dirs_only(dir_entries)
    with_files_lines = render_with_files(dir_entries)

    dirs_only_content,  dirs_only_end  = assemble_dirs_only(dirs_only_lines,  now_utc, now_local)
    with_files_content, with_files_end = assemble_with_files(with_files_lines, now_utc, now_local)

    if args.console:
        print("=" * 50 + "\n  directory_index.md\n" + "=" * 50)
        print("\n".join(dirs_only_lines))
        print("\n" + "=" * 50 + "\n  directory_index_with_files.md\n" + "=" * 50)
        print("\n".join(with_files_lines))
        dirs_only_out  = "console only"
        with_files_out = "console only"
    else:
        index_dir.mkdir(parents=True, exist_ok=True)
        dirs_only_path  = index_dir / OUTPUT_DIRS_ONLY
        with_files_path = index_dir / OUTPUT_WITH_FILES
        dirs_only_path.write_text(dirs_only_content,  encoding="utf-8")
        with_files_path.write_text(with_files_content, encoding="utf-8")
        dirs_only_out  = str(dirs_only_path)
        with_files_out = str(with_files_path)
    dir_index_s = time.perf_counter() - dir_index_start

    # --- Search index ---
    stats = build_search_db(
        search_files, root, db_path, context_default, context_limits,
        build_vectors=not args.no_vectors,
    )

    # --- Summary ---
    elapsed    = time.perf_counter() - start
    dir_count  = max(0, len(dir_entries) - 1)   # exclude root itself
    file_count = sum(len(f) for _, _, f in dir_entries)

    print()
    print("=" * 50)
    print("  INDEX BUILD COMPLETE")
    print("=" * 50)
    print(f"  Root:               {root}")
    print(f"  Cfg:                {args.cfg}")
    print()
    print(f"  Directories:        {dir_count}")
    print(f"  Files (tree):       {file_count}")
    print()
    print(f"  Output (dirs):      {dirs_only_out}")
    print(f"    claude_section_end:  {dirs_only_end}")
    print(f"  Output (w/files):   {with_files_out}")
    print(f"    claude_section_end:  {with_files_end}")
    print()
    print(f"  Search DB:          {db_path}")
    print(f"  Files indexed:      {stats.indexed}")
    if stats.image_prompts:
        print(f"  Image prompts:      {stats.image_prompts}")
    vec_failed = stats.vector_failed
    if args.no_vectors:
        print(f"  Vector index:       skipped (--no-vectors)")
    elif not embedding.AVAILABLE:
        print(f"  Vector index:       skipped (deps not installed)")
    elif vec_failed:
        print(f"  Vector index:       [!] FAILED — corpus_vec left empty; vector/hybrid "
              f"search degraded to FTS until a rebuild succeeds (error below)")
    else:
        print(f"  Vectors indexed:    {stats.vec_indexed}  [{embedding.MODEL_NAME}, {embedding.EMBED_DIM}-dim]")
        print(f"    embedded {stats.vec_embedded} new, reused {stats.vec_reused}, "
              f"pruned {stats.vec_pruned} stale")
    if stats.skipped:
        print(f"  Files skipped:      {stats.skipped}")
    # Errors print whenever present — the vector-lane error has no skipped file
    # attached, and gating this on `skipped` once hid a broken embedder entirely.
    for path, err in stats.errors:
        print(f"    {path}: {err}")
    print()
    # Phases do not sum to Runtime — cfg load, the commit and the summary itself
    # sit outside them. They are for comparing like with like across builds, not
    # for accounting for every millisecond.
    print(f"  Runtime:            {elapsed:.3f}s"
          f"  (walk {walk_s:.2f} / dir-index {dir_index_s:.2f} / "
          f"fts {stats.fts_s:.2f} / embed {stats.embed_s:.2f})")
    print("=" * 50)

    # --- Build history ---
    # Facts, not labels: "was it cold" is derivable from db_existed_at_start or
    # from (reused == 0 and embedded == indexed), and a later change of
    # definition can then be applied retroactively to rows already written.
    # Recorded last so it reflects the finished build, which does mean a build
    # that crashes outright logs nothing at all.
    _log_build({
        "schema":              HISTORY_SCHEMA,
        "target":              "corpus",
        "timestamp":           now_local.isoformat(timespec="seconds"),
        "runtime_s":           round(elapsed, 3),
        "walk_s":              round(walk_s, 3),
        "dir_index_s":         round(dir_index_s, 3),
        "fts_s":               round(stats.fts_s, 3),
        "embed_s":             round(stats.embed_s, 3),
        "files_indexed":       stats.indexed,
        "files_in_tree":       file_count,
        "dirs_walked":         dir_count,
        "content_bytes":       stats.content_bytes,
        "files_skipped":       stats.skipped,
        "embedded_new":        stats.vec_embedded,
        "reused":              stats.vec_reused,
        "pruned":              stats.vec_pruned,
        "vectors_indexed":     stats.vec_indexed,
        "db_existed_at_start": db_existed_at_start,
        "vector_lane_available": embedding.AVAILABLE,
        "no_vectors_flag":     args.no_vectors,
        "embed_model":         embedding.MODEL_NAME if embedding.AVAILABLE else None,
        "embed_dim":           embedding.EMBED_DIM if embedding.AVAILABLE else None,
        "invocation":          _detect_invocation(),
        "console_only":        args.console,
        "error_count":         len(stats.errors),
        "vector_failed":       vec_failed,
    })

    if args.check_schemas:
        _run_schema_check()

    if not args.no_pause:
        input("\nPress Enter to exit...")

    return 0


if __name__ == "__main__":
    sys.exit(main())
