---
name: Corpus Search Server
type: documentation-component
keywords: [search, fts5, sqlite, bm25, corpus_meta, corpus_vec, embed_cache, type_filter, missing_filter, category_filter, porter, stemming, search_mcp_server, vector, hybrid, semantic, rrf, sqlite-vec, fastembed, embedding, limit, timeout, query-guard]
description: Full reference for search_mcp_server.py - FTS5 schema, BM25 weights, the three filters, the corpus_meta hygiene table, the vector/hybrid (RRF) semantic search lane, per-module game-system databases (system, representation_filter, get_system_record), and chain-aware search over a campaign's rules layers (campaign, chain, per_layer, expected_build).
---

# Corpus Search Server

`Python/search_mcp_server.py` is a custom MCP server exposing ranked search over the corpus. The index is `index/search_index.db` — a SQLite file with: an FTS5 virtual table for full-text ranking, a regular table for structured field filtering, and (optionally) a sqlite-vec virtual table for semantic vector search. The `mode` parameter picks which lane(s) answer a query — see **Search modes** below.

## Database schema

Three query-time tables plus a build-time cache. FTS5 handles full-text ranking; SQL equality on `corpus_meta` handles structured field filters that FTS5's tokenizer would mangle; `corpus_vec` holds embeddings for semantic K-NN. `embed_cache` is consulted only at *build* time (never by this server) so rebuilds skip re-embedding unchanged docs. The vector table and cache are optional — built only when the embedding deps are installed.

### `corpus_fts` (FTS5 virtual table)

| Column       | Indexed? | BM25 weight | Source                                  |
|--------------|----------|-------------|-----------------------------------------|
| path         | no       | —           | Relative path from corpus root          |
| name         | yes      | 10×         | YAML frontmatter `name` field           |
| keywords     | yes      | 5×          | YAML frontmatter `keywords` (joined)    |
| description  | yes      | 3×          | YAML frontmatter `description`          |
| category     | yes      | 0×          | Directory portion of the relative path  |
| content      | yes      | 1×          | Markdown body (frontmatter stripped)    |
| entry_key    | no       | —           | The row's identity (schema 2); see `corpus_meta` |

**Why `entry_key` is the last column:** the BM25 weights and the `snippet()` call address columns by position, so
adding it last leaves corpus ranking and snippets exactly as they were. `Python/test_system_index.py` proves the
corpus output byte-identical to schema 1 on the same inputs.

**Why `path` is UNINDEXED:** A top-level setting or campaign folder name appears in thousands of paths. Indexing it would drown content matches. Path is stored for retrieval but excluded from search.

**Why `category` has weight 0:** It's indexed so `category:"[Faction]"` column filters work, but a weight of 0 means a bare `[Faction]` query doesn't get inflated by every file under that directory.

**Tokenizer:** `porter unicode61`. The porter stemmer means `transform`, `transformed`, `transformation` all stem to the same root. Unicode61 handles accented characters reasonably well.

### `corpus_meta` (regular SQL table)

| Column                  | Type      | Source                                              |
|-------------------------|-----------|-----------------------------------------------------|
| entry_key               | TEXT PK   | Joins to `corpus_fts.entry_key`: `doc:<path>` or `rec:<dataset>/<id>` |
| path                    | TEXT      | The container file (a dataset file is shared by all its records) |
| doc_type                | TEXT      | YAML frontmatter `type:` field (exact string); `image` for images indexed by prompt |
| missing_name            | INTEGER   | 1 if `name:` absent or empty                        |
| missing_keywords        | INTEGER   | 1 if `keywords:` absent or empty                    |
| missing_description     | INTEGER   | 1 if `description:` absent or empty                 |
| missing_type            | INTEGER   | 1 if `type:` absent or empty                        |
| representation          | TEXT      | Module databases only: `verbatim` / `compact` / `dataset`; `''` in the corpus |
| authority               | TEXT      | Module databases only: `source` / `derived`         |
| dataset, record_id, record_kind | TEXT | Dataset rows: the declared dataset, the record's id and `kind` |
| source_path, source_json | TEXT     | Dataset rows: the record's `source.file`, and its whole `source` object (all anchors). A record whose provenance is inherited through row references has an empty `source_path` and `source_json` = `{"via_row_refs": [{"index", "rows", "source"}]}` |
| payload                 | TEXT      | Dataset rows: the record's raw JSON line, returned whole by `get_system_record` |

The frontmatter flags are only populated for `.md` files. **Schema 2** (2026-09-24) keyed the table by `entry_key`
instead of `path`, because one dataset file yields one row per record; every join and filter uses `entry_key`.
`entry_key` is opaque — nothing recovers a dataset or id by splitting it; those are columns. A `db_info` row records
the schema version (and, in a module database, its build id, `index.cfg` hash and source fingerprint). An index
still at schema 1 gets a "rebuild" message from the server rather than a SQL error.

