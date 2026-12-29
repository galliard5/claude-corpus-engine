---
name: File System Reference
keywords: [reference, schemas, templates, procedures, protocols]
description: Supplementary procedures, tool schemas, and standards — load on demand from file_system_instructions.md
schemas_verified_utc: 2026-12-28T17:12:00Z
---

> **Last edited (UTC):** 2026-12-28T17:33:04Z
> Held in the body rather than the frontmatter so it survives a copy-paste into a
> project-instructions field, where frontmatter is discarded. Bump on every edit.

PAIRED SECTIONS
================

`file_system_instructions.md` and `file_system_reference.md` were split from one document ("always loaded" vs "load on demand") — the split is a drift channel. When editing a section on one side with a twin on the other, reconcile both in the same session:

```
PAIRED SECTIONS (edit one → reconcile its twin in the same session):
  instructions: VERIFIED TOOL SCHEMAS (quickref)   ↔ reference: TOOL SCHEMA REFERENCE
  instructions: STEP 4 INDEX REBUILD               ↔ reference: INDEX REFRESH TOOLING
  instructions: FILE CREATION VERIFICATION         ↔ reference: write_file verification pattern
  instructions: Handoff Mode B script note         ↔ reference: PYTHON SCRIPTS PROTOCOL
  instructions: NAMING & METADATA                  ↔ reference: FILE FORMAT STANDARDS
```

See `file_system_instructions.md` > FILE EDITING > Paired-file rule for the procedure.

---

This file supplements `file_system_instructions.md`. Load when needed for:
- Complete tool schemas with examples (filesystem, corpus-search, index-tools, series-search)
- Template usage
- Index refresh tooling and conventions
- Python script protocols
- Detailed file format standards

---

TOOL SCHEMA REFERENCE
=====================

> **Dated snapshot, not live truth.** Cached from live introspection, last re-verified 2026-12-28 against all five live servers (`mcp/filesystem:2.6.0`). Live docstrings via `tool_search` are authoritative — on any parameter error or doubt, trust the live schema over this document, then update this section.

> **Greppable convention — do not break.** Each tool is a `` ### `server:tool_name` `` header followed by a fenced block whose first line is `params:`; each parameter is one line, `name: type (required)` for required or `name?: type` for optional. Prose stays outside the fenced block. The schema-drift linter (`Python/check_schema_drift.py`) parses tool names + params from these blocks and ignores all prose — keep the form exact when adding or editing tools, or the linter silently under-reports. Run it after any tool-surface change; it is what verified the snapshot date above.

Complete schemas for all 18 filesystem + 4 corpus-search + 1 index-tools + 3 series-search + 1 transcript tools = 27 total, captured by direct introspection via `tool_search`.

## Filesystem Read Tools (4)

### `filesystem:read_text_file`
The current, primary text-read tool. Reads a file's complete contents as text, with optional `head`/`tail` line limiting.
```
params:
  path: string (required)
  head?: number
  tail?: number
```
**Example:** `path="/corpus/.../character.md"` — reads the entire file. `path=..., tail=20` — last 20 lines only: a cheap peek at a large file without pulling the whole thing into context. `head` and `tail` are mutually exclusive.

**Size limit:** without `head` or `tail`, a file over 4 MiB is refused with an error giving its size. A binary file is refused too; use `read_media_file`.

