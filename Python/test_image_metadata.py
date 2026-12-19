#!/usr/bin/env python3
"""
test_image_metadata.py — Self-test for indexing the generation prompt stored inside an image.

Covers the reader (image_metadata.py) on synthetic PNG and JPEG bytes, and one end-to-end build: the builder runs
from a copy in a temp directory over a fixture corpus, so the live index/ and build history are never touched.

Usage:
    python test_image_metadata.py
"""

import json
import os
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import image_metadata as im

CODE_FILES = ["build_indexes.py", "cfg_loader.py", "embedding.py", "indexer.cfg", "system_index.py", "image_metadata.py"]


# --- fixtures --------------------------------------------------------------------------------------------

def chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def png(*before, after=()):
    """A valid 1x1 PNG with extra chunks before and after its picture data."""
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0)) + b"".join(before)
            + chunk(b"IDAT", zlib.compress(b"\x00\x00")) + b"".join(after) + chunk(b"IEND", b""))


def xmp(card):
    body = escape(card if isinstance(card, str) else json.dumps(card, ensure_ascii=False))
    return ('<?xpacket begin="" id="x"?><x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF '
            'xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"><rdf:Description rdf:about="" '
            f'xmlns:c="{im.CARD_NAMESPACE}"><c:json>{body}</c:json></rdf:Description></rdf:RDF></x:xmpmeta>').encode()


def png_card(card):
    return chunk(b"iTXt", b"XML:com.adobe.xmp\x00\x00\x00\x00\x00" + xmp(card))


def jpeg(packet=None, after=b""):
    seg = lambda marker, body: b"\xff" + marker + struct.pack(">H", len(body) + 2) + body
    xmp_seg = seg(b"\xe1", b"http://ns.adobe.com/xap/1.0/\x00" + packet) if packet else b""
    return (b"\xff\xd8" + seg(b"\xe0", b"JFIF\x00") + seg(b"\xe1", b"Exif\x00\x00") + xmp_seg
            + seg(b"\xda", b"\x00") + b"\x12\x34" + after + b"\xff\xd9")


def comfy(graph):
    return chunk(b"tEXt", b"prompt\x00" + (graph if isinstance(graph, bytes) else json.dumps(graph).encode()))


def node(cls, **inputs):
    return {"class_type": cls, "inputs": inputs}


def graph(**extra):
    """A plain text-to-image graph."""
    g = {
        "1": node("UNETLoader", unet_name="test-model.safetensors"),
        "2": node("CLIPLoader", clip_name="reader.safetensors", type="x"),
        "4": node("CLIPTextEncode", text="a lighthouse in fog", clip=["2", 0]),
        "5": node("CLIPTextEncode", text="NEGATIVEWORD blurry", clip=["2", 0]),
        "8": node("KSampler", sampler_name="euler", model=["1", 0], positive=["4", 0], negative=["5", 0]),
        "9": node("VAEDecode", samples=["8", 0]),
        "10": node("SaveImage", filename_prefix="Lighthouse", images=["9", 0]),
    }
    g.update(extra)
    return g