**Why a second table at all?** FTS5's tokenizer splits on hyphens and underscores. The value `setting-document` tokenizes as `["setting", "document"]` — searching `type:"setting-document"` doesn't work, and you can't filter on a column with an unsearchable value. SQL equality on a regular table sidesteps the whole problem.

**Why IN subqueries, not JOIN conditions?** FTS5 has a known quirk where non-MATCH WHERE clauses on joined tables get silently ignored — the query runs but the filter does nothing. Wrapping `corpus_meta` lookups as `f.entry_key IN (SELECT entry_key FROM corpus_meta WHERE doc_type = ?)` is the workaround.

### `corpus_vec` (sqlite-vec virtual table, optional)

| Column     | Type           | Source                                              |
|------------|----------------|-----------------------------------------------------|
| rowid      | INTEGER        | **Shared with `corpus_fts`** (same row = same doc)  |
| embedding  | float[384]     | Embedding of name + keywords + description + body   |

Built by `build_indexes.py` in the same pass as `corpus_fts`, only when the embedding deps (`fastembed`, `sqlite-vec`) are installed. Each document is embedded with **BAAI/bge-small-en-v1.5** (384-dim, CPU) — see `Python/embedding.py`, which isolates the optional deps so the rest of the system degrades to FTS-only when they're absent (`embedding.AVAILABLE`).