### `filesystem:read_file`
**DEPRECATED — alias for `read_text_file`.** Still served (won't error) and carries the same schema (`head`/`tail` included), but prefer `read_text_file`. The live server labels it deprecated in its own tool description.
```
params:
  path: string (required)
  head?: number
  tail?: number
```

### `filesystem:read_media_file`
Reads an image or audio file, returning base64-encoded data plus MIME type. Only within allowed directories.
```
params:
  path: string (required)
```
**Use case:** loading a character portrait (`.jpg`) or other binary for the model to examine. **⚠ Cost caveat:** base64 media is heavy in context — use only when the user actually needs the image looked at, not to confirm a file exists (use `get_file_info` for that).

### `filesystem:read_multiple_files`
Read multiple files in one call. More efficient than sequential reads. Failed reads for individual files don't stop the operation.
```
params:
  paths: array[string] (required, minItems: 1)
```
**Example:** `paths=["/corpus/.../file1.md", "/corpus/.../file2.md", "/corpus/.../file3.md"]`

**⚠ Caveat:** Many large files in one call can produce oversized payloads. If timing out, fall back to sequential `read_text_file` calls. One call returns at most 4 MiB of files; each file that doesn't fit is reported as an error in its place.

## Filesystem Write Tools (6)

### `filesystem:write_file`
Create a new file or completely overwrite an existing file. **No warning on overwrite.**
```
params:
  content: string (required)
  path: string (required)
```
**Example:** `content="---\nname: New File\n---\n\nBody", path="/corpus/.../NewFile.md"`

**Verification pattern (always do this):**
```
filesystem:write_file(content, path)
filesystem:read_text_file(path)   — check frontmatter at top and completion at bottom
```
`write_file` can return success but fail silently — always verify with the read above.

**⚠ Hang caveat:** A `filesystem` call can hang indefinitely, with subsequent calls — even trivial ones — hanging behind it. Investigation (2026-07-03) traced this to Claude Desktop's tool-approval layer, upstream of MCP: the call never reaches the server, so the Docker side is fine and does not need restarting. If a call hangs silently, check for an unanswered approval prompt first; a Desktop restart clears it if none is visible.

Originally attributed to large streamed *inputs* on `write_file` (roughly 10–15 KB+). **That explanation is narrower than the failure:** a 2026-09-04 `read_text_file` with a small input and a large expected *output* hung identically and cleared the same way. Treat large payloads in either direction as a correlation worth avoiding, not a diagnosis — and don't rule the failure out because a call's input is small. Prefer several smaller `edit_file` calls over one large `write_file`, and narrow a large read's range; neither is a guaranteed dodge. Full writeup, including a warning that Desktop's log-based evidence trail is currently unavailable, in `System_Documentation/Docker_Filesystem.md` > Troubleshooting.

### `filesystem:append_file`
Add text to the end of a file, creating the file if it doesn't exist. Existing content is never changed. The text goes in exactly as given, so end it with a newline if the next append should start on a new line.
```
params:
  path: string (required)
  content: string (required)
```
**Use case:** adding an entry to a running log or notes file, or writing a long document in several smaller calls, without resending what is already there.

### `filesystem:edit_file`
Line-based edits via exact string match. Returns git-style diff.
```
params:
  path: string (required)
  edits: array[{oldText: string, newText: string}] (required)
  dryRun?: boolean   — default false; preview without applying
```
**⚠ CRITICAL:** `oldText` must match the file EXACTLY — whitespace, newlines, all characters. Always `read_text_file` immediately before editing. After any successful edit, prior read output of the same file is stale; re-read before further edits.

**Multi-edit example:**
```
edits=[
  {oldText: "Old line one", newText: "New line one"},
  {oldText: "Old line two", newText: "New line two"}
]
```

**Anchor pattern for short snippets:** Use a two-line anchor for uniqueness when removing or editing short content:
```
oldText="| Line above the target |\n| Target line to remove |"
newText="| Line above the target |"
```

**Tip:** Use `dryRun=true` first when applying many edits to a file in a single batch. The returned diff lets you verify the full result before committing.

### `filesystem:create_directory`
Create a directory. Silently succeeds if directory already exists. Can create nested paths in one call.
```
params:
  path: string (required)
```
**Example:** `path="/corpus/World_Building/New_Setting/Characters"`

### `filesystem:copy_file`
Copy one file without reading its content into the conversation. Keeps permissions and modification time. Folders are not copied. **Fails if destination already exists.**
```
params:
  source: string (required)
  destination: string (required)
```
**Use case:** starting a new document from a template, or keeping a copy before a large edit.

### `filesystem:move_file`
Move or rename files and directories. Single operation handles both. **Fails if destination already exists.**
```
params:
  source: string (required)
  destination: string (required)
```
**Examples:**
- Rename in place: `source="/corpus/.../Old_Name.md", destination="/corpus/.../New_Name.md"`
- Move to subfolder: `source="/corpus/.../Characters/X.md", destination="/corpus/.../Characters/Senior_Staff/X.md"`
- Soft delete: `source="/corpus/.../Bad_File.md", destination="/corpus/Trash/Bad_File.md"`
- Case-only rename (two calls; a direct one is refused because Windows sees one file): `anna_keller.jpg` → `anna_keller_tmp.jpg`, then `anna_keller_tmp.jpg` → `Anna_Keller.jpg`

## Filesystem Delete Tools (2)

**Default to `Trash/` (see `move_file` above).** These two are permanent, with no undo. Use them only when the user asks for a permanent delete in those terms. The server asks the user to confirm each one and deletes nothing without a yes. When nothing was deleted, the error says why:
- **The user declined or cancelled:** stop. Leave the item where it is; don't retry, and don't move it to `Trash/`.
- **The client can't show the prompt** (Desktop chat couldn't as of 2026-12-28): say so and offer to move it to `Trash/` instead. Move it only if the user agrees.

### `filesystem:delete_file`
Permanently delete one file. Refuses folders and symbolic links.
```
params:
  path: string (required)
```

### `filesystem:delete_directory`
Permanently delete one empty folder. A folder holding anything, hidden files included, is refused; there is no recursive delete.
```
params:
  path: string (required)
```

## Filesystem Query Tools (6)

### `filesystem:list_directory`
List all files and directories in a path. Output uses `[FILE]` and `[DIR]` prefixes.
```
params:
  path: string (required)
```
**Note:** Empty directories produce no output (the call succeeds but returns nothing). To verify a directory is empty, this returning silence is the confirmation.

