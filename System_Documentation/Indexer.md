---
name: Indexer System
type: documentation-component
keywords: [indexer, build_indexes, cfg_loader, indexer.cfg, refresh_indexes, rebuild, fts5, sqlite, os.walk, fnmatch, rules_layers, relations, layers]
description: Full reference for the index builder - build_indexes.py, cfg_loader.py, indexer.cfg, index_tools_mcp_server.py, and refresh_indexes.bat.
---

# Indexer System

The index builder is five files that act as one system:

- **`Python/indexer.cfg`** — Plain-text config. Controls what gets indexed and how.
- **`Python/cfg_loader.py`** — Generic .cfg parser. Format-aware, application-agnostic.
- **`Python/build_indexes.py`** — The builder. Reads cfg, walks the corpus once, writes three outputs.
- **`Python/index_tools_mcp_server.py`** — MCP server. Wraps the builder as a subprocess so Claude can call it.
- **`Python/refresh_indexes.bat`** — Manual fallback. Double-click from Explorer.

All three derived artifacts (`directory_index.md`, `directory_index_with_files.md`, `search_index.db`) are produced by a single `os.walk` in `build_indexes.py`. The directory trees and the FTS/meta tables are dropped and rebuilt from scratch every run — sub-second, so incremental complexity isn't worth it. The **one exception is the embedding pass**: document vectors are cached by content hash (`embed_cache`) and survive rebuilds, so only new or changed files are re-embedded. The embed step is ~99% of build time on a cold cache, which is why it alone is incremental. See *Performance* below.

## The cfg file

`Python/indexer.cfg` is parsed by `cfg_loader.py` into a dict of sections. Format:

```cfg
[section_name]
# Line beginning with # is a comment.
key = value          # inline comment supported on key=value lines
bare pattern line    # any line without '=' is a pattern
```

### `[paths]`

```cfg
[paths]
root_directory = D:\claude\filesystem\
index_directory = /index/
```

- `root_directory` — Absolute path to the corpus root. Required. Overridable at runtime by the `CORPUS_ROOT` env var (Docker uses this).
- `index_directory` — Where all derived artifacts are written. Three forms:
  - Blank → defaults to `root_directory` (legacy behavior)
  - Starts with `/` or `\` → root-relative (`/index/` → `root_directory\index\`)
  - Anything else → treated as an absolute path

Current setting writes all three artifacts (`directory_index.md`, `directory_index_with_files.md`, `search_index.db`) to `D:\claude\filesystem\index\`.

### `[directory_index]`

Controls which directories appear in `directory_index.md` and `directory_index_with_files.md`.

```cfg
[directory_index]
mode = blacklist