**Why a shared rowid?** `corpus_fts` assigns rowids sequentially on insert, so `corpus_vec` reuses the same rowid per document. That lets the two lanes be fused (or a vector hit's metadata fetched) by rowid without a separate id column. **Invariant:** the build always drops a stale `corpus_vec` before rebuilding `corpus_fts`, so the table never carries vectors whose rowids no longer line up (e.g. after a `--no-vectors` run).

**Cap:** only the first ~2000 chars of a document are embedded (bge-small's ~512-token window); metadata leads so a doc stays findable even when the body is clipped.

### `embed_cache` (regular SQL table, build-time only)

| Column     | Type      | Source                                                      |
|------------|-----------|------------------------------------------------------------|
| hash       | TEXT PK   | SHA-256 of the exact text fed to the embedder              |
| embedding  | BLOB      | Serialized float32 vector (the same blob `corpus_vec` stores) |

Plus a one-row `embed_cache_info(model, dim)` identity stamp. **Unlike every other table, `embed_cache` is not dropped on rebuild** — it persists so `build_indexes.py` can reuse vectors for unchanged content and run the model only on new/changed docs (the embed pass is ~99% of cold build time). Keyed by content hash, so identical bodies embed once and any edit naturally misses the cache. Stale entries are pruned each build; a model or dimension change wipes the whole cache via the identity stamp. **This query-time server never touches `embed_cache`** — it's purely a build-time optimization. See `Indexer.md` → *Performance*.

## The `search_corpus` tool

```python
search_corpus(
    query: str,
    limit: int = 10,
    mode: str = "fts",          # "fts" | "vector" | "hybrid"
    category_filter: str | None = None,
    type_filter: str | None = None,
    missing_filter: str | None = None,
    show_sections: bool = True,
    system: str | None = None,                 # one game-system module's database
    representation_filter: str | None = None,  # with system, campaign or chain
    campaign: str | None = None,               # a campaign's rules chain ...
    chain: str | None = None,                  # ... or an explicit one, lowest first
    per_layer: int | None = None,              # with campaign or chain
) -> str
```

At most one of `system`, `campaign` and `chain`; with none of them the search runs over the corpus, exactly as
before those parameters existed. See *Game-system module databases* and *Chain-aware search* below.

All filters compose with AND and apply across every mode. Combine any or all in one call.

### Search modes (`mode`)

| Mode       | Lane                              | Query is…        | Score label  | Use when                                          |
|------------|-----------------------------------|------------------|--------------|---------------------------------------------------|
| `"fts"`    | FTS5 BM25 (default)               | FTS5 expression  | `score`      | You know the terms; exact/keyword recall.         |
| `"vector"` | sqlite-vec K-NN over embeddings   | plain language   | `similarity` | Meaning-similar docs with no shared words.        |
| `"hybrid"` | fts + vector, fused with RRF      | plain or FTS5    | `rrf`        | General recall; half-remembered / paraphrased.    |

**Reciprocal Rank Fusion (hybrid):** each candidate scores `sum(1 / (60 + rank))` over the lanes it appears in (`rrf_k=60`, Cormack 2009). RRF fuses on *rank position*, not raw scores, so the incomparable scales of BM25 and L2 distance don't need normalizing. Each lane is oversampled (`limit × 5`) before fusing so both get to vote before anything is trimmed. The fts row's highlighted snippet is preferred for display; vector-only hits show a content-prefix snippet.

**Graceful fallback:** if `mode` is `vector`/`hybrid` but the deps aren't installed *or* the index has no `corpus_vec` table, the server falls back to `fts` and appends a note to the result header (e.g. `[mode: fts, index has no vector table (rebuild to enable) - using fts]`). It never errors out over a missing vector lane.

**Vector similarity score:** L2 distance on the (unit-norm) embeddings is mapped to `1 - dist/2`, giving a 0–1 similarity where higher is better — consistent with the "higher = better" convention of the BM25 magnitude.

### Exact names first

In a module search (`system=`) and in every searched layer of a chain, **when the whole query is one name, rows with
exactly that name come first.** BM25 alone doesn't do this: with a base record `Lantern` and a short variant
`Cursed Lantern`, a search for `lantern` can list the variant above the base.

- **When it applies.** `fts` and `hybrid`, and a query that is one complete quoted phrase, or plain words with none of the
  operators `AND`, `OR`, `NOT`, `NEAR`. Inside the quotes everything is plain text, so `"Rope (50 feet)"` is a name. Any
  other syntax, or a query of more than 1,000 characters, leaves the search as it was. A `vector` request never uses the rule, even when it falls back to `fts`.
  **The corpus search never uses it.**
- **What counts as the same name.** The same words in the same order, split as the index's tokenizer splits them and
  *without* its stemming: case, accents and punctuation don't matter, a plural or an extra word does. SQLite's own
  `unicode61` decides what happens to each character: the server asks it once per block of 256 and keeps the answers in a
  table, so nothing is folded that the index doesn't fold. A database whose `corpus_fts` isn't
  declared exactly as `build_indexes.py` declares it is left alone, so **a change to that declaration must also change
  `_FTS_DECLARATION` in the server**, or the rule switches itself off (`test_exact_names.py` fails if they differ).
- **How.** One pass over the rows that match the user's own query and every filter. Rows with exactly that name are scored
  with the **user's** query, sorted by that score and then the entry key, and placed before the ordinary list, which
  keeps its order. This happens before the list is cut to `limit`, and in `hybrid`
  outside both lanes' own cuts, so a row far down the list is still found.
- **Cost.** A common word can sit in thousands of names. FTS5 stores each name's word count, so rows with more or fewer
  words are skipped without reading their names. The rest are compared, counted and scored inside the same SQL statement,
  so they keep to the search's one timeout, and only the best `limit` are held. When they fill the whole list in `fts`,
  the ordinary list is not run. The limit set for a search with the rule is twice the time without it, or 20 ms more if
  that is greater, in a module of up to 12,000 rows. On generated modules built to be awkward, where every row matches and
  nearly every name has to be compared, it took up to 1.85 times as long (15 to 29 ms, for instance).
- **What it reads.** The count and the name come straight from the tables FTS5 keeps its data in (`corpus_fts_docsize`
  and `corpus_fts_content`). `test_exact_names.py` checks both against `corpus_fts` itself.
- **What is shown.** Each such row carries `Exact name match`. In `hybrid` it shows its lexical `score`, not an `rrf` score:
  it may never have been in the fused list. Rows with that name that didn't fit are counted in a closing line, per layer
  in a chain. When no row has exactly that name, the output is byte-identical to what it was before the rule.

It reads the existing tables, so no rebuild is needed. `Python/test_exact_names.py` runs the last server without the rule
beside the current one; `Python/mutate_exact_names.py` breaks each part of the rule and checks that a test fails.

### Query syntax (FTS5)

| Form                       | Effect                                                                |
|----------------------------|-----------------------------------------------------------------------|
| `warden`                   | Single term, porter-stemmed (matches warden, wardens).                |
| `warden security`          | Both terms present (implicit AND).                                    |
| `warden OR steward`        | Either term.                                                          |
| `"charter of passage"`     | Exact phrase. Escape inner quotes by doubling: `""`.                  |
| `petition NOT rejected`    | Boolean exclusion.                                                    |
| `transform*`               | Prefix match (transformed, transformation, transformative).           |

Inputs are wrapped in parentheses internally for predictable operator precedence. Embedded `"` in user input is escaped (doubled) before being passed to FTS5.

### `category_filter` — FTS5 column filter on path

```python
category_filter="[Faction]"      # only files under .../[Faction]/...
category_filter="Senior_Staff"   # only the Senior_Staff subfolder
category_filter="[Region]"       # only one region
```

Implemented as an FTS5 column filter (`category:"[Faction]"`) added to the MATCH expression. Works on path segments only — not arbitrary substrings.

### `type_filter` — SQL equality on `corpus_meta.doc_type`

```python
type_filter="setting-document"  # exact match
type_filter="character"
type_filter="session"
type_filter="image"             # images, searched by the prompt stored in them (Indexer.md, Image prompts)
```

Case-sensitive, exact-match. Hyphens are fine (this is the whole reason `corpus_meta` exists).

### `missing_filter` — corpus hygiene

Finds files where a required frontmatter field is missing or empty. The most useful corpus-hygiene tool.

```python
missing_filter="type"           # files with no type:
missing_filter="description"    # files with no description:
missing_filter="keywords"       # files with no keywords:
missing_filter="name"           # files with no name:
```

Valid values: `name`, `keywords`, `description`, `type`. Validated server-side before touching the DB.

### Combining filters

All three filters compose freely:

```python
# Files mentioning both terms, restricted to setting docs
search_corpus("warden charter", type_filter="setting-document")

# Files in one faction's subtree about transformation that still need a type field
search_corpus("transformation", category_filter="[Faction]", missing_filter="type")

# All files in one region missing type (use any broad query)
search_corpus("*", missing_filter="type", category_filter="[Region]")
```

For "all files where X is missing" without a content query, you still need a query string — pass any broad term or wildcard.

## The `get_section` tool

```python
get_section(path, heading=None, level=2, system=None, expected_build=None) -> str
```

With `system`, the section comes from that module's database instead of the corpus. `expected_build` (which needs
`system`) pins the fetch to the build a chain-search hit came from; see *Chain-aware search*.

Returns a single section of an indexed document instead of the whole file. It exists because a search hit on a large reference document used to force a whole-file read to reach one heading: the daily-life toolkit measured during development is ~7,900 tokens, and a typical question wants one ~400-token section of it. Measured end-to-end on a representative query, the search-plus-read round trip went from ~9,400 tokens to ~2,200.

**This trims by selection, not summarisation.** Section bodies are verbatim slices of the stored content — verified across every file of the 581-document corpus this was developed against, by reassembling the split and checking it against the source. Nothing is paraphrased, compressed, or rewritten. That distinction is the whole point: lossy compression of lore prose costs voice, which is the thing the corpus exists to preserve.

**How sections are derived.** ATX headings (`## Title`) at the requested `level`, with deeper headings kept inside their parent, and fenced code blocks skipped so a `##` in an example doesn't split a document. Text before the first heading becomes a leading section titled by the document's H1, falling back to the frontmatter `name`, since a large share of files carry no H1 at all (220 of 581 in the development corpus). Nothing is stored: sections are computed on each call from the `content` column.

**Heading matching** runs in tiers, first unambiguous one winning: exact (normalized) → prefix → substring. Normalization casefolds, collapses whitespace, and folds em/en dashes and curly quotes to ASCII, so `"estate's week - supply"` resolves `"The Estate's Week — Supply Cadence"`. Ambiguity returns the candidate list rather than a guess; no match returns the full section list. Omitting `heading` lists sections and their sizes without returning any body.

**The `Sections:` line.** `search_corpus(show_sections=True)` — the default — adds a manifest of section titles and rough token costs to hits large enough to justify it. Gates live in `search_mcp_server.py`:

| Constant | Value | Why |
|---|---|---|
| `_MANIFEST_MIN_CHARS` | 12,000 (~3k tokens) | A manifest costs ~75 tokens per hit; at 10 hits that's ~750 tokens per search. Below ~3k tokens a whole-file read is cheaper than the manifest plus a follow-up call — and for the character sheets that dominate the 5–12k band it's also the *better* read, since you want the whole character, not one heading of them. Roughly one file in six clears the gate (98 of 581 in the development corpus). |
| `_MANIFEST_MIN_SECTIONS` | 2 | One section is the whole document. |
| `_MANIFEST_MAX_SECTIONS` | 14 | Caps a pathological outline document; overflow keeps the largest sections and notes the count dropped. |

**When not to use it.** Whole-file reads remain correct when the document's shape is the point — establishing voice, checking tone, or any task where surrounding material matters. Section retrieval answers questions; it does not replace reading.

## Game-system module databases (`system`)

Added 2026-09-24. A game-system module — a rules module under `Game_Systems/` — can have its **own** search
database, so rules never mix into lore results. `search_corpus`, `get_section` and `index_status` take
`system="<module id>"`; a new tool, `get_system_record`, fetches one structured record whole.

**Declared by the module, built by the one builder.** A module opts in with a strict `index.cfg` at its root naming
which of its directories to index, as which **representation**, at which **authority**:

| Representation | What it holds | Authority | Vectors |
|---|---|---|---|
| `verbatim` | The source rules text, word for word | `source` | yes |
| `compact`  | Condensed rules, each linked to its verbatim section | `derived` | yes |
| `dataset`  | Structured JSONL records, one row per record | `derived` | **no** — full-text only |

`build_indexes.py --system <module>` (or `--all-systems`) builds it; an ordinary run never does. The config is
strict and fails closed — an unknown key, a path outside the module, an overlap between representations, or an
include that matches nothing fails the build, so a typo cannot silently drop a rules directory. Record contract:
every record carries `id`, `name` and `dataset`; one file is one dataset; ids are unique across the module. The
searchable text of a record is a deterministic, field-labelled projection of every key except the module's
declared `exclude_keys` (provenance and structural pointers); the raw JSON is kept whole for exact fetch.

**Provenance through row references.** A record read from one row of a table often has no source of its own: the
table's lines belong to an index record, and the row record only points at it. A module declares the fields that
hold those pointers with `row_refs` (dataset only); each is a list of `{index: <record id>, line: <int>}`, extra
keys allowed. They are read **only on a record with no `source`**, because the same names can mean something else
on a sourced record (an index record's own table rows), and a direct source always governs. The build resolves
them one hop — every reference must reach a record with a direct source, never another inherited one — and fails
on a source-less record with no reference or more than one reference field, a malformed or dangling reference, a
line outside the table's span, or a declared field no record uses. `get_system_record` then prints one
`Source (via row reference): <file> #<anchors> — row line(s) N  (<index record>)` line per table, with the table's
whole source; a search hit prints the first table and a `(+N more table)` count. Inherited provenance is never
shown as a record's own source, and never stored in `source_path`.

**Why datasets have no vectors.** Flattened JSON is poor embedding text, and large families of near-identical rows
would crowd the prose neighbours a semantic search is for. `mode="vector"` restricted to datasets says so
explicitly rather than falling back; `hybrid` returns the lexical lane's hits.

**Publication by immutable generations.** Each build writes a new `index/systems/<module>.<build_id>.db` and then
replaces `index/systems/registry.json` — the single pointer to every live generation — in one atomic step, under a
lock so concurrent builds of different modules cannot lose an entry. A failure before the swap publishes nothing
and deletes the new file, and cleanup consults the registry itself, so even an interrupt just after the swap
cannot delete the generation it names; a reader already open keeps its old generation; unreferenced generations are removed
best-effort by later builds. **The server resolves a module only through the registry**: an unregistered
generation on disk is never served, a registry entry naming a file outside `index/systems/` is refused, and a
database whose own build id, module or schema version disagrees with the registry's is refused.

**Contained at the open, and opened immutable.** Checking the registry entry is not enough, because the file can
become a link or junction leading out of `index/systems/` between that check and the open. So every reader of a
published generation (search, fetch, status, chain resolution, and the builder's reads of dependency layers and
the previous build's embedding cache) goes through `system_index.open_contained`:
1. resolve the path strictly, following links and junctions, and require it inside `index/systems/`;
2. open that resolved path;
3. check it again before reading anything, and close it unread if it has changed.

The open uses `system_index.generation_uri`, which adds `immutable=1` to the read-only URI. A generation is never
written once published, and SQLite then reads the main file alone, never a `-wal` or `-journal` beside it, so a
sidecar planted at a generation's name cannot contribute rows. The corpus database is rebuilt in place under one
name, so it is opened read-only but not immutable.

**The anchor is the corpus.** "Inside `index/systems/`" would mean nothing if `index/systems/` (or `index/`) were
itself a junction to a folder outside the corpus: that folder would become the anchor, its databases would pass
every check, and collection would delete files there. So `system_index.read_registry`, given the corpus root,
first requires a systems directory that lies inside the corpus as written to resolve inside it too
(`systems_dir_problem`), and every module read, chain resolution, build and prune passes the root. A
`registry.json` that is a link leading out of `index/systems/` is refused as well. An index directory configured
outside the corpus on purpose, as an absolute `[paths] index_directory`, is the operator's choice and is accepted;
the server always uses `<corpus>/index/systems`.

**What containment does not cover.** Containment is a check against links and junctions already in place, which
is what this workstation's threat model needs: accidents, not an attacker racing the server (audit N3, N5). Out of
scope, stated rather than half-fixed:
- *A swap and swap back between the two checks.* The re-check resolves the name again rather than inspecting the
  file the connection opened, so a file swapped out and back within microseconds passes.
- *Hard links.* A hard link to an outside file is an ordinary file to every check.
- *Profile, sidecar and config reads* check containment and then read, as two steps, without the re-check the
  database opens have.
- *The fixed paths* `indexer.cfg` and `index/search_index.db` are the operator's configuration and are not
  containment-checked.

**Why one database per module, not per campaign.** A campaign may run several module layers (a system and a setting
built on it). One database per campaign would put layers that override one another into one FTS table, ranked by
relevance with nothing saying which governs. Per-module databases avoid that, and chain-aware search (next section)
searches a campaign's layers one database at a time, never merging BM25 scores across them.

## Chain-aware search (`campaign`, `chain`)

Added 2026-11-13. `search_corpus(campaign=... | chain=...)` searches a rules chain: an ordered list of module
layers, lowest first, such as a game system, a variant built on it, and a homebrew layer on top. A layer is a
module whose manifest declares `kind` and `extends`. A layer whose `relations.yaml` declares how its entries relate
to other layers' entries (`override`, `extend`, `add`, …) is built as schema 3, with those declarations stored in
its own `relations` and `layer_info` tables. `index_status(campaign=... | chain=...)` reports the same resolution
without searching. `file_system_reference.md` documents what the output looks like; this section covers how it
works.

**Resolution (`rules_chain.resolve`) runs once per call, from one registry read.**
- **Selecting the chain.** `campaign` names a campaign folder, matched case-insensitively. Its
  `Campaign_Profile.md` declares the `chain` and may also name an adaptation profile and `homebrew` sidecar files.
  `chain` gives the layer names directly, and carries neither. A chain holds at most 8 layers.
- **Each layer's role:**
  - *indexed:* registered, its publication consistent and its schema readable;
  - *declared loaded:* listed under `indexer.cfg` `[rules_layers] not_searched`. It is never searched, and nothing
    can verify the caller has it in context;
  - *missing:* anything else, which refuses the chain.
- **Indexed layers get further checks.** A schema-3 layer's relation tables are read and validated at this stage,
  so status and search refuse a broken one alike. Source freshness is recomputed from the module's files, as
  `index_status(system=)` does.
- **The snapshot token** is a SHA-256 over each indexed layer and its build id, so two calls can be compared.

**Refusals and warnings.** A refusal means nothing is searched; a warning is printed and the search runs.
- **Refusals:**
  - an unknown, unbuilt, duplicated or ambiguous layer;
  - a broken publication;
  - a layer both registered and declared not searched;
  - a schema-3 layer whose relation tables cannot be read;
  - an unreadable campaign profile;
  - a database that changed after resolution.
- **Warnings:**
  - changed or unknown source freshness;
  - a layer validated against an older build of its dependency;
  - a layer that extends something outside the chain;
  - a chain that lists a layer below one it extends or relates to. Because a chain is lowest first, the search
    would otherwise treat that lower layer as the more specific one. It is a warning, not a refusal, because the
    order is the user's declaration.
- **Retrieval is labelled non-authoritative** unless the adaptation inputs are current: a campaign's adaptation
  profile pins the files it was built against by hash. An explicit chain of more than one module has no profile, so
  it is always non-authoritative.

**The search (`_chain_search`).** Every indexed layer's generation is opened from the snapshot before any query
runs, contained at the open as above. Each is checked to still be the build the snapshot named; if one is not, the
whole search refuses with "search again" and the full resolution header. Each layer is then queried in its own
database, with its own ranking, most specific first. One timeout guard covers the whole chain.
- **Bounds.** `limit` (default 10, at most 200) is the total cap. `per_layer` (default `min(5, limit)`) caps each
  layer. Every layer with a hit gets one slot, and the rest go most specific first. If `limit` is below the number
  of layers with hits, the search refuses and names the smallest limit that would work.
- **No cross-layer scores.** Scores from different databases are not comparable, so none are shown; each hit
  carries its rank within its layer.
- **Vector fallback is per layer.** A layer without a vector table falls back to FTS, and its coverage line says
  so. In `vector` mode the query is natural language, not FTS syntax, so the fallback layer is searched for any of
  its words (`_query_words`: each word of two characters or more, quoted, joined with `OR`). Passed through as
  written, an apostrophe used to abort the whole search with an FTS syntax error, and plain text matched only
  documents holding every word. A query with no such word searches that layer for nothing and says so. In `hybrid`
  mode the caller's query is already the lexical lane's, so it is used as written.
- **Relations are reported as declared, never inferred.** Each hit lists the declarations the chain's layers make
  about it, with each declaration's status and whether its target has changed since it was pinned. Declarations
  whose target lies outside the chain are counted, not listed. A hit nothing names says "no override recorded",
  which is not a claim that it governs.
- **The fetch is pinned.** Each hit ends with a `Fetch:` line, `get_section(...)` or `get_system_record(...)` with
  `expected_build`. That fetch serves only from that build and refuses once the module has been rebuilt. It checks
  both the registry and the open connection.

## The `get_system_record` tool

```python
get_system_record(system: str, entry_key: str | None = None, dataset: str | None = None,
                  record_id: str | None = None, expected_build: str | None = None) -> str
```

Returns one dataset record as pretty JSON under a provenance header: every field, and its whole `source` object
with all anchors. Exactly one selector — `entry_key` as a hit prints it, or `dataset` with `record_id`. Both,
neither, a partial pair, another module's key, or a document key is an error. Search finds a record; this returns
it exactly, so a statistic is never reconstructed from a snippet.

## The `index_status` tool

```python
index_status(system: str | None = None, campaign: str | None = None, chain: str | None = None) -> str
```

At most one of the three. **With `campaign` or `chain`**, it reports how that rules chain resolves, exactly as a
chain search would, including every reason a search would refuse, and searches nothing (see *Chain-aware search*).

Returns the DB path, total file count, **vector-lane status** (vector count + model, or "not built"), and last-built timestamp. Use to verify freshness — and whether semantic/hybrid search is available — before relying on results. It also lists the registered module databases.

**With `system`**, it reports that module's published build, row counts per representation, whether the registry
and database agree, and — separately — whether the module's sources have **changed since the build**, by
recomputing the source fingerprint from its `index.cfg` and files. A consistent publication proves the database is
the one published, not that its sources are unchanged; the two lines answer different questions. If the fingerprint
cannot be recomputed, freshness is reported as unknown, never assumed.

**Build cost, when a history exists.** If `Python/build_history.jsonl` is present (written by `build_indexes.py` — see *Indexer*), two more lines report the last build's runtime, whether it was cold or reused cached embeddings, the FTS/embed phase split, which path invoked it, and the median and range across recent builds. This is the one place a chat session can see whether rebuilds are getting slower.

The read is tail-bounded and fail-soft: a missing, unreadable or corrupt log drops those lines and changes nothing else. It is also the only file this server reads outside the index database, at a fixed path, reachable from no tool argument.

**The label matters.** A record whose timestamp does not match the database's mtime is reported as **last logged build**, with a note, rather than *last build*. The two legitimately diverge — a `--console` run logs without writing the DB, a build against a different cfg writes elsewhere, and an index built before the log existed has no record at all. Labelling those "last build" would recreate exactly the confident-but-wrong number the log was added to prevent.

## Result format

Each result includes:
- A score tagged by mode: `score` (BM25 magnitude — FTS5 returns negative, the tool flips to positive), `similarity` (0–1, vector mode), or `rrf` (fused, hybrid mode)
- Relative path
- `name`, `keywords`, `description`, `type` from frontmatter
- `Missing:` list if any required fields are absent
- A snippet with `** **` markers around matched terms

## Limitations

- **Stale between rebuilds.** No file watcher. The same staleness model as `directory_index.md` — rebuild after edits.
- **`fts` mode is keyword-only.** "Horned creature" won't find a minotaur NPC in `fts` unless that phrase is in his file — use `mode="vector"` or `"hybrid"` for meaning-based recall. (Vector recall is only as good as the embedding model; bge-small is small and fast, not state-of-the-art.)
- **Vector lane needs a vectors-built index.** If `corpus_vec` is absent (deps not installed, or built `--no-vectors`), vector/hybrid silently fall back to `fts`. Check `index_status`.
- **Frontmatter required for best ranking.** Files without YAML get indexed (filename used as name) but lose the high-weight metadata fields. Run `missing_filter="name"` to find them.
- **Apostrophes are tokenizer separators.** "Keller's" indexes as `["keller", "s"]`. Searching `Keller` finds it; quoted `"Keller's"` may not.
- **`type_filter` is exact match.** `type_filter="setting"` will NOT match files with `type: setting-document`. Use the full value.
- **`limit` is capped at 200.** A value above the ceiling (or below 1) returns a diagnostic error instead of results — see *Security posture*. The default of 10 is unaffected; this only bites a deliberately huge request.
- **Indexing is per-file, not per-section.** `get_section` splits at read time, so retrieval is still ranked at document granularity — see *Deferred: section-granular indexing* below.

## Deferred: section-granular indexing

**Status: not started. Revisit once `get_section` and the `Sections:` manifest have real usage behind them** (added 2026-09-05).

`corpus_fts` holds one row per file, and `corpus_vec` one embedding per file. Section-granular indexing would make each `##` section its own row. Two things would improve:

- **BM25 ranking.** A 30k-char toolkit and a 2k-char character sheet are currently scored on the same footing; BM25's length normalization handles that only crudely. Shorter units would let a section that is genuinely *about* the query outrank a long document that merely mentions it.
- **The vector lane, more so.** A single 384-dim embedding averaged over a whole document loses whatever made any one part of it distinctive — an 8k-token GM toolkit collapses to a vague centroid of its overall subject, and the section that would actually answer the query has no separate representation to be found by. Per-section embeddings are the standard fix and would likely matter more than the ranking gain.

**Costs, which are why it's deferred:** a `corpus_fts` schema change, a full reindex, a rewrite of the insert path in `build_indexes.py`, an `embed_cache` keying change (hashes are per-file today), a `check_schema_drift.py` update, and shifted ranking across the whole corpus — meaning every saved query and habit built on current result ordering shifts underneath it. The embedding cost also multiplies by roughly the mean section count.

**Decide on evidence, not enthusiasm.** The question to answer first is how often callers actually reach for a section versus the whole file once the manifest is in front of them. If `get_section` sees little use, per-file indexing is fine and this is wasted churn. If it becomes the default access pattern, the ranking layer should match it. `search_mcp_server.py` carries a TODO pointing here.

## Security posture

- DB opened **read-only** via SQLite URI (`?mode=ro`). The server cannot write to the database. Module generations
  are opened `immutable` as well, so no sidecar file beside one is ever read.
- All user input passed via SQLite parameter binding (`?` placeholders). No string concatenation, no SQL injection surface.
- **No filesystem access.** The DB path is hardcoded and the server opens no files. `get_section` takes a `path`, but it is an index key, not a filesystem path: it is matched for equality against `corpus_fts.path` and the body is served from the stored `content` column. A path not in the index returns "not in the index" (with near-miss suggestions on the basename), so traversal sequences, absolute paths, and anything outside the corpus are unreachable by construction rather than by filtering. `level` is whitelisted to 1–6.
- `missing_filter` is whitelisted server-side against `{"name", "keywords", "description", "type"}`. Any other value is rejected before touching SQL.
- **`system` is a name, never a path.** It must match `^[a-z0-9_]+$` and resolves only through
  `index/systems/registry.json`; the registry's database name must be a generation of that module inside
  `index/systems/`, or it is refused. `index/systems/` must itself resolve inside the corpus, and the registry must
  not be a link leading out of it (see *The anchor is the corpus*). `representation_filter` is whitelisted against
  the three representations.
- **One new file read, stated plainly:** `index_status(system=...)` recomputes the module's source fingerprint, which
  reads the module's `index.cfg` and the files it declares — all inside the read-only corpus mount. The config is
  found by searching `Game_Systems/*/index.cfg` for the module id and confined to that tree; **the registry's
  recorded cfg path is never followed**, so a tampered registry cannot point this read anywhere else. The strict
  loader then confines every declared input to the module's directory.
- **Chain resolution reads more, all inside the corpus.** It reads `indexer.cfg`'s `[rules_layers]` section, the
  manifests under `Game_Systems/` and the private roots (to know the modules), the named campaign's
  `Campaign_Profile.md`, its adaptation profile, and its declared sidecars (hashed, never searched). A profile or
  declared path that resolves outside the corpus, through `..`, an absolute path or a link, is refused unread, and a
  campaign profile reached through a link out of the corpus is neither matched nor listed. A file that is not valid
  UTF-8 is refused, not raised. These reads check and then read; *What containment does not cover* says what that
  leaves open. Nothing else in this server reads outside the index databases and the build history.
- Hybrid search restricted to dataset records goes straight to the lexical lane without embedding the query, so a
  broken model cannot defeat a result that never needed it.
- `mode` is whitelisted against `{"fts", "vector", "hybrid"}`. The sqlite-vec extension is loaded only when a vector/hybrid query needs it, with `enable_load_extension` toggled back off immediately after the load. Embedding runs in-process (local model, no network at query time); the vector lane adds no new external surface.
- **Runaway guards.** `limit` is capped at `_MAX_LIMIT` (200) — a higher or non-positive value returns a diagnostic error rather than running. Every query runs under a `_QUERY_TIMEOUT_S` (15s) wall-clock guard (a SQLite progress handler that aborts the statement); an overrun returns a timeout error. Both are generous backstops against a pathological call (`limit=100000`, a CPU-pinning query), not normal-use limits, and the error messages name the constant + file so the caps are easy to find and tune in `search_mcp_server.py`.

See `Security_Audit.md` for the full audit walkthrough.

## Hardcoded paths

```python
_CORPUS_ROOT = Path(os.environ.get("CORPUS_ROOT", r"D:\claude\filesystem"))
DB_PATH = _CORPUS_ROOT / "index" / "search_index.db"
SYSTEMS_DIR = _CORPUS_ROOT / "index" / "systems"      # module generations + registry.json
```

`CORPUS_ROOT` env var lets Docker override without editing source. The hardcoded fallback is for native runs. **Must stay in lockstep** with `indexer.cfg [paths] index_directory` and with `index_tools_mcp_server.py SEARCH_DB`.