### `filesystem:list_directory_with_sizes`
Like `list_directory`, but each entry includes its size, and the listing can be sorted. Same `[FILE]`/`[DIR]` prefixes.
```
params:
  path: string (required)
  sortBy?: string
```
**`sortBy` values:** `"name"` (default) | `"size"`.
**Use case:** finding the largest files in a folder, or when file size informs a decision — without a separate `get_file_info` per entry.

### `filesystem:get_file_info`
File/directory metadata: size, created/modified/accessed timestamps, permissions, isDirectory, isFile.
```
params:
  path: string (required)
```
**Use case:** Check if a file exists, when last modified, or how large — without reading content.

### `filesystem:directory_tree`
Recursive JSON tree of a path. Each entry has `name`, `type` (file|directory), and `children` (for directories).
```
params:
  path: string (required)
  excludePatterns?: array[string]
  depth?: integer
```
**`depth`** limits how many levels are returned; omitted, the whole tree comes back. Set it on any large folder: the full tree of a corpus root can run to hundreds of thousands of characters.

**Use case:** Full structural snapshots when working on a specific subtree (e.g. confirming the layout under a region folder before adding new content). The `Python/build_indexes.py` script uses `os.walk` internally; in Claude work `directory_tree` is most useful for verifying complex multi-level structures at once rather than repeated `list_directory` calls.

### `filesystem:search_files`
Recursive search by glob pattern. Returns full paths.
```
params:
  path: string (required)
  pattern: string (required)
  excludePatterns?: array[string]   — default []
```
**Examples:**
- `path="/corpus/World_Building/[Setting]", pattern="**/*.md"` — every .md in that setting and its subdirs
- `path="/corpus", pattern="**/Briar*"` — every file starting with Briar
- `path="/corpus/.../[Faction]", pattern="**/*.md", excludePatterns=["Trash"]` — with exclusion

**⚠ Note:** Start the pattern with `**/` to reach subfolders; a bare `*.md` matches only the folder in `path`. Matching is case-sensitive. Pattern is glob-style, NOT regex. Matches against filenames only — for body-content search, use `corpus-search:search_corpus` instead.

### `filesystem:list_allowed_directories`
Returns the list of directories this server can access. No params.

## Corpus Search Tools (4)

Custom MCP server exposing FTS5 ranked search over the corpus. See the CORPUS SEARCH section in `file_system_instructions.md` for the high-level when-to-use guidance. Schemas:

### `corpus-search:search_corpus`
Ranked search across name, keywords, description, category, and content. Returns formatted output: ranked path list with snippets showing matched context (FTS terms wrapped in `**`). Supports three retrieval lanes via `mode`.
```
params:
  query: string (required)         — FTS5 expression (fts/hybrid) or plain text (vector)
  limit?: integer                  — default 10
  mode?: string                    — "fts" (default) | "vector" | "hybrid"
  category_filter?: string|null    — optional path-segment filter
  type_filter?: string|null        — exact match on frontmatter type:; "image" searches images by stored prompt
  missing_filter?: string|null     — name|keywords|description|type (corpus hygiene)
  show_sections?: boolean          — default true; adds the Sections: line (below)
  system?: string|null             — a registered game-system module id; searches its database, not the corpus
  representation_filter?: string|null — with system, campaign or chain: verbatim | compact | dataset, or a comma list
  campaign?: string|null           — a campaign folder name; searches that campaign's rules chain
  chain?: string|null              — layer names, lowest first, comma-separated; searches that rules chain
  per_layer?: integer|null         — with campaign or chain only: the most hits one layer may give
```
**`system` — a game-system module's own rules database.** Each module that declares an `index.cfg` has its own
database, built by `build_indexes.py --system <module>`, so rules never mix into lore results. `system` takes a
registered module id (`index_status` lists them), never a path. Its hits add an `Entry:` line — the row's key, the
module, its **representation** and its **authority** — and a `Source:` line with the source file and anchors:

- `verbatim` — the source rules text, word for word. Authority `source`.
- `compact` — condensed rules, each linked to its verbatim section. Authority `derived`: where they disagree, the
  verbatim text wins.
- `dataset` — structured records (stat blocks, gear, weapons), one row each. Authority `derived`. **Fetch the whole
  record with `get_system_record`; never read a statistic out of a `Match:` line.** Records are full-text only, so
  `mode="vector"` over datasets alone returns nothing, by design; `hybrid` returns their lexical hits.

**Exact names first.** With `system`, `campaign` or `chain`, in `fts` or `hybrid`: when the whole query is one name (plain
words, or one `"quoted phrase"`), rows with exactly that name come first and carry `Exact name match`. Quote a name that
holds punctuation. A plural or a longer name isn't exact. If more rows have that name than `limit` allows, a closing
line counts the rest. Corpus searches and `mode="vector"` don't do this.

`representation_filter` accepts one value or a comma list; an empty or invalid value, or using it without `system`,
`campaign` or `chain`, is an error. With a chain it applies to every searched layer.