.git/
.obsidian/
.vscode/
.github/
__pycache__/
node_modules/
Trash/*.*       # visible in tree, contents suppressed
```

- `mode` — `blacklist` (default) or `whitelist`.
- Bare patterns are directory names.

**Pattern syntax:**

| Pattern        | Effect                                                                                          |
|----------------|-------------------------------------------------------------------------------------------------|
| `dirname/`     | Directory and all contents fully excluded — won't appear in any output.                         |
| `dirname/*.*`  | Directory **appears in the tree** but its files are not listed, and its subtree isn't indexed. |
| `dirname`      | Bare name, treated as `dirname/`. Equivalent to fully excluded.                                 |

The `dirname/*.*` form is used for `Trash/` — we want Claude to know the folder exists (so it doesn't try to create a duplicate), but listing every soft-deleted file would bloat the index.

### `[search_index]`

Additional exclusions for `search_index.db` only. These directories *still appear* in the directory tree — they're just not searchable.

```cfg
[search_index]
Python/
[project-specific-dir]/
[ingest-folder]/
[binary-assets]/
```

Always blacklist; the cfg has no `mode` for this section. The entries in the shipped `indexer.cfg`
reflect whatever *this* corpus wants kept out of search — typically ingest folders, binary asset
dumps, and generator scratch directories. Adjust freely; it's a one-line edit per directory.

### `[file_types]`

Which file extensions are eligible for search indexing.

```cfg
[file_types]
mode = whitelist

*.md
*.txt
*.svg
*.jpg
*.png
```

- `mode` — `whitelist` (only listed are indexed) or `blacklist` (all except listed).
- Patterns are `fnmatch` globs against lowercased filenames.

### `[context_limits]`

How many lines of each file get read into the search index `content` column.

```cfg
[context_limits]
default = -1
*.jpg = image_prompt
*.png = image_prompt_only
*.svg = 4
*.aimap.svg = line_8
```

| Value     | Meaning                                                                                                |
|-----------|--------------------------------------------------------------------------------------------------------|
| `-1`      | Read the entire file. Default.                                                                         |
| `0`       | Skip content entirely — path and metadata only. Use for binaries.                                     |
| `N` (int) | Read the first N lines.                                                                                |
| `line_N`  | Read line N of the file, extract the first integer found there, use that as the line limit.          |
| `image_prompt` | Images: index the generation prompt stored inside the file. With no prompt, filename only.        |
| `image_prompt_only` | The same, but an image with no prompt is left out of `search_index.db`.                      |

The `line_N` sentinel is the cleverest part. Worldographer SVG maps declare their own indexable depth on line 8 (the `claude_section_end` of the embedded YAML). So `*.aimap.svg = line_8` means "read line 8, get the number, that's how far down this specific file you should read." Lets the file decide its own indexing depth.

**Image prompts.** Image generators often save the prompt inside the picture, so art can be searched by what it shows. `Python/image_metadata.py` reads it without decoding the picture, in this order:

1. **An image card** — XMP metadata in a PNG or JPEG whose property `{urn:corpus:image-card:1}json` holds a JSON object. Its `prompt` and `generator` strings are used. Any other field in a card is ignored: a card may also carry a copy of, say, a character sheet, which is already indexed as its own document.
2. **ComfyUI's node graph** — the `prompt` text chunk ComfyUI writes into every PNG it saves. The reader starts at the node that saved the image and follows the links back, so negative prompts, system prompts and switched-off branches stay out. When one run saves several images, the filename decides which node counts; rename the file and all of them do. A prompt that a language model rewrote is indexed as it was before the rewrite, because the graph does not hold the result.

The row's content is a short document, `## Prompt` and `## Generator`, so `get_section(path, heading="Prompt")` returns the whole prompt. Its `doc_type` is `image`, so `type_filter="image"` finds images only and leaves ordinary searches as they were. Metadata that is damaged, or stored after the picture data, counts as no prompt. Sites and editors that strip metadata remove the prompt with it, so not every generated image has one.

The shipped config uses `image_prompt` for JPEG, which keeps portraits findable by filename, and `image_prompt_only` for PNG, which keeps screenshots and page scans out. `Python/test_image_metadata.py` is the self-test.

Matching is fnmatch glob, last-match-wins. So general patterns should appear before specific ones in the cfg.

### `[rules_layers]` (optional)

Declares where the user's own rules layers live and which modules are loaded into context rather than searched.
See *Rules layers* below for what a layer is.

```cfg
[rules_layers]
private_roots = [Setting]/Rules_Layers
not_searched = basesys
```

- `private_roots` — comma-separated corpus-relative folders. Each folder directly under one, with an `index.cfg`, is
  a module layer discovered alongside `Game_Systems/<dir>/`. The corpus build leaves these roots out of
  `search_index.db`, so a layer's rules are searched only through its own database, never through lore search. Each
  root must have at least two path segments, sit outside `Game_Systems/` and the index directory, contain no `..`,
  and not overlap another root. An existing root may hold only rules-layer folders, so a tree of lore cannot be
  hidden by mistake. A root that does not exist yet is allowed.
- `not_searched` — comma-separated module ids that are *declared loaded*: a chain may name them, but they are never
  searched, and nothing can verify that the caller really has them in context. Each must be a known module. The
  shipped `indexer.cfg` declares `not_searched = baseline`, since every campaign chain starts from that base layer
  and it is loaded at startup rather than searched.
- No section means neither, and every output is exactly what it was before layers existed. A section that is
  present is strict: an unknown key, a line that is not `key = value`, an empty value, or a section declaring
  neither key fails every build (exit 1) and makes every chain search and chain status refuse, naming the fix.
  That way a typo cannot silently switch a guarantee off. Plain corpus and single-module search do not read the
  section.

## `cfg_loader.py`

Stand-alone generic .cfg parser. Has no knowledge of indexer-specific section names — `build_indexes.py` is what interprets `[paths]`, `[directory_index]`, etc.

**API:**
```python
from cfg_loader import load_cfg
cfg = load_cfg("indexer.cfg")
mode = cfg["directory_index"]["settings"].get("mode", "blacklist")
patterns = cfg["directory_index"]["patterns"]
```

**Auto-typing of values:**
- `"-1"` → `-1` (int)
- `"4"` → `4` (int)
- `"line_8"` → `("line", 8)` (tuple)
- Anything else → stripped string

**Failure mode:** Malformed lines log a warning and are skipped. `FileNotFoundError` is the one exception that always raises — there's nothing meaningful to do if the cfg is missing.

**Strict mode:** `load_cfg(path, strict=True)` raises `CfgError` instead, for every line the lenient parser would skip
and for a section or key that appears twice. Used for a game-system module's `index.cfg`, where a skipped line would
silently drop a rules directory from its database. The default is unchanged, so `indexer.cfg` still loads leniently.

**CLI:** Run directly to pretty-print a parsed cfg:
```cmd
python cfg_loader.py indexer.cfg
```

## `build_indexes.py`

Single entry point. Flow:

1. Parse CLI args (`--cfg`, `--console`, `--no-pause`).
2. Load cfg via `cfg_loader.load_cfg`.
3. Resolve `root` and `index_dir` (env var overrides cfg).
4. Parse the four cfg sections into runtime structures.
5. Single `os.walk` of the corpus (`walk_and_collect`) — produces `dir_entries` and `search_files` in one pass.
6. Render directory trees with `render_dirs_only` and `render_with_files`.
7. Assemble each `.md` file with YAML frontmatter (`assemble_dirs_only`, `assemble_with_files`).
8. Build the SQLite database (`build_search_db`):
   - Drop and recreate `corpus_fts` (FTS5 virtual table) and `corpus_meta` (regular table). When the embedding deps are present, also drop any stale `corpus_vec` and recreate it (unless `--no-vectors`).
   - For each search-eligible file: parse YAML frontmatter, compute the `category` from path parts, populate `corpus_fts`/`corpus_meta` in a parameterized INSERT, and (if building vectors) stash `(rowid, content_hash, embed_text)`.
   - After the FTS inserts, build `corpus_vec` by shared rowid — reusing cached embeddings for unchanged content (`embed_cache`, keyed by `content_hash`) and running the model only on new/changed docs. Stale cache entries are pruned each build. An embedding failure warns and leaves the FTS index intact.
9. Print summary (including vectors indexed and the phase split) and append one record to the build history (see below).
10. Unless `--no-pause`, wait for Enter.

The vector pass is **optional and gated on `embedding.AVAILABLE`** (`Python/embedding.py`). Where `fastembed`/`sqlite-vec` aren't installed — e.g. a Docker image not yet rebuilt — it's skipped silently and only the FTS index is produced. The `embed_cache` carries a one-row identity stamp (model + dim); a model or dimension change auto-invalidates the whole cache so vectors of the wrong shape are never reused. See `Search_Server.md` for the `corpus_vec` and `embed_cache` schema.

**Pruning logic:** `walk_and_collect` mutates `dirnames` in-place inside `os.walk`, which `os.walk` honors. That means excluded subtrees are never descended — the script doesn't waste time walking through `Trash/` to filter its files out later.

**Performance:** These figures are hand-measured snapshots, which is why the build history below exists — check `build_history.jsonl` or `index_status` for what builds on this machine actually cost now. The FTS-only rebuild takes well under a second on the current corpus. The embedding pass dominates a **cold** build — roughly a minute for ~580 docs on CPU (bge-small), almost all of it the batched encode. With the `embed_cache` warm it only re-embeds changed files, so a rebuild after editing a handful of files is back to ~0.6 seconds, and an unchanged-corpus rebuild runs zero model calls. (Measured 2026-09-07 at 583 indexed files: warm rebuild 0.637s, `embedded 0 new, reused 581`. Cold-build figures scale with corpus size — treat both numbers as an order of magnitude, not a benchmark.) The build summary reports `embedded N new, reused M, pruned K stale` so the split is visible. Use `--no-vectors` for a guaranteed FTS-only refresh. Cold-cache builds still happen on the first run after a model/dim change (cache auto-invalidated) or a fresh DB. Not profiled for >10× scale; the obvious wins are parallel file reads and (for cold builds) GPU batching.

### Build history — `Python/build_history.jsonl`

Every build appends one JSON object to `Python/build_history.jsonl`. Gitignored: machine-specific operational data that would conflict on every pull.

**Why not in `index/`.** The log's purpose is to outlive the index, and `index_directory` is both gitignored and configurable to an absolute path anywhere — so the path is fixed relative to the builder instead. That also places it inside the corpus mount, and `index-tools` mounts `/corpus` read-write (unlike the two read-only search servers), so a rebuild triggered from chat appends to the same file `refresh_indexes.bat` writes rather than splitting the history in two. If that mount ever gains `:ro`, container builds stop logging.

**Why JSONL.** Appending never rewrites history, so an interrupted write cannot corrupt earlier records — which a parse-modify-rewrite format (a JSON array, YAML) can, and history is the file's entire value. New fields don't invalidate old rows; the `schema` integer on every line says what to expect.

**It logs facts, not labels.** There is deliberately no `cold: true` field. "Cold" is the definition most likely to drift — fresh DB? cleared cache? model change? — so the raw signals are stored (`db_existed_at_start`, `embedded_new`, `reused`, `files_indexed`) and the classification is left to the reader. `index_status` currently derives cold as `reused == 0 and embedded_new == files_indexed`; changing that definition later re-classifies old rows for free.

Per-record fields: `schema`, `timestamp`, `runtime_s`, the phase split (`walk_s`, `dir_index_s`, `fts_s`, `embed_s`), `files_indexed`, `files_in_tree`, `dirs_walked`, `content_bytes` (body text actually indexed, post-truncation — a better predictor of embed cost than file count), `files_skipped`, `embedded_new`, `reused`, `pruned`, `vectors_indexed`, `db_existed_at_start`, `vector_lane_available`, `no_vectors_flag`, `embed_model`, `embed_dim`, `invocation`, `console_only`, `error_count`, `vector_failed`.

**Guarantees and limits.**

- **Telemetry never fails the build.** The write is wrapped and every error swallowed after a one-line notice. A logging fault that made `refresh_indexes.bat` report failure over a good index would be strictly worse than no log.
- **One write site.** Both the bat and `index-tools:rebuild_indexes` shell out to this script, so instrumenting the builder covers every path. `index_tools_mcp_server.py` passes `CORPUS_BUILD_INVOCATION=container` so the two are distinguishable, but it writes nothing itself — instrumenting there too would double-count container builds and miss host builds entirely.
- **One `write()` of one complete line, in append mode**, so the bat double-clicked while chat calls `rebuild_indexes` interleaves whole records instead of shearing one in half.
- **A build that crashes outright logs nothing.** The record is written after the summary, which is also what keeps it from being able to fail the build. `error_count` and `vector_failed` cover partial failures; a hard crash leaves no row.
- **Phases don't sum to `runtime_s`.** Cfg load, the commit, and the summary sit outside them. They are for comparing like with like across builds, not for accounting for every millisecond.
- **Growth is a non-issue** — ~300 bytes per build is well under 100 KB/year. No rotation; a 5 MB warning exists only so a runaway loop announces itself.
- The file appears in `directory_index_with_files.md` beside the builder that writes it. One line, in a directory chat already sees, next to the script it belongs to.

**Invocation:**
```cmd
python build_indexes.py                  # normal run (builds vectors if deps present)
python build_indexes.py --cfg other.cfg  # use a different cfg
python build_indexes.py --console        # console output, skip file writes (dry run)
python build_indexes.py --no-pause       # unattended (used by index-tools and refresh_indexes.bat)
python build_indexes.py --no-vectors     # FTS5 only, skip the embedding pass
python build_indexes.py --system MODULE  # one game-system module's database (not the corpus)
python build_indexes.py --all-systems    # every module with an index.cfg, in dependency order; unregisters removed ones
python build_indexes.py --relations MODULE  # read-only: a layer's declared relations and their pin states
```

### Game-system module databases — `--system` / `--all-systems`

A module under `Game_Systems/<dir>/` with a strict `index.cfg` at its root gets its own search database. The two
flags build **only** module databases: an ordinary run, including the lore refresh, never rebuilds rulebooks.
The config, record contract, projection and publication rules live in `Python/system_index.py`, shared with the
search server; `Search_Server.md` → *Game-system module databases* documents them. In short:

- Each build writes to a temp file (`.<module>.<build_id>.tmp.db`, a name collection never matches) and verifies
  it (SQLite integrity check, every declared representation non-empty, a `db_info` row). It then re-reads the
  config and sources and recomputes the fingerprint: if anything changed while it ran, nothing is published.
  Only then, under the registry lock, is the temp renamed to its immutable generation name,
  `index/systems/<module>.<build_id>.db`, and `index/systems/registry.json` replaced in one atomic step — so a
  generation is never on disk unregistered outside the lock, and one build's collection cannot delete another's
  work. A failure before the swap removes both files and leaves the registry byte-identical; after it, nothing
  removes the generation. Cleanup asks the registry on disk, not the build's own record of having published, so
  an interrupt (Ctrl-C) landing between the swap and that record cannot delete the generation the registry now
  names. Generations no registry entry names are removed best-effort afterwards; one still held
  open by a reader is left for a later build. So are a killed build's temp database and a registry write's temp
  file, once they are six hours old.
- **The registry lock** (`index/systems/registry.lock`) holds a token and the owner's pid and host. A waiter breaks
  it at once when the owner is a process on this machine that no longer exists (a build killed inside the lock), and
  otherwise once it is 90 seconds old: a publish or prune holds it for seconds, and a waiter gives up after 120. A
  lock is renamed aside before it is removed and checked to be the one judged stale, so a lock another build took
  meanwhile survives; release removes only the build's own lock. A Windows sharing violation on the lock or the
  registry replace is retried for two seconds.
- **The index directory must stay inside the corpus.** If `index/systems/` resolves outside the corpus through a
  junction or link, every build, prune and report refuses before writing anything; set an absolute `[paths]
  index_directory` instead. A layer that `extends` a module declared under `[rules_layers] not_searched`, and
  therefore never built, builds without it as a dependency; a relation into such a module is refused.
- **Row references** (`row_refs = a, b` under `[representation dataset]`) give provenance to records read from
  table rows, which have no source of their own: the build resolves each such record, one hop, to the index
  record owning the table's lines, and fails if any reference is missing, malformed, dangling, out of span or
  indirect. See `Search_Server.md` → *Provenance through row references*.
- **The vector lane stays optional.** A model that cannot run (no cache, no download) publishes the full-text
  database without vectors and says so, as the corpus build does; vector and hybrid searches fall back to
  full-text until a rebuild succeeds.
- Two `index.cfg` files claiming the same module id are refused by both `--system` and `--all-systems`, rather than
  one silently replacing the other's registry entry. A record's optional `source` must be an object with a
  non-empty `file` and non-empty `anchors`.
- Embeddings are carried from the module's live generation into the new one, so an unchanged module re-embeds
  nothing. Dataset rows are never embedded.
- The registry records, per module, the generation, build id, schema version, the `index.cfg` hash, a source
  fingerprint (over normalised paths, content hashes, the config and the schema version — never modification
  times) and row counts. `index_status(system=...)` recomputes the fingerprint to report freshness.
- Build history rows carry `"target": "corpus"` or `"system:<module>"` (history schema 2); older rows are corpus
  builds, and the corpus's timing trend reads only corpus rows.
- `Python/test_system_index.py` is the self-test: fixture modules, every strict-config and record-contract plant,
  publication and concurrency, and a gate proving corpus search output byte-identical to the previous schema on
  one immutable snapshot of the corpus.

### Rules layers — `kind`, `extends`, `relations.yaml`

A rules chain stacks modules: a game system, a variant or third-party supplement built on it, and the user's
homebrew on top. Each is an ordinary module with its own database. What makes one a *layer* is two optional
fields in its manifest's fenced YAML block:

```yaml
kind: homebrew        # system | variant | thirdparty | homebrew; absent = system
extends: basesys      # required for variant, thirdparty and homebrew
```

A layer may also have a `relations.yaml` at its module root. That file declares how its entries relate to other
layers' entries:

```yaml
- entry:  {key: "doc:rules/warden.md", section: {heading: "Watch duty", level: 2}}
  target: {layer: basesys, key: "doc:rules/core.md"}
  mode: override      # override | add | extend | partition | fall_through | n_a
  status: settled     # derived | settled | open
  decided: 2026-11-15 # required when settled
  decider: steward    # required when settled; self-declared, reported as such, never verified
  target_sha256: "…"  # optional pin of the target's content; quote it
  note: free text     # optional
```

Keys are written exactly as a search hit prints them: `doc:<module-relative path>`, or `rec:<dataset>/<record id>`.
A `section` may narrow a document key to one heading, but a record key takes none. The file is strict: an unknown
key, a malformed value, or a repeated (entry, target) pair fails the build, naming the item and the fix. The builder
records declarations as written. Search reports them, and nothing decides which rule governs.

**Legacy and layered.** A module that declares neither `extends` nor relations is *legacy*: schema 2, fingerprinted
and published exactly as before, so existing modules stay byte-compatible with every reader. A module that declares
either is *layered*, and builds as schema 3. Schema 3 adds:
- a `relations` table and a `layer_info` row;
- a fingerprint that also covers the manifest, the relations, and the build id of every layer it depends on.

A layer's dependencies are its `extends` parent and every layer a relation targets.

**Building a layer.** `--system <layer>` builds against the dependencies' *published* builds, taken from one
registry snapshot:
- **Each dependency must be published and consistent.** It must be registered, its generation present, and its own
  `db_info` must agree with the registry. Otherwise the build refuses, naming the layer to build first.
- **Every entry and target must exist.** Each entry is checked in the layer's own new database, and each target in
  its layer's published one. A section must match exactly one heading at its level. An entry or target that does
  not resolve fails the build, so nothing publishes pointing at nothing. The registry then records the dependencies' build
  ids as `layer.depends_on`, and chain search warns when a dependency has since been rebuilt.
- **A parent that is never built is accepted.** An `extends` parent declared under `[rules_layers] not_searched` is
  loaded by declaration, so the layer builds without it as a dependency. A relation *into* such a module is refused,
  because with no database its targets cannot be checked.
- **Cycles are refused.** A cycle through the published `depends_on` is refused, naming the cycle and which layer to
  rebuild first. `--all-systems` refuses a cycle among the configs as well.

**`--all-systems`** builds every discovered module, in `Game_Systems/` and the private roots, in dependency order. A
module is claimed exactly as `--system` claims it: by the `index.cfg` that declares it, or by a folder named like
it. Two claims refuse that module under both flags. After building, the run prunes every registered module that no
`index.cfg` claims any more, deleting its generation. Three guards apply, and each makes the run exit 1 and say why:
- **Held:** a module stays registered while a module that stays registered depends on it, following
  `depends_on` transitively. Rebuild or remove the dependents first.
- **Nothing discovered:** if no `index.cfg` is found at all but modules are registered, nothing is pruned. A missing
  or renamed tree is likelier than every module being retired at once. To retire everything on purpose, delete
  `index/systems/registry.json` by hand.
- **Unreachable:** a module whose recorded folder is still there but now leads out of the corpus stays registered.
  That covers the folder, its `index.cfg` or its whole discovery root having become a link or junction. A link is
  far likelier to be a transient or a mistake than a retirement. The module is unregistered once the folder is
  removed, or rebuilt once it is a plain folder again, and `--system` names the cause.

**`--relations <layer>`** is read-only. For each declaration it prints the entry, mode and status, the target, any
self-declared decider, and the pin state:
- `pinned`: `target_sha256` matches the target's current content;
- `unpinned`: no pin is declared;
- `changed`: the target has changed since it was pinned.

It also prints the target's current hash, which is the value to write into `target_sha256`. Entries are resolved
in the layer's published database and targets in theirs, from one registry snapshot. It builds nothing.

`Search_Server.md` → *Chain-aware search* covers how a chain is resolved and searched; `Python/test_layers.py` and
`Python/test_chain.py` are the self-tests.

## `index_tools_mcp_server.py`

Custom MCP server. Exposes one tool to Claude:

### `rebuild_indexes(load=None)`

Runs `python build_indexes.py --no-pause` as a subprocess and returns a formatted summary. The `load` parameter optionally appends freshly-built content to the response in the same tool call:

| `load` value      | Effect                                                                                  |
|-------------------|-----------------------------------------------------------------------------------------|
| `None` (default)  | Rebuild only; return the summary.                                                       |
| `"directory"`     | Append `directory_index.md` (Claude section) to the response.                          |
| `"with_files"`    | Append `directory_index_with_files.md` (Claude section) to the response.               |
| `"search_status"` | Append file count and last-built timestamp for `search_index.db`.                       |

`rebuild_indexes(system="<module>")` instead runs `build_indexes.py --system <module>`, rebuilding and publishing
that one module's database; the corpus is untouched and `load` must be omitted.

**Why subprocess instead of in-process import?** Three reasons:
1. The MCP server stays small and stable. The heavyweight code lives in a script that exits cleanly each run.
2. The subprocess gets fresh module state every call — no stale globals, no cached cfg.
3. Server crashes during a rebuild can't poison the server's own state.

**Why not invoke `refresh_indexes.bat`?** The bat ends with `pause`, which would hang the subprocess waiting for a keypress. The bat is for humans double-clicking from Explorer; the server uses the Python script directly.

**Hardcoded paths in this file:**
```python
ROOT       = Path(os.environ.get("CORPUS_ROOT", r"D:\claude\filesystem"))
INDEX_DIR  = ROOT / "index"
BUILDER    = PYTHON_DIR / "build_indexes.py"
DIRECTORY_INDEX            = INDEX_DIR / "directory_index.md"
DIRECTORY_INDEX_WITH_FILES = INDEX_DIR / "directory_index_with_files.md"
SEARCH_DB                  = INDEX_DIR / "search_index.db"
```

These must stay in lockstep with `indexer.cfg [paths] index_directory` and with `search_mcp_server.py DB_PATH`. If the index directory ever changes, **all three places** need to be edited together, then Claude Desktop restarted.

## `refresh_indexes.bat`

Manual fallback. Double-click from Explorer to rebuild without going through Claude.

The bat invokes `python build_indexes.py` and pauses at the end so the user can see the output. The `--no-pause` flag is used by the MCP server but not by the bat — humans want to see the summary.

## When to rebuild

The index does not auto-update. Triggers for a rebuild:

- New files or directories created.
- Files moved or renamed.
- Frontmatter edits (especially `type:` or `keywords:` changes that affect search ranking).
- Suspicion that the index is stale (predicted path lookups failing, search empty for known content).

For mid-session structure drift, call `index-tools:rebuild_indexes` directly from Claude. For end-of-session cleanup, the bat or the next session's startup will pick it up.

See `Search_Server.md` for what the database structure looks like and how `search_corpus` consumes it.
