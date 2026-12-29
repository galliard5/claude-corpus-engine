#!/usr/bin/env python3
"""
mutate_exact_names.py — In-memory mutation checks for the exact-name rule.

Each mutant is search_mcp_server.py with one part of the rule broken, executed into the module's own namespace in a
process of its own; then test_exact_names runs, and the mutant is covered when at least one test fails or errors. No
file is edited; the tests use temporary directories only.

Usage:
    python mutate_exact_names.py [--jobs N] [--no-pause]

Command line arguments:
    --jobs N     Mutants run at once (default 6)
    --no-pause   Skip end-of-run pause

# changed 2026-12-28: created with the exact-name rule.
# changed 2026-12-28: Codex's review of the first version: its three escaped faults, the deadline, the word count.
# changed 2026-12-28: Codex's second review: faults for the one-pass comparison in place of the batched one's.
"""

import argparse
import io
import sys
import time
import unittest
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
SOURCE = (HERE / "search_mcp_server.py").read_text(encoding="utf-8")

MUTANTS = [
    ("control: nothing changed", "", ""),
    # ---- when it applies
    ("on for the main corpus", 'exact_names = bool(system) and mode != "vector"', 'exact_names = mode != "vector"'),
    ("on for a vector request that falls back (single)", 'exact_names = bool(system) and mode != "vector"',
     "exact_names = bool(system)"),
    ("on for a vector request that falls back (chain)", 'exact_names = mode != "vector"                  #',
     "exact_names = True  #"),
    ("off for hybrid", '    if exact_names and mode != "vector":', '    if exact_names and mode == "fts":'),
    ("off in chains", "per_layer + 1, exact_names, guard)[0]", "per_layer + 1, False, guard)[0]"),
    ("operators count as plain words", 'and not {"AND", "OR", "NOT", "NEAR"} & set(re.split(r"[ \\t\\r\\n]+", q))', ""),
    ("U+00A0 taken for an operator boundary", 'set(re.split(r"[ \\t\\r\\n]+", q))', "set(q.split())"),
    ("no longest name", "return name if len(name) <= _MAX_NAME_CHARS else None", "return name"),
    ("long names refused", "return name if len(name) <= _MAX_NAME_CHARS else None", "return name if len(name) < 80 else None"),
    ("part of a query is enough", "    m = _QUOTED_RE.fullmatch(q)", "    m = _QUOTED_RE.match(q)"),
    ("a doubled quote is not decoded", """name = m[1].replace('""', '"')""", "name = m[1]"),
    ("any index will do", 'return bool(row) and " ".join(row["sql"].split()) == _FTS_DECLARATION', "return True"),
    ("the declared tokenizer read past a comment", 'return bool(row) and " ".join(row["sql"].split()) == _FTS_DECLARATION',
     "return \"tokenize = 'porter unicode61'\" in row['sql']"),
    # ---- what counts as the same name
    ("accents kept apart", "tokenize = 'unicode61')\")", "tokenize = 'unicode61 remove_diacritics 0')\")"),
    ("names never compared, only counted", "lambda text: _words(text) == want", "lambda text: _words(text) and True"),
    ("the same words in any order", "lambda text: _words(text) == want", "lambda text: sorted(_words(text)) == sorted(want)"),
    ("the stored count not used", "CASE WHEN substr(d.sz, 2, ?) = ? THEN", "CASE WHEN substr(d.sz, 2, ?) = ? OR 1 THEN"),
    ("the name read before its count", "AND CASE WHEN substr(", "AND same_name(c.c1) AND CASE WHEN substr("),
    ("another column taken for the name", "same_name(c.c1) END", "same_name(c.c2) END"),
    ("another column taken for the key", "c.c6 AS entry_key", "c.c0 AS entry_key"),
    ("a mark splits a word", "learned[c] = term[1:-1]", "learned[c] = term[1:-1] or ' '"),
    ("half of each block never learned", "    learned = {}\n", "    block, learned = block[:128], {}\n"),
    ("the folding table never emptied", "if len(self) >= self._MOST:", "if False:"),
    ("the stored count read from the wrong column", "substr(d.sz, 2, ?)", "substr(d.sz, 1, ?)"),
    ("long names' counts read as one byte", "return bytes([n]) if n < 128 else bytes([0x80 | n >> 7, n & 0x7F])",
     "return bytes([n & 0x7F])"),
    ("only the first 49 rows considered", "            total += 1\n", "            total += 1\n            if total > 49:\n                break\n"),
    # ---- order, filters and scores
    ("the filters dropped", "= _exact_name_rows(conn, query, match_expr, subquery_filters, subquery_params, limit)\n",
     "= _exact_name_rows(conn, query, _wrap_query(query), [], [], limit)\n"),
    ("shown with a narrower query's score", "    rows = _fts_lane(conn, match_expr, [",
     """    rows = _fts_lane(conn, f'{match_expr} AND name : "{" ".join(want)}"', ["""),
    ("chosen without the score", "yield row[\"rank\"], row", "yield 0, row"),
    ("chosen without the key", "row[\"entry_key\"], row[\"rowid\"]\n", "-row[\"rowid\"], row[\"rowid\"]\n"),
    ("the worst kept", "heapq.nsmallest(limit", "heapq.nlargest(limit"),
    ("the ordinary list skipped one row early", "len(exact[0]) >= limit else", "len(exact[0]) >= limit - 1 else"),
    ("ties reversed", 'ties=", f.entry_key")', 'ties=", f.entry_key DESC")'),
    ("ties left to chance", 'ties=", f.entry_key")', 'ties=", -f.rowid")'),
    ("ordered by the printed score", "ORDER BY rank{ties}", "ORDER BY round(rank, 2){ties}"),
    ("applied after the cut", "            scored = _exact_names_first(*exact, scored, limit)",
     "            have = {r['rowid'] for r, _ in scored}\n"
     "            scored = _exact_names_first([r for r in exact[0] if r['rowid'] in have], exact[1], scored, limit)"),
    ("a row shown twice", ' for r, s in scored if r["rowid"] not in ids])[:limit]', " for r, s in scored])[:limit]"),
    ("the limit exceeded", ' for r, s in scored if r["rowid"] not in ids])[:limit]', ' for r, s in scored if r["rowid"] not in ids])'),
    ("the rest dropped", "    return (first + [(r, s) for r, s in scored if r[\"rowid\"] not in ids])[:limit]",
     "    return first[:limit]"),
    # ---- what is shown
    ("no marker", '    if row.get("exact_names"):', "    if False:"),
    ("a marker on every hit", '    if row.get("exact_names"):', "    if True:"),
    ("a lexical score called rrf", ', "score_label": "score"}', "}"),
    ("hidden rows not counted (single)", "    if hidden:\n        lines.append(f\"(+", "    if False:\n        lines.append(f\"(+"),
    ("hidden rows not counted (chain)", "            if hidden:", "            if False:"),
    ("only the shown rows counted", '"exact_names": total,', '"exact_names": len(exact),'),
    # ---- the search's one deadline
    ("no check before an answer goes back", "        _check_deadline(guard)\n        if exact[0]:", "        if exact[0]:"),
    ("checked only when a row has the name", "        _check_deadline(guard)\n        if exact[0]:\n",
     "        if exact[0]:\n            _check_deadline(guard)\n"),
    ("the deadline not handed over (single)", "limit, exact_names, guard)\n", "limit, exact_names)\n"),
    ("the deadline not handed over (chain)", "per_layer + 1, exact_names, guard)[0]", "per_layer + 1, exact_names)[0]"),
    ("an abort that isn't recorded as a timeout", "if guard is not None and guard():", "if guard is not None and time.monotonic() > guard._deadline:"),
    ("the hidden count forgets what is shown", "return shown[0] - len(shown) if shown else 0", "return shown[0] if shown else 0"),
]