**`campaign` / `chain` — a rules chain, searched layer by layer.** Give at most one of `system`, `campaign` and
`chain`. `campaign` names a campaign folder (matched case-insensitively) whose `Campaign_Profile.md` declares a
`chain`; `chain` gives the layer names directly, lowest first (e.g. `"basesys,house"`), with no campaign and so no
adaptation profile or sidecars. A chain holds at most 8 layers. The chain is resolved once, from one registry
snapshot (`index_status(campaign=... | chain=...)` shows the same resolution), and every layer database the snapshot
names is opened and checked to still be that build before any query runs.
- **Grouped by layer, most specific first.** Each indexed layer is queried in its own database with its own ranking.
  Scores from different databases are not comparable, so none are shown; each hit carries its rank within its layer.
- **The header** reports the resolved chain, each layer's role (indexed; declared loaded and not searched; or
  missing), build and source freshness, the snapshot token, whether the adaptation inputs are current (otherwise
  the retrieval is labelled non-authoritative), declared sidecars, and how many hits each layer gave. A layer
  declared loaded (`indexer.cfg` `[rules_layers] not_searched`) is listed but never searched; nothing here can
  verify that the caller has it in context.
- **Relations.** Every hit gets a `Relations:` line listing what the chain's layers have *declared* about it, with
  each declaration's status and whether its target has changed since it was declared — or "no override recorded",
  which is not a claim that the hit governs. Conflicting declarations are listed and marked unresolved; search never
  reconciles them. A hit that itself declares relations adds `Declares:` lines. Long lists are capped, and what is
  not shown is counted.
- **`Fetch:` line.** Each hit ends with the exact call that retrieves it, with its module and build filled in:
  `get_section(path=..., system=..., expected_build=...)`, or `get_system_record(system=..., entry_key=...,
  expected_build=...)` for a record.
- **Bounds.** `limit` stays the total cap (default 10, at most 200). `per_layer` caps each layer: a whole number
  from 1 to 200, default `min(5, limit)`, and an error without `campaign` or `chain`. Every layer with a hit gets one
  slot before any layer gets a second. When `limit` is smaller than the number of layers with hits, the search
  refuses and names the smallest `limit` that covers them all.
- **Refusals search nothing.** A chain that cannot be searched as declared refuses with the full resolution
  header: an unknown or unbuilt layer, a broken publication, a layered layer whose relation tables cannot be read, a
  layer both registered and declared not searched, or a layer database that changed or was rebuilt after the chain
  resolved ("search again"). Stale sources are a warning, not a refusal, and so is a chain listed against its own
  layers: one that puts a layer below the layer it extends or relates to, which the search would otherwise treat as
  the more specific of the two. `mode="vector"`/`"hybrid"` falls back to `fts` per layer, saying so, when a layer has no vector
  table. In `vector` mode that layer is searched for any of the query's words, since the query is plain language;
  in `hybrid` mode it gets the query as written.
**Modes:**
- `"fts"` *(default)* — full-text BM25; exact terms, FTS5 syntax below. Unchanged legacy behaviour.
- `"vector"` — semantic nearest-neighbour over embeddings; finds meaning-similar docs with no shared words. Query is plain language.
- `"hybrid"` — fuses fts + vector with Reciprocal Rank Fusion (`rrf_k=60`); best general recall. Score shown as `rrf`; vector mode shows `similarity` (0–1); fts shows BM25 `score`.

Vector/hybrid need an embeddings-built index; otherwise the call falls back to `fts` and says so in the header. Filters apply across all three lanes.

**FTS5 query syntax:**
- `warden` — single term (porter stem matches warden, wardens, etc.)
- `warden security` — both words present (implicit AND)
- `warden OR steward` — either term
- `"charter of passage"` — exact phrase (escape inner quotes by doubling: `""`)
- `petition NOT rejected` — boolean exclusion
- `transform*` — prefix match (matches transformed, transformation)

**`category_filter` examples:**
- `"[Setting]"` — restrict to one setting's subtree
- `"[Faction]"` — restrict to one faction's content
- `"Senior_Staff"` — restrict to that specific subfolder

**BM25 ranking weights:** name (10×), keywords (5×), description (3×), content (1×). Higher score magnitude = better match. Hits in name and frontmatter rise above pure body matches automatically.

**Common pitfalls:**
- Apostrophes are tokenizer separators: `Keller's` indexes as `["keller", "s"]`. Search `Keller` to match.
- Special characters can produce FTS5 syntax errors — wrap problem terms in double quotes or use prefix matching.
- Files without YAML frontmatter still get indexed (filename is used as name) but lose the high-weight metadata fields.

**`Sections:` line (`show_sections`, default true):** hits on documents over ~3k tokens gain a line listing their `##` sections and each section's rough token cost — e.g. `Sections: Atmosphere (~87) | Staffing Roster (~521) | Active NPCs (~1195)`. Feed one of those headings to `get_section` to read that part alone. Smaller files don't get the line: reading them whole is cheaper than the manifest plus a second call, and for character sheets it's also the better read. Roughly one indexed file in six qualifies.