class Reader(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def read(self, data, name="Lighthouse_00001_.png"):
        path = self.dir / name
        path.write_bytes(data)
        return im.read_image_text(path)

    # image cards

    def test_card_in_both_formats(self):
        card = {"prompt": "fog & <mist> \u2014 grey", "generator": "Test Model", "card": {"name": "PRIVATECOPY"}}
        want = "## Prompt\n\nfog & <mist> \u2014 grey\n\n## Generator\n\nTest Model\n"
        self.assertEqual(self.read(png(png_card(card))), want)
        self.assertEqual(self.read(jpeg(xmp(card)), "a.jpg"), want)

    def test_card_without_a_prompt_is_not_content(self):
        self.assertEqual(self.read(jpeg(xmp({"generator": "X", "card": {"name": "Anna"}})), "a.jpg"), "")

    def test_card_prompt_wins_over_the_graph(self):
        text = self.read(png(comfy(graph()), png_card({"prompt": "by hand"})))
        self.assertIn("by hand", text)
        self.assertNotIn("lighthouse", text)

    def test_card_without_a_prompt_falls_back_to_the_graph(self):
        self.assertIn("a lighthouse in fog", self.read(png(png_card({"card": {}}), comfy(graph()))))

    # ComfyUI graphs

    def test_plain_graph(self):
        self.assertEqual(self.read(png(comfy(graph()))),
                         "## Prompt\n\na lighthouse in fog\n\n## Generator\n\ntest-model.safetensors\n")

    def test_compressed_text_chunks(self):
        raw = json.dumps(graph()).encode()
        for c in (chunk(b"zTXt", b"prompt\x00\x00" + zlib.compress(raw)),
                  chunk(b"iTXt", b"prompt\x00\x01\x00\x00\x00" + zlib.compress(raw))):
            self.assertIn("a lighthouse in fog", self.read(png(c)))

    def test_negative_inputs_on_one_encoder(self):
        g = graph(**{"4": node("EncodeBoth", prompt="a lighthouse", negative_prompt="NEGATIVEWORD")})
        g["8"]["inputs"]["negative"] = ["4", 1]
        self.assertNotIn("NEGATIVEWORD", self.read(png(comfy(g))))

    def test_system_prompt_and_rewriter(self):
        g = graph(**{"4": node("CLIPTextEncode", text=["20", 0]),
                     "20": node("TextGenerate", prompt="short idea", system_prompt=["21", 0]),
                     "21": node("PrimitiveStringMultiline", value="SYSTEMWORD you are")})
        text = self.read(png(comfy(g)))
        self.assertIn("short idea", text)
        self.assertNotIn("SYSTEMWORD", text)

    def test_switch_takes_the_used_side(self):
        for switch in (True, ["22", 0]):
            g = graph(**{"4": node("CLIPTextEncode", text=["20", 0]),
                         "20": node("Switch", switch=switch, on_true="USEDTEXT", on_false="UNUSEDTEXT"),
                         "22": node("PrimitiveBoolean", value=True)})
            text = self.read(png(comfy(g)))
            self.assertIn("USEDTEXT", text)
            self.assertNotIn("UNUSEDTEXT", text)

    def test_joined_strings_keep_their_order(self):
        g = graph(**{"4": node("CLIPTextEncode", text=["20", 0]),
                     "20": node("StringConcatenate", string_a=["21", 0], string_b="second", delimiter=" "),
                     "21": node("PrimitiveString", value="first")})
        self.assertIn("first\n\nsecond", self.read(png(comfy(g))))

    def test_file_name_picks_the_saving_node(self):
        g = graph(**{"60": node("CLIPTextEncode", text="EDITTEXT", images=["9", 0]),
                     "80": node("KSampler", positive=["60", 0], negative=["5", 0]),
                     "100": node("SaveImage", filename_prefix="sub/Lighthouse_Edit", images=["80", 0])})
        data = png(comfy(g))
        self.assertNotIn("EDITTEXT", self.read(data, "Lighthouse_00001_.png"))
        edited = self.read(data, "Lighthouse_Edit_00001_.png")
        self.assertLess(edited.index("EDITTEXT"), edited.index("a lighthouse in fog"))
        self.assertIn("EDITTEXT", self.read(data, "Renamed.png"))       # cannot tell: both count

    def test_cycle_and_depth(self):
        g = graph()
        g["4"]["inputs"]["extra"] = ["8", 0]
        self.assertIn("a lighthouse in fog", self.read(png(comfy(g))))
        deep = {str(i): node("Pass", source=[str(i + 1), 0]) for i in range(5000)}
        deep["5000"] = node("Text", text="BOTTOM")
        self.assertIn("BOTTOM", self.read(png(comfy(deep))))

    # nothing to find, or damage

    def test_no_prompt(self):
        self.assertEqual(self.read(png()), "")
        self.assertEqual(self.read(jpeg(), "a.jpg"), "")
        self.assertEqual(self.read(b"", "a.png"), "")
        self.assertEqual(self.read(b"RIFF....WEBP", "a.webp"), "")

    def test_damaged_metadata_is_no_prompt(self):
        for c in (comfy(b"{not json"), comfy(b"[1, 2]"), comfy({"1": "x", "2": {"inputs": 3}}), comfy(b"[" * 100000),
                  comfy({"1": node("T", text=["1"], prompt=[[], 0])}),
                  chunk(b"zTXt", b"prompt\x00\x00garbage"), chunk(b"iTXt", b"prompt\x00"),
                  png_card("{not json"), png_card("[]"), png_card({"prompt": 5})):
            self.assertEqual(self.read(png(c)), "")
        whole = png(comfy(graph()))
        for cut in range(0, len(whole), 37):
            self.read(whole[:cut])
        whole = jpeg(xmp({"prompt": "x"}))
        for cut in range(0, len(whole), 11):
            self.read(whole[:cut], "a.jpg")

    def test_hostile_metadata(self):
        dtd = b'<!DOCTYPE a [<!ENTITY b "c">]>' + xmp({"prompt": "x"})
        self.assertEqual(self.read(jpeg(dtd), "a.jpg"), "")
        bomb = chunk(b"zTXt", b"prompt\x00\x00" + zlib.compress(b" " * (17 * 1024 * 1024)))
        self.assertEqual(self.read(png(bomb)), "")

    def test_stops_at_the_picture(self):
        self.assertEqual(self.read(png(after=[comfy(graph())])), "")
        self.assertEqual(self.read(jpeg(after=b"\xff\xe1" + xmp({"prompt": "x"})), "a.jpg"), "")


class Build(unittest.TestCase):
    def test_indexed_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, root = Path(tmp, "code"), Path(tmp, "corpus")
            code.mkdir()
            for name in CODE_FILES:
                shutil.copy2(HERE / name, code / name)
            base = root / "Game_Systems" / "Baseline"        # the shipped cfg declares this layer
            base.mkdir(parents=True)
            (base / "baseline.md").write_text("# Baseline\n\n```yaml\nresolution:\n  state: defined\n```\n", encoding="utf-8")
            art = root / "Art"
            art.mkdir()
            (art / "Lighthouse_00001_.png").write_bytes(png(comfy(graph())))
            (art / "Screenshot.png").write_bytes(png())
            (art / "Old_Mill.jpg").write_bytes(jpeg(xmp({"prompt": "a mill wheel under ice"})))
            (art / "Anna_Keller.jpg").write_bytes(jpeg(xmp({"card": {"name": "PRIVATECOPY"}})))
            r = subprocess.run([sys.executable, "-B", str(code / "build_indexes.py"), "--no-pause", "--no-vectors"],
                               capture_output=True, text=True, encoding="utf-8",
                               env={**os.environ, "CORPUS_ROOT": str(root), "PYTHONIOENCODING": "utf-8"})
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertRegex(r.stdout, r"Image prompts:\s+2\b")
            conn = sqlite3.connect(root / "index" / "search_index.db")
            try:
                rows = {p.rsplit("/", 1)[-1]: (t, c) for p, t, c in conn.execute(
                    "SELECT f.path, m.doc_type, f.content FROM corpus_fts f JOIN corpus_meta m USING (entry_key) "
                    "WHERE f.path LIKE 'Art/%'")}
                hits = conn.execute("SELECT path FROM corpus_fts WHERE corpus_fts MATCH 'mill AND ice'").fetchall()
            finally:
                conn.close()
            self.assertEqual(set(rows), {"Lighthouse_00001_.png", "Old_Mill.jpg", "Anna_Keller.jpg"})
            self.assertEqual({t for t, _ in rows.values()}, {"image"})
            self.assertEqual(rows["Anna_Keller.jpg"][1], "")
            self.assertIn("a lighthouse in fog", rows["Lighthouse_00001_.png"][1])
            self.assertEqual(hits, [("Art/Old_Mill.jpg",)])


if __name__ == "__main__":
    unittest.main()
