# name: image_metadata.py
# keywords: [image, prompt, metadata, xmp, comfyui, png, jpeg, indexer]
# description: Library for build_indexes.py. Reads the generation prompt stored inside a PNG or JPEG, without decoding the picture.
#
# read_image_text(path) returns a small markdown document ("## Prompt", "## Generator"), or "" when the image
# holds no prompt. Read-only, standard library only. Two sources, in this order:
#
#   1. An image card: XMP metadata holding one JSON object in the property {urn:corpus:image-card:1}json, in a
#      PNG or a JPEG. Its "prompt" and "generator" strings are used. Everything else in a card is a copy of a
#      document that is indexed in its own right, so it is ignored here. A person put this prompt there on
#      purpose, which is why it wins.
#   2. ComfyUI's own "prompt" text chunk in a PNG: the node graph that made the image, as JSON.
#
# The file is read only as far as the picture data, and metadata stored after that point is not seen.
#
# Tracing a ComfyUI graph. A graph holds far more text than the prompt: negative prompts, system prompts for
# prompt-writing models, branches that were switched off, other images saved by the same run. So the reader
# starts at the node that saved this image and follows the links upstream, never through an input whose name
# marks it as negative or as a system prompt, and through a switch only on the side that was used. Where a
# prompt was rewritten by a language model, the rewritten text is not in the graph; the text it was given is.

import json
import struct
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

CARD_NAMESPACE = "urn:corpus:image-card:1"

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_JPEG_XMP = b"http://ns.adobe.com/xap/1.0/\x00"
_MAX_METADATA = 16 * 1024 * 1024        # per chunk, after inflating; real ones are well under 1 MB
_MAX_TEXT = 100_000                     # characters of prompt kept

# Inputs that hold prompt text on the common text, encoder and string nodes.
_TEXT_INPUTS = {"text", "prompt", "value", "string", "string_a", "string_b", "text_a", "text_b", "text_g", "text_l",
                "clip_l", "clip_g", "t5xxl", "positive_prompt", "text_positive", "on_true", "on_false"}
_MODEL_INPUTS = ("unet_name", "ckpt_name", "lora_name")


def read_image_text(path) -> str:
    """The image's prompt and generator as markdown, or "". Metadata that cannot be read counts as none: one
    odd image must not cost an index build. An unreadable FILE still raises OSError."""
    try:
        packets, graph = _read_metadata(Path(path))
    except (ValueError, struct.error, zlib.error, IndexError):
        return ""
    prompt = generator = ""
    for packet in packets:
        prompt, generator = _from_card(packet)
        if prompt:
            break
    if not prompt and graph:
        prompt, models = _from_comfy(graph, Path(path).stem)
        generator = generator or ", ".join(models)
    if not prompt:
        return ""
    text = f"## Prompt\n\n{prompt[:_MAX_TEXT]}\n"
    if generator:
        text += f"\n## Generator\n\n{generator}\n"
    return text


# --- containers ------------------------------------------------------------------------------------------

def _read_metadata(path: Path) -> tuple:
    """([XMP packets], ComfyUI graph JSON or b"")."""
    with path.open("rb") as f:
        head = f.read(8)
        if head == _PNG_SIG:
            return _read_png(f)
        if head[:2] == b"\xff\xd8":
            f.seek(2)
            return _read_jpeg(f), b""
    return [], b""


def _read_png(f) -> tuple:
    packets, graph = [], b""
    while True:
        header = f.read(8)
        if len(header) < 8:
            break
        length, kind = struct.unpack(">I4s", header)
        if kind in (b"IDAT", b"IEND"):
            break
        if kind not in (b"tEXt", b"zTXt", b"iTXt") or length > _MAX_METADATA:
            f.seek(length + 4, 1)
            continue
        body = f.read(length)
        f.seek(4, 1)
        keyword, _, rest = body.partition(b"\x00")
        if keyword == b"XML:com.adobe.xmp" and kind == b"iTXt":
            packets.append(_png_text(kind, rest))
        elif keyword == b"prompt":
            graph = _png_text(kind, rest)
    return packets, graph


def _png_text(kind: bytes, rest: bytes) -> bytes:
    """A text chunk's value as stored after its keyword."""
    if kind == b"tEXt":
        return rest
    if kind == b"zTXt":
        return _inflate(rest[1:])
    compressed = rest[0]
    _language, rest = rest[2:].split(b"\x00", 1)
    _translated, rest = rest.split(b"\x00", 1)
    return _inflate(rest) if compressed else rest


def _inflate(data: bytes) -> bytes:
    inflater = zlib.decompressobj()
    out = inflater.decompress(data, _MAX_METADATA)
    if inflater.unconsumed_tail:
        raise ValueError("metadata too large")
    return out