### `corpus-search:get_section`
Returns a single `##` section of an indexed document instead of the whole file. Trims by **selection, not summarisation** — the section text is a verbatim slice, so prose is never rewritten. Pairs with the `Sections:` line above: search says what a document contains and what each part costs, this pulls the one that answers the question.
```
params:
  path: string (required)          — corpus-relative path, copied from a search result
  heading?: string|null            — section title; omit to list sections without bodies
  level?: integer                  — heading depth to split on, 1-6 (default 2 = ##)
  system?: string|null             — read a document from that module's database (module-relative path)
  expected_build?: string|null     — with system only: serve only from this build (a chain hit's Fetch line)
```
With `system`, only documents are addressable; asked for a dataset file, it points to `get_system_record`.

**`expected_build`** pins the fetch to the build a chain search hit came from. It must be a build id, and must be
the build the registry publishes now; if the module has been rebuilt since, the call refuses ("search again")
rather than answer from the new build. A served section names its build in the header (`[build <id>]`). Without
`system` it is an error; omitted, the output is unchanged.
**Heading matching is forgiving.** Case, whitespace, and dash style are normalized, and a unique prefix or substring is enough — `"supply cadence"` resolves `"The Estate's Week — Supply Cadence"`. An ambiguous request returns the candidates rather than guessing; an unmatched one returns the full section list.

**Content comes from the index, not from disk** — `path` is matched for equality against `corpus_fts.path`, so only indexed documents are addressable, and results reflect the last index build (check `index_status`). Sections are derived on the fly; nothing about them is stored.

**Use case:** a search hit on a 30k-char reference document. Instead of reading all ~7,900 tokens to reach one section, call `get_section(path, "NPC Discovery Protocol")` for ~480. Measured end-to-end on a representative query: ~9,400 tokens → ~2,200.

**Degrades explicitly, never silently:** a file with no headings at `level`, or one the indexer stores path-only (`[context_limits] = 0`), returns a message saying so rather than an empty or partial section.

### `corpus-search:get_system_record`
Fetches one whole structured record from a module's datasets — every field, and its whole source object with all
anchors. Give exactly **one** selector: `entry_key` as a search hit prints it, or `dataset` together with
`record_id`. Both, neither, a partial pair, another module's key or a document key is refused.
```
params:
  system: string (required)        — a registered game-system module id
  entry_key?: string|null          — "rec:<dataset>/<id>", copied from a search hit
  dataset?: string|null            — with record_id: the dataset's declared name
  record_id?: string|null          — with dataset: the record's id
  expected_build?: string|null     — serve only from this build (a chain hit's Fetch line)
```
`expected_build` works as for `get_section`: the record is served only while that build is the published one, and a
served record names it (`· build <id>`). It also reads records from a layered (schema-3) module, which a chain hit
may name.
**Use case:** a GM resolving a hit needs the exact stat block. Search finds the record's key; this returns the record
itself, so a statistic is never reconstructed from a snippet or from memory.

### `corpus-search:index_status`
Returns the database path, total indexed file count, vector-lane availability, and last-built timestamp, and lists
the registered module databases.
```
params:
  system?: string|null             — report one module database instead of the corpus
  campaign?: string|null           — report how a campaign's rules chain resolves
  chain?: string|null              — report how an explicit chain (layer names, lowest first) resolves
```
With `system`, it reports the module's published build and row counts, whether the registry and database agree,
and — recomputed from the module's own files, not trusted from the build — whether its sources have **changed since
the build**. A consistent publication is not proof of freshness; the two lines answer different questions.
`system` reads non-layered (schema-2) modules; for a layered module it says so and points to `chain=`.

With `campaign` or `chain` (at most one of the three), it reports how that rules chain resolves, exactly as a chain
search would: each layer's role, build and source freshness, the snapshot token, whether the adaptation inputs are
current, declared sidecars, and — when a chain search would refuse — every reason why. It is read-only and searches
nothing.

When the builder has logged builds, two further lines report what the last build actually cost — runtime, whether it was cold or reused cached embeddings, the FTS/embed split, which path invoked it — and the median and range over recent builds. A build labelled **last logged build** rather than *last build* did not produce the index you are querying; treat its numbers as background, not provenance.

**Use case:** Before relying on a search result for time-sensitive work, confirm the index is fresh. If `index_status` shows the build is older than a recent corpus change, prompt the user to refresh. The cost lines answer a different question — whether a rebuild is a sub-second reindex or a full re-embed — before you ask for one.

## Index Tools (1)

Custom MCP server for refreshing the on-disk indexes. See the INDEX REBUILD section in `file_system_instructions.md` for when-to-use guidance.