EQUIVALENT: set = set()


def run(job) -> tuple:
    name, old, new = job
    if old and SOURCE.count(old) != 1:
        return name, f"NEEDLE FOUND {SOURCE.count(old)} TIMES", 0
    sys.path.insert(0, str(HERE))
    import search_mcp_server as srv
    src = SOURCE.replace(old, new) if old else SOURCE
    try:
        exec(compile(src, srv.__file__, "exec"), srv.__dict__)
    except Exception as e:
        return name, f"DOES NOT LOAD: {e}", 0
    suite = unittest.defaultTestLoader.loadTestsFromName("test_exact_names")
    res = unittest.TextTestRunner(stream=io.StringIO(), verbosity=0).run(suite)
    return name, "ran", len(res.failures) + len(res.errors)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--no-pause", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    with ProcessPoolExecutor(a.jobs, max_tasks_per_child=1) as ex:
        results = list(ex.map(run, MUTANTS))
    bad = 0
    for i, (name, state, fails) in enumerate(results):
        ok = state == "ran" and (fails == 0 if i == 0 or name in EQUIVALENT else fails > 0)
        bad += not ok
        print(f"  {'ok  ' if ok else 'MISS'}  {name}: {state}, {fails} failing{' (equivalent)' if name in EQUIVALENT else ''}")
    print(f"\nRESULT: {len(results) - bad} of {len(results)} as expected\nRuntime: {time.time() - t0:.1f}s")
    if not a.no_pause:
        input("Press Enter to exit...")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