def _read_jpeg(f) -> list:
    packets = []
    while True:
        marker = f.read(2)
        while marker == b"\xff\xff":            # legal fill bytes before a marker
            marker = b"\xff" + f.read(1)
        if len(marker) < 2 or marker[0] != 0xFF or marker[1] in (0xDA, 0xD9):
            return packets
        length = struct.unpack(">H", f.read(2))[0]
        if length < 2:
            return packets
        body = f.read(length - 2)
        if marker[1] == 0xE1 and body.startswith(_JPEG_XMP):
            packets.append(body[len(_JPEG_XMP):])


# --- image card ------------------------------------------------------------------------------------------

def _from_card(packet: bytes) -> tuple:
    """(prompt, generator) from one XMP packet; ("", "") when it holds no card."""
    # Images can come from anywhere, and the standard XML parser expands entities. No XMP needs a DTD.
    if CARD_NAMESPACE.encode() not in packet or b"<!DOCTYPE" in packet or b"<!ENTITY" in packet:
        return "", ""
    try:
        node = ET.fromstring(packet.decode("utf-8")).find(f".//{{{CARD_NAMESPACE}}}json")
        card = json.loads(node.text) if node is not None and node.text else {}
    except (ET.ParseError, ValueError, RecursionError):
        return "", ""
    if not isinstance(card, dict):
        return "", ""
    return tuple(v.strip() if isinstance(v, str) else "" for v in (card.get("prompt"), card.get("generator")))


# --- ComfyUI ---------------------------------------------------------------------------------------------

def _from_comfy(raw: bytes, stem: str) -> tuple:
    """(prompt, [models]) traced from the node that saved the image called `stem`."""
    try:
        graph = json.loads(raw.decode("utf-8", errors="replace"))
    except (ValueError, RecursionError):
        return "", []
    if not isinstance(graph, dict):
        return "", []
    nodes = {str(k): n["inputs"] for k, n in graph.items()
             if isinstance(n, dict) and isinstance(n.get("inputs"), dict)}

    texts, models, seen = [], [], set()
    # An explicit stack, newest first, so the walk is depth-first in input order at any graph size.
    stack = [("link", node) for node in reversed(_output_nodes(nodes, stem))]
    while stack:
        what, item = stack.pop()
        if what == "text":
            texts.append(item)
            continue
        if item in seen:
            continue
        seen.add(item)
        inputs = nodes[item]
        for key in _MODEL_INPUTS:
            if isinstance(inputs.get(key), str) and inputs[key].strip():
                models.append(inputs[key].strip())
        found = []
        for key, value in inputs.items():
            name = key.lower()
            if "negative" in name or "system" in name or _unused_branch(nodes, inputs, name):
                continue
            target = _link(nodes, value)
            if target is not None:
                found.append(("link", target))
            elif isinstance(value, str) and name in _TEXT_INPUTS and value.strip():
                found.append(("text", value.strip()))
        stack.extend(reversed(found))
    return "\n\n".join(dict.fromkeys(texts)), list(dict.fromkeys(models))


def _link(nodes: dict, value):
    """The node id a link points at, or None. A link is [node id, output number]."""
    if isinstance(value, list) and len(value) == 2 and isinstance(value[1], int) and str(value[0]) in nodes:
        return str(value[0])
    return None


def _output_nodes(nodes: dict, stem: str) -> list:
    """The nodes that saved this image. One run can save several images, each carrying the same whole graph; the
    file name tells them apart while it still starts with a node's filename_prefix. Otherwise every saving node
    counts, then every node nothing else uses."""
    saving = {k: v["filename_prefix"] for k, v in nodes.items() if isinstance(v.get("filename_prefix"), str)}
    if saving:
        names = {k: p.replace("\\", "/").rsplit("/", 1)[-1] for k, p in saving.items()}
        matching = [k for k, name in names.items() if name and stem.startswith(name)]
        longest = max((len(names[k]) for k in matching), default=0)
        return [k for k in matching if len(names[k]) == longest] or list(saving)
    used = {_link(nodes, v) for inputs in nodes.values() for v in inputs.values()}
    return [k for k in nodes if k not in used]


def _unused_branch(nodes: dict, inputs: dict, name: str) -> bool:
    """True for the side of an on_true / on_false switch that was not taken, when the graph says which was."""
    if name not in ("on_true", "on_false"):
        return False
    switch = inputs.get("switch")
    source = _link(nodes, switch)
    if source is not None:
        switch = nodes[source].get("value")
    return isinstance(switch, bool) and switch != (name == "on_true")