### `index-tools:rebuild_indexes`
Runs `build_indexes.py` directly via subprocess (not the bat — the bat ends with `pause` and would hang). Optionally returns fresh content based on the `load` parameter.
```
params:
  load?: string|null   — None | "directory" | "with_files" | "search_status"
  system?: string|null — rebuild one game-system module's database instead of the corpus
```
**`system`** rebuilds and publishes only that module's search database; the corpus is untouched and `load` must be
omitted. A failed build publishes nothing, and the previous database stays live.

**`load` values:**
- `None` (default) — rebuild only; return summary of both build steps
- `"directory"` — summary + fresh `directory_index.md` Claude section
- `"with_files"` — summary + fresh `directory_index_with_files.md` Claude section
- `"search_status"` — summary + corpus search index_status output (file count + timestamp)

**Returns:** Formatted text starting with `[OK] Indexes rebuilt successfully.` followed by the build output. If `load` is non-None, requested content is appended below a `=` separator. On failure, returns stdout/stderr for diagnosis.

## Transcript (1)

Custom MCP server capturing session transcripts from a claude.ai share page. **Runs natively on the host, not in the Docker stack** — it drives a real browser, and claude.ai's bot check refuses headless ones. See `System_Documentation/Transcript_Capture.md`.

### `transcript:capture_session_transcript`
Captures a public share page to a raw JSONL archive, then derives the readable markdown transcript from it. Writes two files: the transcript into the campaign's `Logs/`, and the raw capture into `World_Building/raw_transcript_archive/`.
```
params:
  share_url: string        — https://claude.ai/share/<id>, publicly shared
  campaign: string         — campaign folder name, e.g. "Old_Mill"
  session: string          — zero-padded session number, e.g. "02"
  in_game_date?: string    — in-game date/time from the checkpoint
  location?: string        — where play ended
  keywords?: string        — extra comma-separated tags
  overwrite?: boolean      — replace an existing capture (default false)
```

**Getting the link (ask the player):** share button at the upper right of the conversation → select "only people invited" → open that dropdown → "anyone with the link" → Save → wait for it to verify → copy link. A still-restricted link redirects to sign-in and is refused with that as the reason.

**Tell the player to stop sharing once it reports success.** The written files are the artifact; the link is only transport, and revoking it does not affect a completed capture.

**`in_game_date` is not derivable from the capture.** Carry it from the checkpoint you just wrote — omitting it drops a field the transcript would otherwise have, and a later regeneration cannot recover it.

**`keywords` must be plain words.** The FTS tokenizer splits on underscores and hyphens, so `session_2` indexes as `session` + `2` and narrows nothing. Session-level precision comes from `type_filter` and `category_filter`, not keywords.

**Returns:** `[OK] Transcript captured.` plus both steps' output and the two written paths. On failure, an error naming the cause — a restricted link, a bot challenge, an unknown campaign folder, or an existing capture. **Nothing is written on a failed capture**, so there is no partial file to clean up. If capture succeeds but the cleaner fails, the raw archive is intact and the transcript can be rebuilt from it without recapturing.

**Hardcoded paths:** The tool can only run the known build scripts and only read the known index files. No parameter accepts a path from the caller. The corpus-search server's database is read-only here as well — the rebuild path goes through the build script, not the server.

**Timeout:** 300 seconds on the build subprocess — set high deliberately, because a cold vector build downloads the embedding model and re-embeds every document, which legitimately runs past a short timeout. Sub-second runtime in normal use (warm rebuild typically ~0.6s total).

**Use cases by `load` value:**
- `"directory"` — predicted path failed; need fresh tree
- `"with_files"` — about to do filesystem-intensive work
- `"search_status"` — corpus-search returned empty; confirm index rebuilt
- `None` — user mentioned structural changes; refresh proactively without immediate read

## Series Search Tools (3)

Custom MCP server (`Python/series_search_mcp_server.py`) exposing FTS5 search over an external prose-series database. **Which database is mounted, and what it is used for, is project-specific** — see `World_Building/Project_Profile.md` > SERIES SEARCH BINDING. See STEP 6 SERIES SEARCH in `file_system_instructions.md` for when-to-use guidance; full schema/pipeline detail in `System_Documentation/Series_Search_Server.md`.

