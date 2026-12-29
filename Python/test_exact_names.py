#!/usr/bin/env python3
"""
test_exact_names.py — Self-test for the exact-name rule: in a module or chain search whose whole query is one name,
rows with exactly that name come first.

Everything runs in process against made-up modules in temporary directories. The server as it was committed before the
rule (BEFORE) runs beside the working tree's on the same databases: it says what "today's order" and "today's output"
are. Which names are equal is decided here by oracle_words, which shares no code with the server.

THE CONTRACTS THESE TESTS PIN
  Applies      system= and each searched layer of a chain; mode "fts" or "hybrid" as ASKED FOR, whatever it falls back
               to; a query that is one complete quoted phrase, or plain words only. Never the corpus, never "vector".
  Same name    the same words in the same order, split as the index's tokenizer splits them, without stemming. Case and
               accents are ignored as the index ignores them; nothing else is folded.
  Order        rows with that name first, by their full score for the USER'S query, then entry key; then today's list in
               today's order without them. Decided before the list is cut to limit, and in hybrid before either lane's
               own cut can hide a row. Every filter still holds.
  Output       such a row is marked, keeps its lexical score and label in hybrid too, and rows with that name that did
               not fit are counted (per layer in a chain). With no such row, output is byte-identical to BEFORE.

Usage:
    python -m unittest test_exact_names -v
    python test_exact_names.py [--no-pause]

Command line arguments:
    --no-pause   Skip end-of-run pause

# changed 2026-12-28: created with the exact-name rule.
# changed 2026-12-28: Codex's review of the first version: TestEdges (full score, many near misses, long names, U+00A0,
#   folding, the stored word count) and TestDeadline; an index declared any other way is left alone.
# changed 2026-12-28: Codex's second review: the comparison is one pass inside the search's own SQL (many rows with the
#   name, names of one length, the folding table against the tokenizer).
"""

import argparse
import json
import re
import subprocess
import sys
import time
import types
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import build_indexes as bi       # noqa: E402
import search_mcp_server as srv  # noqa: E402
import system_index as si        # noqa: E402
from test_chain_search import ChainFixture  # noqa: E402
from test_layers import make_layer, manifest, write  # noqa: E402

BEFORE = "5c72e60"               # the last commit before the rule
MARK = "   Exact name match"
HIT = re.compile(r"^(\d+)\. \[(\w+): ([\d.]+)\] (\S+)$", re.M)
FILL = "Plain words that say nothing about the matter at hand. " * 40


def before_server():
    src = subprocess.run(["git", "-C", str(HERE), "show", f"{BEFORE}:Python/search_mcp_server.py"],
                         capture_output=True, check=True).stdout.decode("utf-8")
    mod = types.ModuleType("search_mcp_server_before")
    mod.__file__ = str(HERE / "search_mcp_server.py")
    exec(compile(src, "search_mcp_server_before.py", "exec"), mod.__dict__)
    return mod


OLD = before_server()


def oracle_words(text):
    """The words of a name: runs of letters, numbers and private-use characters, lower case, accents dropped."""
    out, word = [], ""
    for ch in unicodedata.normalize("NFD", text):
        cat = unicodedata.category(ch)
        if cat == "Mn":
            continue
        if cat[0] in "LN" or cat == "Co":
            word += ch.lower()
        elif word:
            out.append(word)
            word = ""
    return out + ([word] if word else [])


def rec(i, name, text="", **extra):
    return {"id": i, "name": name, "dataset": "things", "kind": "thing", "text": text, **extra}


THINGS = (
    [rec("t/lantern", "Brass Lantern", FILL),
     rec("t/lantern-cursed", "Cursed Brass Lanterns", "Some brass lanterns are cursed. A cursed brass lantern bites."),
     rec("t/lanterns", "Brass Lanterns", "Several."),
     rec("t/lantern-twice", "Brass Brass Lantern", "Odd."),
     rec("t/card", "Index Card", "It mentions a brass lantern, and the brass lantern again."),
     rec("t/pointer", "Pointer", "", target="thing:brass-lantern")]
    + [rec(f"t/kettle-{x}", "Copper Kettle", "A kettle.") for x in "zay"]
    + [rec(f"t/whistle-{i:02}", "Tin Whistle", "Toot. " * i) for i in range(12)]
    + [rec("t/harbor", "Grey Harbor", FILL)]
    + [rec(f"t/chart-{i:02}", f"Grey Harbor Grey Harbor {i}", "Grey harbor.") for i in range(60)]
    + [rec("t/rope", "Rope (50 feet)", FILL), rec("t/rope-frayed", "Frayed Rope (50 feet)", "Rope 50 feet."),
       rec("t/salt", "Salt, Coarse", FILL), rec("t/salt-sack", "Sack of Salt, Coarse", "Salt coarse."),
       rec("t/board", "Sword AND Board", FILL), rec("t/board-old", "Old Sword AND Board", "Sword and board."),
       rec("t/key", 'The "Old" Key', FILL), rec("t/key-ring", 'Ring for The "Old" Key', "The old key."),
       rec("t/ledger", "Café Ledger", FILL), rec("t/ledger-lost", "Lost Cafe Ledger", "Cafe ledger."),
       rec("t/sup", "Tile m²", FILL), rec("t/digit", "Tile m2", FILL), rec("t/tiles", "Broken Tile m2", "Tile m2."),
       rec("t/glove", "left_hand glove", FILL), rec("t/glove-odd", "Odd left hand glove", "Left hand glove."),
       rec("t/marks", "!!!", "Three marks."), rec("t/fire", "Signal Fire", FILL)])