### `series-search:search_chapters`
FTS5 keyword search across the series database. Returns ranked results with chapter number, title, arc, series name, and a snippet highlighting matched terms.
```
params:
  query: string (required)         — FTS5 expression, see syntax below
  series?: string|null             — one series within a merged db; valid values depend on the mounted database
  db?: string|null                 — corpus-relative path to a .db; default from SERIES_DEFAULT_DB
  limit?: integer                  — default 10, capped at 200
```
**FTS5 query syntax (tokenizer gotchas — hyphens and dots are separators):**
- `dreadnought` — single term
- `dreadnought convoy` — both terms present (AND)
- `"heavy plasma"` — exact phrase (plain words only)
- `dreadnought OR frigate` — either term
- `mech*` — prefix match (mech, mechs, mechanical)
- `X318` or `"X 318"` — hyphenated designations: drop the hyphen or use a quoted phrase with a space. Bare `X-318` parses as `X NOT 318`.
- `Vel nir` — dot-separated names: split on the dot (`Vel.nir` won't tokenize correctly)

### `series-search:get_chapter`
Full text of a chapter by exact `chapter_num` match.
```
params:
  chapter_num: string (required)   — e.g. "499", "CLASSIFIED", "0.1.3", "Prologue"
  series?: string|null             — required when the same chapter_num exists in multiple series
  db?: string|null                 — corpus-relative path; default from SERIES_DEFAULT_DB
```

### `series-search:list_series`
Overview of a database: series names, chapter counts, arc breakdown. Good for orientation before searching.
```
params:
  db?: string|null                 — corpus-relative path; default from SERIES_DEFAULT_DB
```

**Default database:** project-specific — see `World_Building/Project_Profile.md` > SERIES SEARCH BINDING.

## Schema verification command

If any schema above appears wrong or a tool returns an unexpected parameter error:
```
tool_search(query="<keyword that matches the tool>")
```
This loads the live tool definition from the MCP server and shows the current schema. Update this reference if the live schema differs from what's documented here.

---

INDEX REFRESH TOOLING
=====================

One build script produces three derived files. All three are gitignored.

| File | Built by | Purpose |
|------|----------|---------|
| `index/directory_index.md` | `Python/build_indexes.py` | Compressed directory tree, dirs only (loaded at session start) |
| `index/directory_index_with_files.md` | `Python/build_indexes.py` | Directory tree with full file list (load on demand) |
| `index/search_index.db` | `Python/build_indexes.py` | SQLite FTS5 index for `corpus-search` MCP server |

`build_indexes.py` produces all three outputs from a single `os.walk` pass, replacing `build_directory_indexes.py` and `build_search_index.py` (unified 2026-05). Those superseded scripts are gone — recoverable from git history if ever needed.

## Vector lane

`build_indexes.py` accepts a `--no-vectors` flag for FTS-only builds, skipping the embedding pass entirely. When embeddings are included, they're cached by content hash (`embed_cache`) so warm rebuilds only re-embed files that actually changed and stay sub-second; a cold build (fresh DB, or first run after an embedding-model change) re-embeds everything and takes roughly a minute. See `System_Documentation/Indexer.md` for full detail — not duplicated here.

## Three ways to refresh

**`index-tools:rebuild_indexes` (preferred for in-session refreshes)** — Claude calls this directly. Runs `build_indexes.py` via subprocess, optionally returns fresh content. See TOOL SCHEMA REFERENCE > Index Tools above.

**`Python/refresh_indexes.bat` (preferred for manual user refreshes)** — Double-click from Explorer. Runs `build_indexes.py` with errorlevel chaining and end-of-run pause. **Cannot be called from the MCP server** — the trailing `pause` would hang any subprocess invocation.

**Direct script invocation (rare):**
```cmd
cd D:\claude\filesystem\Python
python build_indexes.py            # interactive: pauses for Enter
python build_indexes.py --no-pause # automated
```

## `--no-pause` flag

The build script accepts `--no-pause` to skip the "Press Enter to exit" prompt. The bat file passes this flag for unattended execution. The MCP server passes this flag plus `stdin=subprocess.DEVNULL` as defense-in-depth so any rogue read would EOF immediately.

## Runtime stats

Each build script prints a `Runtime:` line in its summary block (e.g. `0.063s`). Display-only — never written to the index files themselves — for sanity-checking that nothing has gotten unexpectedly slow.

---

TEMPLATES
=========

Located: `Core_Rules/Templates/` — Copy and adapt, never edit originals.

**Content templates:**
- `Character_Sheet_Template.md` — NPC/PC profile (appearance, personality, goals, relationships, routine)
- `Location_Brief_Template.md` — Scene population (staffing, NPC presence, environmental detail)
- `Faction_Organization_Template.md` — Guild/institution (roles, income, influence, alliances, restrictions)
- `Noble_House_Template.md` — Political family (crest, territory, members, alliances, rivalries)
- `Scenario_Template.md` — Adventure outline (overview, setup, key events, hooks, mechanics)
- `Scenario_Package_Template.md` — Operational playbook pairing with a Scenario file: explicit NPC logic, voice anchors, file references, conditional responses for the runtime GM model
- `Timeline_Template.md` — Setting-level calendar and event log (current date, active threads, resolved)
- `Scenario_Timeline_Template.md` — Per-scenario calendar; day-by-day progression within one scenario, referencing the Master Calendar
- `Day_Brief_Template.md` — Session-ready daily brief; output of the prep chat, input for the play chat
- `Skill_Tree_Block.md` — Skill block for a PC sheet using the Emergent Skill Tree System

**Session documentation chain** (start with the System Guide — it explains how the other five fit together):
- `Session_Summary_System_Guide.md` — How the post-session documentation system works and when to use each component
- `Post_Session_Checklist.md` — Claude's process: what to update and in what order at checkpoint or session end
- `Session_Summary_Quick_Capture.md` — Output template for the saved summary `.md`
- `Checkpoint_Template.md` — Auto-generated save point: character state, NPCs, plot threads, world continuity
- `Session_Transcript_Stub.md` — Stub for the player to paste verbatim play into; the archive layer beneath summaries
- `Session_Log_Template.txt` / `Session_Log_Condensed.txt` — Summary templates despite the names; not verbatim records

**Generator saves:**
- `Perchance_Campaign_Template.json` — Skeleton campaign config for Perchance generators (genre, tone, tech era, stat-check display)
- `template.ai-story.json` — Perchance `ai-story` save format. ⚠ Despite the name, the local copy is a *populated* save rather than a skeleton, so it is not a usable template and is excluded from the public engine repository. Gut it to an empty schema before treating it as one.

**Usage:** Copy template → rename to match content → replace every bracketed placeholder, **including `type: template`** → update keywords/description. Once a placeholder holds real text the surrounding quotes can be dropped; leaving them is harmless.

---

FILE FORMAT STANDARDS
=====================

**.md files:**
- Lines 1–4: YAML frontmatter
- Line 5: blank
- Line 6+: Markdown content
- Character files: `First_Last.md` (portrait: `First_Last.jpg`)

**⚠ Bracketed placeholders in frontmatter must be quoted.** `name: [Character Name]` parses as a *list*, and `name: [Setting] Timeline` is invalid YAML that discards the entire frontmatter block silently. Write `name: "[Character Name]"`. `keywords:` is the exception — it is genuinely a list and stays unquoted. Full explanation and failure table in `file_system_instructions.md` > NAMING & METADATA.

**.txt files (prose and creative directories only):**
- No required header. The legacy `<meta>...</meta>` pseudo-XML tag from early in the project is deprecated; new `.txt` files don't need it.
- `.md` is also acceptable and is the preferred format for new creative work.

**.py files (Python/ only):**
```python
# name: Script Name
# keywords: [keyword1, keyword2]
# description: What this script does
#
# Human-readable top-level description
#
# Command line arguments:
#   --dry-run: Preview without executing (modification scripts only)
#   --no-pause: Skip end-of-run pause (rebuild scripts only)
```

---

PYTHON SCRIPTS PROTOCOL
========================

> **Authoritative source:** `Python_Scripts_Protocol.md` (terse rules) and `System_Documentation/Python_Scripts.md` (full conventions with reasoning). This section is a summary — load those documents when writing or debugging scripts.

- Last verified Python version: 3.14.3
- Scripts live in two places, and **only the first ships with this repository**: the index builder and MCP servers are in `Python/` (visible to you under `/corpus/Python/`); corpus maintenance and conversion scripts (naming validation, session summaries, content pipelines) live outside the corpus entirely and are **not part of this repo**. You can't see those via `/corpus` — running or editing them is a Claude Code (dev-side) concern; ask the user. On the authoring machine they sit under `D:\Claude\projects\`.
- To run a `corpus-infra` script from CMD: `cd D:\claude\filesystem\Python && python script_name.py [options]`
- if writing a cmd line call or a /bat file to run a cript, use 'python' instead of 'python3'

## Two script categories with different conventions

**Modification scripts** — write to or rename corpus files. These live in the not-shipped maintenance directory; the conventions below apply to any you write yourself.

- Must support `--dry-run` flag for preview
- Must require user confirmation before modifying files
- Must preview all proposed changes before applying

**Rebuild / read-only scripts** — generate derived artifacts (indexes, exports), never modify corpus files. Example: `build_indexes.py`.

- No `--dry-run` needed (no destructive action on corpus)
- Run freely from CMD or via `refresh_indexes.bat` or `index-tools:rebuild_indexes`
- Support `--no-pause` for unattended execution from automation paths

## Naming validation

A representative modification script, from the not-shipped maintenance directory:

```cmd
python <maintenance-scripts>\validate_naming.py --root "D:\Claude\filesystem\World_Building"
```
Scans for naming violations (spaces, ampersands, apostrophes), previews fixes, requires approval. Modification script — supports `--dry-run`. Resolves the corpus via the `CORPUS_ROOT` env var (fallback `D:\Claude\filesystem`). Shown as a worked example of the conventions above, not as something this repository provides.

---

METADATA MAINTENANCE
====================

After significant work on a file, re-read and re-evaluate its metadata (YAML frontmatter for .md files, header comments for .py files). Update keywords and description to reflect current content. Keeps the corpus search index reliable, since name/keywords/description are weighted highest in BM25 ranking.

When a file's metadata changes, the next index rebuild picks up the new values automatically — no manual reindex step needed. Trigger via `index-tools:rebuild_indexes` (Claude-driven) or `refresh_indexes.bat` (manual).

---

GIT BRANCHING (Experiments)
===========================

For major mechanics changes or alternative world states:
```cmd
git branch experimental/[short-description]
git checkout experimental/[short-description]
```
Work, test, then keep or discard. Optional for solo work.