PAGES = {"fire.md": "---\nname: Signal Fire\ntype: rules\nkeywords: [beacon]\ndescription: d\n---\n" + FILL,
         "smoke.md": "---\nname: Smoke from a Signal Fire\ntype: rules\n---\nSignal fire. Signal fire.\n",
         "plain.md": "# Plain\n\nA brass lantern hangs here beside a signal fire.\n"}


def vec(text):
    """A made-up embedding: a direction set by whether the text is about smoke, so the vector lane has an order."""
    v = [0.001 * (sum(map(ord, text)) % 97)] * bi.embedding.EMBED_DIM
    v[0 if "moke" in text else 1] = 5.0
    n = sum(x * x for x in v) ** 0.5
    return [x / n for x in v]


class NameFixture(ChainFixture):
    """ChainFixture plus `names`, a module of made-up things."""
    VECTORS = False

    def setUp(self):
        super().setUp()
        d = self.root / "Game_Systems" / "Names"
        write(d / "names.md", manifest("names", resolution="defined"))
        for f, t in PAGES.items():
            write(d / "pages" / f, t)
        write(d / "data" / "things.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in THINGS))
        write(d / "index.cfg", "[system]\nmodule = names\n\n[representation verbatim]\npath = pages\nauthority = source\n"
                               "include = *.md\n\n[representation dataset]\npath = data\nauthority = derived\n"
                               "include = *.jsonl\n")
        with mock.patch.object(bi.embedding, "embed_documents", side_effect=lambda ts: [vec(t) for t in ts]):
            self.names = bi.build_and_publish(self.root, self.index, d / "index.cfg", build_vectors=self.VECTORS)

    def module(self, mid, records):
        """Build and publish one more module holding `records`, in this order."""
        d = self.root / "Game_Systems" / mid.capitalize()
        write(d / f"{mid}.md", manifest(mid, resolution="defined"))
        write(d / "data" / "things.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
        write(d / "index.cfg", f"[system]\nmodule = {mid}\n\n[representation dataset]\npath = data\nauthority = "
                               f"derived\ninclude = *.jsonl\n")
        bi.build_and_publish(self.root, self.index, d / "index.cfg", build_vectors=False)
        return mid

    def run_on(self, server, query, **kw):
        with mock.patch.object(server, "_CORPUS_ROOT", self.root), \
                mock.patch.object(server, "SYSTEMS_DIR", si.systems_dir(self.index)), \
                mock.patch.object(server, "RULES_CFG_PATH", self.cfg_path), \
                mock.patch.object(server, "DB_PATH", self.index / "search_index.db"), \
                mock.patch.object(bi.embedding, "embed_query", side_effect=vec):
            return server.search_corpus(query=query, **kw)

    def new(self, query, **kw):
        return self.run_on(srv, query, **({"system": "names"} | kw))

    def old(self, query, **kw):
        return self.run_on(OLD, query, **({"system": "names"} | kw))

    def blocks(self, out):
        """[(entry key, label, score, the hit's lines without its number)] in order."""
        ms = list(HIT.finditer(out))
        res = []
        for i, m in enumerate(ms):
            body = out[m.end():ms[i + 1].start() if i + 1 < len(ms) else len(out)].split("\n\n")[0].rstrip("\n")
            res.append((re.search(r"^   Entry: (\S+)", body, re.M)[1], m[2], m[3], m[4] + body))
        return res

    def key_name(self):
        return {f"rec:things/{r['id']}": r["name"] for r in THINGS} | {"doc:pages/fire.md": "Signal Fire",
                                                                      "doc:pages/smoke.md": "Smoke from a Signal Fire",
                                                                      "doc:pages/plain.md": "plain"}

    def check_rule(self, query, name, limit, **kw):
        """The whole contract for one query, from the committed server's full list and the oracle."""
        full = self.blocks(self.old(query, limit=200, **kw))
        names = self.key_name()
        want = oracle_words(name)
        lex = full if kw.get("mode", "fts") == "fts" else self.blocks(self.old(query, limit=200, **(kw | {"mode": "fts"})))
        exact = [b for b in lex if oracle_words(names[b[0]]) == want]
        exact.sort(key=lambda b: (-self.score(query, b[0]), b[0]))
        ids = {b[0] for b in exact}
        base = full if kw.get("mode", "fts") == "fts" else self.blocks(self.old(query, limit=limit, **kw))
        rest = [b for b in base if b[0] not in ids]
        expect = [(b[0], b[1], b[2], b[3].replace("\n   Keywords:", f"\n{MARK}\n   Keywords:", 1)) for b in exact]
        expect = (expect + rest)[:limit]
        out = self.new(query, limit=limit, **kw)
        got = self.blocks(out)
        self.assertEqual([g[0] for g in got], [e[0] for e in expect], f"{query!r} limit {limit} {kw}")
        self.assertEqual(got, expect)
        self.assertEqual(out.count(MARK), min(len(exact), limit))
        hidden = len(exact) - limit
        self.assertEqual("with exactly this name" in out, hidden > 0)
        if hidden > 0:
            self.assertIn(f"(+{hidden} more with exactly this name, not shown.", out)
        self.assertTrue(out.startswith(f"Found {len(expect)} result(s) for: {query} ["), out[:80])
        return [g[0] for g in got], len(exact)

    def score(self, query, key):
        """The full, unrounded score of one row for the user's own query."""
        r = self.gen_rows("names", "SELECT entry_key, -bm25(corpus_fts, 0.0, 10.0, 5.0, 3.0, 0.0, 1.0) FROM corpus_fts "
                                   "WHERE corpus_fts MATCH ?", (f"({query.strip()})",))
        return dict(r)[key]

    def gen_rows(self, module, sql, args=()):
        import sqlite3
        conn = sqlite3.connect(f"{self.gen(module).as_uri()}?mode=ro", uri=True)
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()


T = "rec:things/t/"
APPLIES = [('"brass lantern"', "Brass Lantern"), ("brass lantern", "Brass Lantern"), ("  BRASS   Lantern ", "Brass Lantern"),
           ('"Copper Kettle"', "Copper Kettle"), ("tin whistle", "Tin Whistle"), ('"Grey Harbor"', "Grey Harbor"),
           ('"Rope (50 feet)"', "Rope (50 feet)"), ('"Salt, Coarse"', "Salt, Coarse"),
           ('"Sword AND Board"', "Sword AND Board"), ("sword and board", "Sword AND Board"),
           ('"The ""Old"" Key"', 'The "Old" Key'), ('"Café Ledger"', "Café Ledger"),
           ('"Cafe\u0301 Ledger"', "Café Ledger"), ("cafe ledger", "Café Ledger"), ('"Tile m²"', "Tile m²"),
           ("tile m2", "Tile m2"), ("left_hand glove", "left_hand glove"), ('"signal-fire"', "Signal Fire"),
           ('"brass lanterns"', "Brass Lanterns"), ('"brass brass lantern"', "Brass Brass Lantern")]


class TestTheRule(NameFixture):
    def test_the_fixture_really_has_the_problem(self):
        self.assertNotEqual(self.blocks(self.old('"brass lantern"'))[0][0], T + "lantern")
        self.assertNotIn(T + "harbor", [b[0] for b in self.blocks(self.old('"Grey Harbor"', limit=25))])
        self.assertEqual(self.blocks(self.old('"!!!"')), [])

    def test_every_applicable_query_at_every_limit(self):
        for query, name in APPLIES:
            for limit in (1, 5, 10, 200):
                with self.subTest(query=query, limit=limit):
                    _keys, n = self.check_rule(query, name, limit)
                    self.assertGreaterEqual(n, 1)

    def test_the_base_comes_before_its_variant(self):
        keys = [b[0] for b in self.blocks(self.new('"brass lantern"', limit=5))]
        self.assertEqual(keys[0], T + "lantern")
        self.assertIn(T + "lantern-cursed", keys)
        self.assertEqual(self.blocks(self.new('"cursed brass lanterns"'))[0][0], T + "lantern-cursed")

    def test_equal_scores_fall_back_to_the_entry_key(self):
        self.assertEqual([b[0] for b in self.blocks(self.new('"copper kettle"'))][:3],
                         [T + "kettle-a", T + "kettle-y", T + "kettle-z"])

    def test_a_group_larger_than_the_limit_is_counted(self):
        self.assertIn("(+7 more with exactly this name, not shown.", self.new("tin whistle", limit=5))
        self.assertNotIn("with exactly this name", self.new("tin whistle", limit=12))

    def test_an_exact_name_far_outside_the_first_cut_is_found(self):
        self.assertEqual(self.blocks(self.new('"grey harbor"', limit=5))[0][0], T + "harbor")

    def test_the_score_shown_is_for_the_users_own_query(self):
        for q in ("brass lantern", '"brass lantern"'):
            b = self.blocks(self.new(q))[0]
            self.assertEqual((b[1], b[2]), ("score", f"{self.score(q, T + 'lantern'):.2f}"))

    def test_each_filter_still_excludes(self):
        for kw, keys in (({"representation_filter": "verbatim"}, {"doc:pages/fire.md"}),
                         ({"representation_filter": "dataset"}, {T + "fire"}),
                         ({"type_filter": "rules"}, {"doc:pages/fire.md"}),
                         ({"type_filter": "nothing"}, set()),
                         ({"category_filter": "data"}, {T + "fire"}),
                         ({"category_filter": "pages"}, {"doc:pages/fire.md"}),
                         ({"missing_filter": "keywords"}, set()),
                         ({}, {T + "fire", "doc:pages/fire.md"})):
            for limit in (1, 5):
                with self.subTest(kw=kw, limit=limit):
                    self.check_rule('"signal fire"', "Signal Fire", limit, **kw) if keys else self.assertEqual(
                        self.new('"signal fire"', limit=limit, **kw), self.old('"signal fire"', limit=limit, **kw))
                    marked = {b[0] for b in self.blocks(self.new('"signal fire"', limit=10, **kw)) if MARK in b[3]}
                    self.assertEqual(marked, keys)


class TestEdges(NameFixture):
    def marked(self, out):
        return [b[0].split("/", 1)[1] for b in self.blocks(out) if MARK in b[3]]

    def test_order_uses_the_full_score_not_the_printed_one(self):
        """A word in most rows scores almost nothing, so both rows print 0.00; the better one must still lead."""
        m = self.module("round", [rec("a", "Copper", FILL), rec("z", "Copper", "")]
                        + [rec(f"n{i}", f"Copper {i}", "Copper.") for i in range(40)])
        out = self.new("copper", system=m, limit=5)
        self.assertEqual([b[2] for b in self.blocks(out)][:2], ["0.00", "0.00"])
        self.assertEqual(self.marked(out), ["z", "a"])

    def test_the_only_exact_name_may_come_after_any_number_of_near_misses(self):
        near = [rec(f"n{i:04}", f"Copper gear {i}", "") for i in range(1200)]
        for where in (0, 55, 1200):
            m = self.module(f"late{where}", near[:where] + [rec("whole", "Copper", FILL)] + near[where:])
            with self.subTest(where=where):
                out = self.new("copper", system=m, limit=3)
                self.assertEqual(self.marked(out), ["whole"])
                self.assertNotIn("with exactly this name", out)

    def test_many_different_names_that_only_stem_alike(self):
        m = self.module("stems", [rec(f"n{i:03}", "Coppers" + "!" * i) for i in range(560)]
                        + [rec("whole", "Copper", FILL)])
        self.assertEqual(self.marked(self.new("copper", system=m, limit=3)), ["whole"])

    def test_long_names_and_the_longest_supported_query(self):
        word, long, over = "a" * 81, "b" * srv._MAX_NAME_CHARS, "c" * (srv._MAX_NAME_CHARS + 1)
        m = self.module("long", [rec("w", word), rec("l", long), rec("o", over), rec("n", word + " more"),
                                 rec("p", "Copper" + "!" * 5000)])
        self.assertEqual(self.marked(self.new(word, system=m)), ["w"])
        self.assertEqual(self.marked(self.new(long, system=m)), ["l"])
        self.assertEqual(self.new(over, system=m), self.old(over, system=m))          # too long to be called a name
        self.assertEqual(self.marked(self.new("copper", system=m)), ["p"])            # the row's length doesn't matter

    def test_a_space_that_is_not_an_operator_boundary(self):
        """U+00A0 is a word character to FTS5's query parser, so OR between two of them is no operator."""
        nb = "\u00a0"
        m = self.module("nbsp", [rec("whole", f"Amber{nb}OR{nb}Star", FILL), rec("plain", "Amber OR Star", FILL),
                                 rec("more", "Big Amber OR Star", "Amber or star."), rec("amber", "Amber"), rec("star", "Star")])
        self.assertEqual(sorted(self.marked(self.new(f"Amber{nb}OR{nb}Star", system=m))), ["plain", "whole"])
        self.assertEqual(sorted(self.marked(self.new(f'"Amber{nb}OR{nb}Star"', system=m))), ["plain", "whole"])
        self.assertEqual(self.new("Amber OR Star", system=m), self.old("Amber OR Star", system=m))

    def test_letters_are_folded_exactly_as_the_index_folds_them(self):
        names = ["\u1e09", "c", "\u00e7", "\u03c3\u03bf\u03c6\u03c2", "\u03a3\u039f\u03a6\u03a3", "\u03c3\u03bf\u03c6\u03c3", "\u0130x", "ix",
                 "\u0131x", "\u212a9", "k9", "stra\u00dfe", "strasse", "\u017fun", "sun", "\u00d8re", "ore", "m\u00b2", "m2"]
        m = self.module("fold", [rec(f"r{i:02}", n, FILL) for i, n in enumerate(names)])
        ref = vocab_words(names)                                  # SQLite's own answer, asked for by this file
        for i, n in enumerate(names):
            with self.subTest(name=n):
                self.assertEqual(sorted(self.marked(self.new(f'"{n}"', system=m, limit=50))),
                                 [f"r{j:02}" for j, w in enumerate(ref) if w == ref[i]])

    def test_the_stored_word_count_is_the_names_word_count(self):
        """The rule skips a row by the count FTS5 stores for it, so that count must be the tokenizer's, for every row."""
        names = [r["name"] for r in THINGS] + ["w " * n for n in (1, 2, 126, 127, 128, 129, 300, 499)] + ["e\u0301 \u1e09 \u00b2 !"]
        self.module("sizes", [rec(f"r{i:03}", n or "x", FILL) for i, n in enumerate(names)])
        got = self.gen_rows("sizes", "SELECT f.name, substr(d.sz, 2, 2) FROM corpus_fts f JOIN corpus_fts_docsize d ON "
                                     "d.id = f.rowid ORDER BY f.rowid")
        self.assertEqual(len(got), len(names))
        for (name, stored), words in zip(got, vocab_words([n for n, _ in got])):
            want = srv._word_count_bytes(len(words))
            self.assertEqual(stored[:len(want)], want, name[:40])

    def test_the_stored_columns_are_the_name_and_the_key(self):
        got = self.gen_rows("names", "SELECT f.name, c.c1, f.entry_key, c.c6 FROM corpus_fts f JOIN corpus_fts_content c "
                                     "ON c.id = f.rowid")
        self.assertGreater(len(got), 100)
        self.assertEqual([r for r in got if r[0] != r[1] or r[2] != r[3]], [])

    def test_names_of_many_words(self):
        m = self.module("many", [rec(f"r{n}", " ".join(["w"] * n)) for n in (1, 2, 127, 128, 129, 300, 499)])
        for n in (1, 2, 127, 128, 129, 300, 499):
            self.assertEqual(self.marked(self.new('"' + " ".join(["w"] * n) + '"', system=m, limit=3)), [f"r{n}"])

    def test_only_names_of_the_right_length_are_read(self):
        m = self.module("lengths", [rec(f"n{i:03}", f"Copper gear {i}", "Copper.") for i in range(300)]
                        + [rec("one", "Copper"), rec("near", "Coppers"), rec("not", "Tin", "Copper.")])
        with mock.patch.object(srv, "_words", side_effect=srv._words) as words:
            self.assertEqual(self.marked(self.new("copper", system=m)), ["one"])
        self.assertEqual(words.call_args_list[0].args[0], "copper")
        self.assertEqual(sorted(c.args[0] for c in words.call_args_list[1:]), ["Copper", "Coppers", "Tin"])

    def test_many_rows_share_the_name(self):
        """More than fit: the best by full score, then key, and all of them counted, whatever order they are stored in."""
        lens = [(i * 37) % 11 for i in range(900)]
        m = self.module("shared", [rec(f"s{(i * 611) % 900:03}", "Copper", "copper " * (n % 3) + "word " * n)
                                   for i, n in enumerate(lens)] + [rec(f"o{i:03}", f"Copper {i}") for i in range(50)])
        order = [k.split("/")[-1] for k, in self.gen_rows("shared",
                 f"SELECT entry_key FROM corpus_fts WHERE corpus_fts MATCH 'copper' AND name = 'Copper' "
                 f"ORDER BY {srv._BM25_WEIGHTS}, entry_key")]
        self.assertEqual(len(order), 900)
        for limit in (1, 2, 7, 60):
            with self.subTest(limit=limit):
                out = self.new("copper", system=m, limit=limit)
                self.assertEqual(self.marked(out), order[:limit])
                self.assertIn(f"(+{900 - limit} more with exactly this name", out)
        rest = self.module("nearly", [rec(f"s{i}", "Copper") for i in range(4)] + [rec("other", "Copper gear")])
        got = self.blocks(self.new("copper", system=rest, limit=5))
        self.assertEqual([b[0] for b in got][4:], ["rec:things/other"])


def vocab_words(texts):
    """unicode61's split of each text, read back through an fts5vocab table of this file's own."""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE VIRTUAL TABLE a USING fts5(b, tokenize = \"unicode61\")")
    conn.executemany("INSERT INTO a(rowid, b) VALUES (?, ?)", ((i + 1, t) for i, t in enumerate(texts)))
    conn.execute("CREATE VIRTUAL TABLE i USING fts5vocab(a, instance)")
    out = {}
    for doc, off, term in conn.execute("SELECT doc, offset, term FROM i"):
        out.setdefault(doc, []).append((off, term))
    conn.close()
    return [tuple(t for _o, t in sorted(out.get(i + 1, []))) for i in range(len(texts))]


TIMED_OUT = "[!] Search aborted: query exceeded the "


class TestDeadline(NameFixture):
    """A common word can bring thousands of names to compare: that work stops at the search's one deadline, and a search
    that found out too late never reports success."""

    def expire_after(self, attr, calls):
        """Patch srv.<attr> so that the current search's deadline passes once it has been called `calls` times."""
        guards, seen, real, guard_class = [], [0], getattr(srv, attr), srv._QueryGuard

        def make(seconds):
            guards.append(guard_class(seconds))
            return guards[-1]

        def wrapped(*a, **kw):
            seen[0] += 1
            if seen[0] == calls:
                guards[-1]._deadline = 0
            return real(*a, **kw)
        return mock.patch.multiple(srv, **{attr: wrapped, "_QueryGuard": make})

    def test_no_exact_name_after_the_deadline(self):
        m = self.module("near", [rec(f"n{i:04}", f"Copper gear {i}") for i in range(300)] + [rec("many", "Coppers")])
        for calls in (1, 2):                                       # the query's own words; the near miss's words
            with self.subTest(calls=calls), self.expire_after("_words", calls):
                self.assertTrue(self.new("copper", system=m).startswith(TIMED_OUT))
        m = self.module("none", [rec(f"n{i:04}", f"Copper gear {i}") for i in range(300)])
        with self.expire_after("_words", 1):                        # and with nothing left to compare
            self.assertTrue(self.new("copper", system=m).startswith(TIMED_OUT))

    def test_an_exact_name_found_after_the_deadline(self):
        m = self.module("near", [rec(f"n{i:04}", f"Copper gear {i}") for i in range(300)] + [rec("whole", "Copper")])
        for attr, calls in (("_words", 1), ("_words", 2), ("_fts_lane", 1), ("_fts_lane", 2)):
            with self.subTest(attr=attr, calls=calls), self.expire_after(attr, calls):
                self.assertTrue(self.new("copper", system=m).startswith(TIMED_OUT))

    def test_the_comparison_itself_stops(self):
        """Thousands of names of the right length: SQLite's own check ends the pass, long before the last name."""
        for lab, name in (("alike", "Coppers"), ("equal", "Copper")):
            m = self.module(lab, [rec(f"n{i:04}", name + "!" * (i % 40)) for i in range(4000)])
            with self.subTest(lab=lab), self.expire_after("_words", 500):
                with mock.patch.object(srv, "_words", side_effect=srv._words) as words:
                    self.assertTrue(self.new("copper", system=m).startswith(TIMED_OUT))
                self.assertLess(words.call_count, 2000)

    def test_a_later_chain_layer(self):
        cfg = make_layer(self.root, module="house", dirname="House", kind="homebrew", extends="names")
        bi.build_and_publish(self.root, self.index, cfg, build_vectors=False)
        with mock.patch.object(srv, "_words", side_effect=srv._words) as words:
            self.run_on(srv, "brass lantern", chain="names,house")
            total = words.call_count
        self.assertGreaterEqual(total, 3)
        with self.expire_after("_words", total):               # in the last layer searched
            self.assertTrue(self.run_on(srv, "brass lantern", chain="names,house").startswith(TIMED_OUT))

    def test_a_search_in_time_is_unaffected(self):
        with self.expire_after("_words", 10 ** 9):
            self.assertIn(MARK, self.new("brass lantern"))


LEFT_ALONE = ["lantern brass", "brass OR lantern", "brass AND lantern", "brass NOT cursed", "brass lantern*", '"brass lantern" *',
              '"brass" "lantern"', '"brass" lantern', '"brass" + "lantern"', "(brass lantern)", '("brass lantern")',
              'name:"brass lantern"', "name:lantern", '^"brass lantern"', 'NEAR("brass lantern" "x")', "NOT", "AND",
              "brass-lantern", "lantern's", "rope (50 feet)", "salt, coarse", '"brass lantern', 'brass lantern"', '"',
              '""', '"!!!"', "!!!", "", "   ", "lantern", "kettle", "nosuchname", '"index car"', "thing brass lantern",
              "plain words that say nothing", "{name keywords}:lantern", "brass NEAR lantern", "- brass"]


class TestLeftAlone(NameFixture):
    def test_queries_outside_the_rule_are_byte_identical(self):
        for q in LEFT_ALONE:
            for kw in ({}, {"limit": 3}, {"category_filter": "data"}, {"representation_filter": "dataset"}):
                with self.subTest(q=q, kw=kw):
                    self.assertEqual(self.new(q, **kw), self.old(q, **kw))

    def test_refusals_and_bad_arguments_are_byte_identical(self):
        for kw in ({"limit": 0}, {"limit": 201}, {"mode": "nope"}, {"system": "ghost"}, {"missing_filter": "nope"},
                   {"representation_filter": "nope"}, {"per_layer": 2}):
            with self.subTest(kw=kw):
                self.assertEqual(self.new('"brass lantern"', **kw), self.old('"brass lantern"', **kw))

    def test_the_main_corpus_never_uses_it(self):
        write(self.root / "Lore" / "a.md", f"---\nname: Brass Lantern\n---\n{FILL}")
        write(self.root / "Lore" / "b.md", "---\nname: Cursed Brass Lanterns\n---\nBrass lantern. Brass lantern.\n")
        cfg = (HERE / "indexer.cfg").read_text(encoding="utf-8")
        db = self.index / "search_index.db"
        files = [self.root / "Lore" / "a.md", self.root / "Lore" / "b.md"]
        self.build_corpus(db, files)
        for mode in ("fts", "hybrid", "vector"):
            new, old = (self.run_on(s, '"brass lantern"', mode=mode) for s in (srv, OLD))
            self.assertEqual(new, old)
        self.assertIn("Found 2", self.run_on(srv, '"brass lantern"'))
        self.assertLess(new.index("Lore/b.md"), new.index("Lore/a.md"))
        self.assertTrue(cfg)

    def build_corpus(self, db, files):
        """A corpus database in the engine's own schema, holding `files`."""
        import sqlite3
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db)
        cur = conn.cursor()
        bi._create_search_schema(cur)
        for f in files:
            meta, body = bi._parse_frontmatter(f.read_text(encoding="utf-8"))
            rel = f.relative_to(self.root).as_posix()
            bi._insert_row(cur, {"entry_key": rel, "path": rel, "doc_type": ""}, meta["name"], "", "", "Lore", body)
        conn.commit()
        conn.close()

    def test_an_index_declared_any_other_way_is_left_alone(self):
        import sqlite3
        real = srv._index_is_as_declared
        with mock.patch.object(srv, "_index_is_as_declared", return_value=False):
            self.assertEqual(self.new('"brass lantern"'), self.old('"brass lantern"'))
        ours = self.gen_rows("names", "SELECT sql FROM sqlite_master WHERE name = 'corpus_fts'")[0][0]
        cases = [(ours, True), (ours.replace("'porter unicode61'", "'unicode61'"), False),
                 (ours.replace("'porter unicode61'", "'porter ascii'"), False),
                 (ours.replace("porter unicode61", "porter unicode61 remove_diacritics 0"), False),
                 (ours.replace("tokenize = 'porter unicode61'", "/* tokenize = 'porter unicode61' */ tokenize = 'ascii'"), False),
                 (ours.replace("tokenize = 'porter unicode61'", "-- tokenize = 'porter unicode61'\n tokenize = 'ascii'"), False),
                 (re.sub(r"path\s+UNINDEXED", "path", ours), False),
                 (re.sub(r"name,\s+keywords", "keywords, name", ours), False),
                 (ours.replace("tokenize", "columnsize = 0, tokenize"), False)]
        self.assertEqual(len({c[0] for c in cases}), len(cases))   # every variant really is one
        for sql, want in cases:
            conn = sqlite3.connect(":memory:")
            conn.row_factory = sqlite3.Row
            conn.execute(sql)
            with self.subTest(sql=sql):
                self.assertIs(real(conn), want)
            conn.close()


class TestVectors(NameFixture):
    VECTORS = True

    def setUp(self):
        if not bi.embedding.AVAILABLE:
            self.skipTest("the vector libraries are not installed")
        super().setUp()

    def test_hybrid_puts_exact_names_first_with_their_own_score(self):
        for query, name in (('"signal fire"', "Signal Fire"), ('"Grey Harbor"', "Grey Harbor"), ("brass lantern", "Brass Lantern"),
                            ("tin whistle", "Tin Whistle")):
            for limit in (1, 5, 10):
                with self.subTest(query=query, limit=limit):
                    self.check_rule(query, name, limit, mode="hybrid")
        out = self.new('"signal fire"', mode="hybrid", limit=5)
        labels = [(b[1], MARK in b[3]) for b in self.blocks(out)]
        self.assertEqual([x for x in labels if x[1]], [("score", True)] * 2)
        self.assertIn(("rrf", False), labels)
        self.assertIn("[mode: hybrid, system: names]", out)

    def test_hybrid_queries_outside_the_rule_are_byte_identical(self):
        for q in ("brass OR lantern", '"brass" "lantern"', "nosuchname", "lantern", "brass-lantern", ""):
            with self.subTest(q=q):
                self.assertEqual(self.new(q, mode="hybrid"), self.old(q, mode="hybrid"))

    def test_a_row_only_the_vector_lane_finds_is_never_exact(self):
        self.assertNotIn(MARK, self.new("signal firework", mode="hybrid"))

    def test_vector_is_byte_identical_with_vectors_and_without(self):
        for q, _name in APPLIES:
            self.assertEqual(self.new(q, mode="vector"), self.old(q, mode="vector"))
        for s in ("AVAILABLE",):
            with mock.patch.object(bi.embedding, s, False):
                new, old = self.new('"brass lantern"', mode="vector"), self.old('"brass lantern"', mode="vector")
                self.assertEqual(new, old)
                self.assertIn("vector lane unavailable", new)

    def test_hybrid_that_falls_back_still_uses_it(self):
        with mock.patch.object(bi.embedding, "AVAILABLE", False):
            out = self.new('"brass lantern"', mode="hybrid")
        self.assertIn("vector lane unavailable", out)
        self.assertEqual(self.blocks(out)[0][0], T + "lantern")
        out = self.new('"brass lantern"', mode="hybrid", representation_filter="dataset")
        self.assertIn("dataset records are full-text only", out)
        self.assertEqual(self.blocks(out)[0][0], T + "lantern")


CHAIN_HIT = re.compile(r"^(\d+)\. (\S+)  \[([a-z0-9_]+) rank (\d+)\]$", re.M)


class TestChains(NameFixture):
    def setUp(self):
        super().setUp()
        cfg = make_layer(self.root, module="house", dirname="House", kind="homebrew", extends="names")
        d = cfg.parent
        for i, (n, t) in enumerate((("Brass Lantern", FILL), ("Cursed Brass Lantern", "Brass lantern. " * 3),
                                    ("Tin Whistle", "a"), ("Tin Whistle", "b"), ("Tin Whistle", "c"))):
            write(d / "notes" / f"n{i}.md", f"---\nname: {n}\n---\n{t}\n")
        bi.build_and_publish(self.root, self.index, cfg, build_vectors=False)

    def chain(self, server, query, **kw):
        return self.run_on(server, query, chain="names,house", **kw)

    def keys(self, out, module):
        return re.findall(r"^   Entry: (\S+)", self.group(out, module), re.M)

    def test_each_layer_puts_its_own_exact_names_first(self):
        out = self.chain(srv, '"brass lantern"')
        old = self.chain(OLD, '"brass lantern"')
        self.assertEqual(self.keys(old, "house")[0], "doc:notes/n1.md")
        self.assertEqual(self.keys(out, "house")[0], "doc:notes/n0.md")
        self.assertEqual(self.keys(out, "names")[0], T + "lantern")
        self.assertEqual(out.count(MARK), 2)
        self.assertNotIn("[score", out)
        self.assertNotIn("with exactly this name", out)
        # nothing but the order and the marker may differ: the same hits, header, coverage and bounds
        strip = lambda t: sorted(re.sub(r"^\d+\. ", "", re.sub(r" rank \d+\]", "]", x), flags=re.M)     # noqa: E731
                                 for x in t.replace(MARK + "\n", "").split("\n"))
        full = {"limit": 200, "per_layer": 200}
        self.assertEqual(strip(self.chain(srv, '"brass lantern"', **full)), strip(self.chain(OLD, '"brass lantern"', **full)))

    def test_hidden_rows_are_counted_for_each_layer(self):
        out = self.chain(srv, "tin whistle", limit=5, per_layer=2)
        self.assertIn("   (+1 more with exactly this name, not shown.", self.group(out, "house"))
        self.assertIn("   (+10 more with exactly this name, not shown.", self.group(out, "names"))
        self.assertIn("    house: 2 hit(s) shown, more matched", out)
        # the last slots go to the more specific layer, so the count follows what is SHOWN, not per_layer
        out = self.chain(srv, "tin whistle", limit=4, per_layer=3)
        self.assertNotIn("with exactly this name", self.group(out, "house"))
        self.assertIn("   (+11 more with exactly this name, not shown.", self.group(out, "names"))

    def test_chain_queries_outside_the_rule_are_byte_identical(self):
        for q in ("brass OR lantern", "lantern", "nosuchname", "brass-lantern", '"brass" "lantern"'):
            with self.subTest(q=q):
                self.assertEqual(self.chain(srv, q), self.chain(OLD, q))
        self.assertEqual(self.chain(srv, "tin whistle", limit=1), self.chain(OLD, "tin whistle", limit=1))  # refused

    def test_a_vector_request_never_uses_it(self):
        with mock.patch.object(srv.embedding, "AVAILABLE", True), mock.patch.object(srv.embedding, "load_vec"):
            new, old = (self.chain(s, "brass lantern", mode="vector") for s in (srv, OLD))
        self.assertEqual(new, old)
        self.assertIn("no vector table - fts on any of the query's words", new)
        with mock.patch.object(srv.embedding, "AVAILABLE", False):
            self.assertEqual(*(self.chain(s, "brass lantern", mode="vector") for s in (srv, OLD)))

    def test_a_hybrid_request_uses_it_on_a_fallback_layer(self):
        with mock.patch.object(srv.embedding, "AVAILABLE", True), mock.patch.object(srv.embedding, "load_vec"):
            out = self.chain(srv, "brass lantern", mode="hybrid")
        self.assertIn("(no vector table - fts)", out)
        self.assertEqual(self.keys(out, "names")[0], T + "lantern")
        with mock.patch.object(srv.embedding, "AVAILABLE", False):
            out = self.chain(srv, "brass lantern", mode="hybrid")
        self.assertEqual(self.keys(out, "house")[0], "doc:notes/n0.md")


class TestParts(unittest.TestCase):
    def test_which_queries_are_names(self):
        for q in ('"a b"', "a b", '"a ""b"" c"', '"AND"', "and or not near", "é ü", "a_b 2", "a\u00a0OR\u00a0b"):
            with self.subTest(q=q):
                self.assertIsNotNone(srv._whole_name(q))
        for q in LEFT_ALONE:
            if q in ("lantern brass", "lantern", "kettle", "nosuchname", '"index car"', "thing brass lantern", "plain words that say nothing",
                     '"!!!"'):
                continue
            with self.subTest(q=q):
                self.assertIsNone(srv._whole_name(q))
        self.assertEqual(srv._whole_name('"a ""b"" c"'), 'a "b" c')

    def test_the_word_split_agrees_with_this_files_own(self):
        texts = [r["name"] for r in THINGS] + ["Cafe\u0301", "ÀÉÎ õ", "a_b", "x²y", "½ cup", "№ 5", "a–b—c", "'tis",
                                               "naïve co-op", "Ωmega", "Жук", "日本 語", "", "!!!", "a\u00a0b", "Ǆ"]
        self.assertEqual([srv._words(t) for t in texts], [oracle_words(t) for t in texts])

    def test_the_word_split_agrees_with_the_tokenizer(self):
        """The table is right only if unicode61 treats each character on its own. So: characters from every part of
        Unicode, each inside a word, starting one and alone; then random mixtures with marks in every position."""
        import random
        cps = [c for c in [*range(1, 0x3100), *range(0x3100, 0x110000, 97)] if not 0xD800 <= c < 0xE000]
        texts = [f"a{chr(c)}b {chr(c)}c {chr(c)}" for c in cps]
        r = random.Random(7)
        pool = [*"aB9_ -'", *"\u0301\u0345\u064b\u093c\u20d0\ufe20\u200d\u00a0\u0130\u00df\u212a\u01c4\uac00\ue000", "\U0001f642", "\U00010400"]
        texts += ["".join(r.choice(pool) for _ in range(r.randrange(1, 12))) for _ in range(4000)]
        bad = [t for t, w in zip(texts, vocab_words(texts)) if srv._words(t) != list(w)]
        self.assertEqual(bad[:5], [])

    def test_the_folding_table_stays_small(self):
        table = srv._Folding()
        table._MOST = 600
        for text in ("Ab é", "Ωmega Жук", "日本 語", "Ab é", "½ cup\u0301", "Ωmega", "a\ud800b"):
            self.assertEqual(text.translate(table).split(), text.translate(srv._FOLDING).split())
            self.assertLess(len(table), 600 + 256)
        self.assertEqual("Ab é".translate(table).split(), ["ab", "e"])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-pause", action="store_true")
    a = ap.parse_args()
    t0 = time.time()
    ok = unittest.main(argv=[sys.argv[0]], exit=False).result.wasSuccessful()
    print(f"Runtime: {time.time() - t0:.1f}s")
    if not a.no_pause:
        input("Press Enter to exit...")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
