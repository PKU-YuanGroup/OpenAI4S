"""Images the model looked at through ``host.view_image``: reference to wire.

G-98: ``host.view_image(path, crop=...)`` showed a card to the user and the
model never received a pixel, so the figure Skills' "crop each panel and look"
step looked at nothing. Now a viewed image is attached to the result of the
Cell that viewed it, for a model that accepts images.

The history -- and therefore the Action Ledger, branch forks and compaction --
keeps a *reference* to each viewed image, never its bytes:

    message["images"] = [{"type": "image_ref", "path": ..., "sha256": ...,
                          "mime": ..., "crop": [...], "crop_unit": ...}]

on the user observation of a fenced Cell or on the tool result of a
``run_cell`` call. :func:`materialize` turns those references into wire image
parts right before a provider request (:func:`openai4s.agent.runtime.
_sendable_messages`), re-reading the file and checking its digest, so a
resumed session rebuilds the same request from the reference alone. A file
that changed after it was viewed is not silently swapped in: the model reads
a note instead.

Bytes are bounded twice: a downscale (long edge, pixel area) and a byte cap
per image and per request. Cropping and downscaling need an image library;
Pillow is optional and imported only at the use site. Without it a PNG, JPEG
or WebP under the byte cap is sent whole (and the label says the crop could
not be applied); anything else is replaced by a note.

The resolved parts are provider-neutral: a user observation's ``content``
becomes the existing ``[{"type": "text"}, {"type": "image"}]`` part list, and
a tool result keeps its string ``content`` and carries ``image_parts`` that
each wire assembler in :mod:`openai4s.llm.messages` puts where that wire
accepts an image next to a tool result.
"""

from __future__ import annotations

import base64
import hashlib
import io
import math
import os
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

#: Sidecar key on a history message holding image references.
IMAGES_KEY = "images"
#: Sidecar key on a send-time tool message holding resolved wire parts.
IMAGE_PARTS_KEY = "image_parts"
IMAGE_REF_TYPE = "image_ref"

#: How many images one Cell's result may carry to the next model call.
DEFAULT_IMAGES_PER_TURN = 8
#: How many viewed images one request carries; older ones become a note.
DEFAULT_IMAGES_IN_CONTEXT = 8
#: Downscale bound: the long edge and the pixel area every wire handles
#: without resizing it again (and without the token cost growing past it).
MAX_EDGE_PX = 1568
MAX_PIXELS = 1_150_000
#: What one encoded image, and all images of one request, may weigh.
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 12 * 1024 * 1024
#: The file is read whole to be hashed; this bounds what enters the process.
MAX_SOURCE_BYTES = 64 * 1024 * 1024
#: Token estimate for an image whose size is unknown (no image library).
UNKNOWN_IMAGE_TOKENS = 1_600
#: Token estimate for an image that is in the history but not sent.
DROPPED_IMAGE_TOKENS = 16

#: Formats a wire accepts as they are, when there is no library to convert.
_PASSTHROUGH_MIMES = frozenset({"image/png", "image/jpeg", "image/webp"})

NOT_SHOWN_NOTE = "[image not shown: this model does not accept images]"


def _env_count(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        return default
    return max(0, value)


def images_per_turn() -> int:
    """``OPENAI4S_MODEL_IMAGES_PER_TURN``: images one Cell may hand the model."""
    return _env_count("OPENAI4S_MODEL_IMAGES_PER_TURN", DEFAULT_IMAGES_PER_TURN)


def images_in_context() -> int:
    """``OPENAI4S_MODEL_IMAGES_IN_CONTEXT``: images one request may carry."""
    return _env_count("OPENAI4S_MODEL_IMAGES_IN_CONTEXT", DEFAULT_IMAGES_IN_CONTEXT)


def _image_library() -> Any:
    """Pillow's ``Image`` module, or None. Never a hard dependency."""
    try:
        from PIL import Image  # noqa: PLC0415 - optional, guarded at use site
    except Exception:  # noqa: BLE001 - absent or broken: degrade
        return None
    return Image


def sniff_mime(head: bytes) -> str | None:
    """The image type the first bytes declare, from magic numbers only."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def normalize_crop(crop: Any) -> tuple[list[float], str] | None:
    """``crop=[x0, y0, x1, y1]`` as (box, unit), or None for no crop.

    All four values at most 1 are fractions of the width and height (the
    origin is the top-left corner); otherwise they are pixels of the saved
    file, which is what the figure Skills' ``panel_crops`` return.
    """
    if crop is None:
        return None
    if isinstance(crop, (str, bytes)) or not isinstance(crop, Sequence):
        raise ValueError("view_image: crop must be [x0, y0, x1, y1]")
    if len(crop) != 4:
        raise ValueError("view_image: crop must have exactly four numbers")
    box: list[float] = []
    for value in crop:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("view_image: crop values must be numbers")
        number = float(value)
        if not math.isfinite(number) or number < 0:
            raise ValueError("view_image: crop values must be finite and >= 0")
        box.append(number)
    if box[2] <= box[0] or box[3] <= box[1]:
        raise ValueError("view_image: crop needs x1 > x0 and y1 > y0")
    unit = "fraction" if max(box) <= 1.0 else "pixel"
    return box, unit


def _pixel_box(
    box: Sequence[float], unit: str, width: int, height: int
) -> tuple[int, int, int, int] | None:
    if unit == "fraction":
        left, top = box[0] * width, box[1] * height
        right, bottom = box[2] * width, box[3] * height
    else:
        left, top, right, bottom = box
    x0 = max(0, min(width, int(math.floor(left))))
    y0 = max(0, min(height, int(math.floor(top))))
    x1 = max(0, min(width, int(math.ceil(right))))
    y1 = max(0, min(height, int(math.ceil(bottom))))
    if x1 <= x0 or y1 <= y0:
        return None
    return x0, y0, x1, y1


def _target_size(width: int, height: int) -> tuple[int, int]:
    if width <= 0 or height <= 0:
        return max(1, width), max(1, height)
    scale = min(
        1.0, MAX_EDGE_PX / max(width, height), math.sqrt(MAX_PIXELS / (width * height))
    )
    return max(1, int(width * scale)), max(1, int(height * scale))


def _tokens_for(width: int, height: int) -> int:
    return max(1, math.ceil(width * height / 750))


def _read_bounded(path: Path) -> bytes | None:
    """The whole file, or None when it is larger than ``MAX_SOURCE_BYTES``."""
    with open(path, "rb") as handle:
        data = handle.read(MAX_SOURCE_BYTES + 1)
    return None if len(data) > MAX_SOURCE_BYTES else data


def _crop_words(ref: Mapping[str, Any]) -> str:
    crop = ref.get("crop")
    if not isinstance(crop, list) or len(crop) != 4:
        return ""
    unit = "px" if ref.get("crop_unit") == "pixel" else "of the image"
    values = ", ".join(f"{value:g}" for value in crop)
    return f", crop [{values}] {unit}"


def make_ref(
    path: str | os.PathLike[str],
    *,
    crop: tuple[list[float], str] | None = None,
    name: str | None = None,
    version_id: str | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    """A reference to ``path`` as viewed now, or (None, why it cannot be sent).

    The digest pins the bytes the model is shown: :func:`materialize` refuses
    a file that no longer matches it.
    """
    target = Path(path)
    label = name or target.name
    try:
        data = _read_bounded(target)
    except OSError:
        return None, f"{label} could not be read"
    if data is None:
        return None, f"{label} is larger than {MAX_SOURCE_BYTES // (1024 * 1024)} MiB"
    mime = sniff_mime(data[:16])
    library = _image_library()
    width = height = 0
    if library is not None:
        try:
            with library.open(io.BytesIO(data)) as image:
                width, height = image.size
                if mime is None:
                    # A format the library reads (TIFF, BMP, ...) is sent as PNG.
                    mime = "image/png"
        except Exception:  # noqa: BLE001 - not an image the library reads
            if mime is None:
                return None, f"{label} is not an image the model can be shown"
    elif mime not in _PASSTHROUGH_MIMES:
        return None, (
            f"{label} is not a PNG, JPEG or WebP image, and the daemon has no "
            "image library to convert it"
        )
    tokens = UNKNOWN_IMAGE_TOKENS
    if width and height:
        box_w, box_h = width, height
        if crop is not None:
            pixels = _pixel_box(crop[0], crop[1], width, height)
            if pixels is None:
                return None, f"the crop box lies outside {label}"
            box_w, box_h = pixels[2] - pixels[0], pixels[3] - pixels[1]
        tokens = _tokens_for(*_target_size(box_w, box_h))
    ref: dict[str, Any] = {
        "type": IMAGE_REF_TYPE,
        "path": str(target),
        "name": label,
        "sha256": hashlib.sha256(data).hexdigest(),
        "bytes": len(data),
        "mime": mime,
        "tokens": tokens,
    }
    if crop is not None:
        ref["crop"] = list(crop[0])
        ref["crop_unit"] = crop[1]
    if version_id:
        ref["version_id"] = str(version_id)
    return ref, None


def refs_of(message: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The image references a history message carries (possibly none)."""
    value = message.get(IMAGES_KEY)
    if not isinstance(value, list):
        return []
    return [
        dict(item)
        for item in value
        if isinstance(item, Mapping) and item.get("type") == IMAGE_REF_TYPE
    ]


def take_viewed_images(dispatcher: Any) -> list[dict[str, Any]]:
    """Drain the images the last Cell viewed for the model (none if unsupported)."""
    take = getattr(dispatcher, "take_viewed_images", None)
    if not callable(take):
        return []
    try:
        taken = take()
    except Exception:  # noqa: BLE001 - an image never breaks a Cell's result
        return []
    if not isinstance(taken, list):
        return []
    return [
        dict(item)
        for item in taken
        if isinstance(item, Mapping) and item.get("type") == IMAGE_REF_TYPE
    ]


def _window(messages: Sequence[Mapping[str, Any]]) -> set[tuple[int, int]]:
    """(message index, ref index) of the images a request carries in full."""
    positions = [
        (index, ordinal)
        for index, message in enumerate(messages)
        for ordinal, ref in enumerate(refs_of(message))
        if not ref.get("dropped")
    ]
    limit = images_in_context()
    return set(positions[-limit:]) if limit else set()


def image_tokens_by_message(messages: Sequence[Mapping[str, Any]]) -> list[int]:
    """Estimated image tokens per message, as :func:`materialize` would send."""
    kept = _window(messages)
    out: list[int] = []
    for index, message in enumerate(messages):
        total = 0
        for ordinal, ref in enumerate(refs_of(message)):
            if (index, ordinal) in kept:
                tokens = ref.get("tokens")
                total += (
                    int(tokens)
                    if isinstance(tokens, int) and tokens > 0
                    else UNKNOWN_IMAGE_TOKENS
                )
            else:
                total += DROPPED_IMAGE_TOKENS
        out.append(total)
    return out


def drop_old_images(
    messages: Sequence[Mapping[str, Any]], *, keep_messages: int = 1
) -> tuple[list[dict[str, Any]], int]:
    """Mark every image but those of the newest carriers as dropped.

    Compaction calls this before it summarizes anything: an image is the most
    expensive and least durable thing in a long context. Returns the copied
    messages and how many references were newly dropped. A dropped reference
    stays in the history (a few tokens) so the model is told it existed.
    """
    out = [dict(message) for message in messages]
    carriers = [index for index, message in enumerate(out) if refs_of(message)]
    keep = set(carriers[-keep_messages:]) if keep_messages > 0 else set()
    dropped = 0
    for index in carriers:
        if index in keep:
            continue
        refs = refs_of(out[index])
        for ref in refs:
            if not ref.get("dropped"):
                ref["dropped"] = True
                dropped += 1
        out[index][IMAGES_KEY] = refs
    return out, dropped


class _Prepared:
    __slots__ = ("data", "mime", "note")

    def __init__(self, data: str, mime: str, note: str = "") -> None:
        self.data = data
        self.mime = mime
        self.note = note


class _PreparedCache:
    """Encoded images by (digest, crop), bounded by total size."""

    def __init__(self, limit: int = 48 * 1024 * 1024) -> None:
        self.limit = limit
        self._items: OrderedDict[tuple[Any, ...], _Prepared] = OrderedDict()
        self._size = 0
        self._lock = threading.Lock()

    def get(self, key: tuple[Any, ...]) -> _Prepared | None:
        with self._lock:
            item = self._items.get(key)
            if item is not None:
                self._items.move_to_end(key)
            return item

    def put(self, key: tuple[Any, ...], item: _Prepared) -> None:
        with self._lock:
            if key in self._items:
                return
            self._items[key] = item
            self._size += len(item.data)
            while self._size > self.limit and self._items:
                _, old = self._items.popitem(last=False)
                self._size -= len(old.data)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._size = 0


_CACHE = _PreparedCache()


def _encode(library: Any, image: Any) -> tuple[bytes, str]:
    has_alpha = image.mode in ("RGBA", "LA") or (
        image.mode == "P" and "transparency" in image.info
    )
    image = image.convert("RGBA" if has_alpha else "RGB")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    data = buffer.getvalue()
    if len(data) <= MAX_IMAGE_BYTES:
        return data, "image/png"
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="JPEG", quality=85)
    return buffer.getvalue(), "image/jpeg"


def _prepare(ref: Mapping[str, Any], data: bytes) -> tuple[_Prepared | None, str]:
    crop = ref.get("crop")
    unit = str(ref.get("crop_unit") or "fraction")
    key = (ref.get("sha256"), tuple(crop) if isinstance(crop, list) else None, unit)
    cached = _CACHE.get(key)
    if cached is not None:
        return cached, ""
    name = str(ref.get("name") or "image")
    library = _image_library()
    if library is None:
        mime = sniff_mime(data[:16])
        if mime not in _PASSTHROUGH_MIMES:
            return None, f"{name} needs an image library the daemon does not have"
        if len(data) > MAX_IMAGE_BYTES:
            return None, (
                f"{name} is larger than {MAX_IMAGE_BYTES // (1024 * 1024)} MiB "
                "and the daemon has no image library to shrink it"
            )
        note = (
            "whole image: the crop needs an image library the daemon does not have"
            if isinstance(crop, list)
            else ""
        )
        prepared = _Prepared(base64.b64encode(data).decode("ascii"), str(mime), note)
        _CACHE.put(key, prepared)
        return prepared, ""
    try:
        with library.open(io.BytesIO(data)) as source:
            source.load()
            image = source
            if getattr(source, "n_frames", 1) > 1:
                source.seek(0)
            if isinstance(crop, list) and len(crop) == 4:
                box = _pixel_box(crop, unit, *source.size)
                if box is None:
                    return None, f"the crop box lies outside {name}"
                image = source.crop(box)
            target = _target_size(*image.size)
            if target != image.size:
                resample = getattr(library, "Resampling", library).LANCZOS
                image = image.resize(target, resample)
            encoded, mime = _encode(library, image)
    except Exception:  # noqa: BLE001 - undecodable or a decompression bomb
        return None, f"{name} could not be decoded as an image"
    if len(encoded) > MAX_IMAGE_BYTES:
        return None, f"{name} is still too large after downscaling"
    prepared = _Prepared(base64.b64encode(encoded).decode("ascii"), mime)
    _CACHE.put(key, prepared)
    return prepared, ""


def resolve_ref(ref: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """(wire image part, label) for a reference, or (None, why not)."""
    name = str(ref.get("name") or "image")
    path = ref.get("path")
    if not isinstance(path, str) or not path:
        return None, f"{name} has no stored location"
    try:
        data = _read_bounded(Path(path))
    except OSError:
        return None, f"{name} is no longer available"
    if data is None:
        return None, f"{name} is now larger than the image read limit"
    if hashlib.sha256(data).hexdigest() != ref.get("sha256"):
        return None, f"{name} changed after it was viewed; view it again to look"
    prepared, problem = _prepare(ref, data)
    if prepared is None:
        return None, problem
    label = f"[image viewed with host.view_image: {name}{_crop_words(ref)}"
    if prepared.note:
        label += f"; {prepared.note}"
    label += "]"
    return {"type": "image", "data": prepared.data, "mime": prepared.mime}, label


def _not_attached(reason: str) -> str:
    return f"[image not attached: {reason}]"


def _resolved_parts(
    message: Mapping[str, Any],
    index: int,
    kept: set[tuple[int, int]],
    budget: list[int],
) -> list[dict[str, Any]]:
    parts: list[dict[str, Any]] = []
    for ordinal, ref in enumerate(refs_of(message)):
        name = str(ref.get("name") or "image")
        if (index, ordinal) not in kept:
            parts.append(
                {
                    "type": "text",
                    "text": _not_attached(
                        f"{name} was viewed earlier and is no longer in context; "
                        "view it again to look"
                    ),
                }
            )
            continue
        part, label = resolve_ref(ref)
        if part is None:
            parts.append({"type": "text", "text": _not_attached(label)})
            continue
        size = len(part["data"])
        if size > budget[0]:
            parts.append(
                {
                    "type": "text",
                    "text": _not_attached(
                        f"{name} would exceed this request's image byte budget"
                    ),
                }
            )
            continue
        budget[0] -= size
        parts.append({"type": "text", "text": label})
        parts.append(part)
    return parts


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if content is None:
        return ""
    return str(content)


def materialize(
    messages: Iterable[Mapping[str, Any]], *, vision: bool
) -> list[dict[str, Any]]:
    """This request's copy of ``messages`` with references turned into images.

    A model that accepts images gets the newest :func:`images_in_context`
    images as wire parts and a note for each older or unavailable one; a
    text-only model gets one note per message saying images were left out.
    Messages without references are returned as copies, unchanged.
    """
    out = [dict(message) for message in messages]
    carriers = [index for index, message in enumerate(out) if IMAGES_KEY in message]
    if not carriers:
        return out
    kept = _window(out) if vision else set()
    budget = [MAX_TOTAL_IMAGE_BYTES]
    # Newest first, so the image budget is spent on what the model just saw.
    resolved: dict[int, list[dict[str, Any]]] = {}
    for index in reversed(carriers):
        resolved[index] = (
            _resolved_parts(out[index], index, kept, budget) if vision else []
        )
    for index in carriers:
        message = out[index]
        refs = refs_of(message)
        message.pop(IMAGES_KEY, None)
        if not refs:
            continue
        if not vision:
            message["content"] = _text_of(message.get("content")) + (
                "\n" + NOT_SHOWN_NOTE
            )
            continue
        parts = resolved[index]
        if message.get("role") == "tool":
            notes = [part["text"] for part in parts if part.get("type") == "text"]
            images = [part for part in parts if part.get("type") == "image"]
            if images:
                message[IMAGE_PARTS_KEY] = parts
            else:
                message["content"] = "\n".join(
                    [_text_of(message.get("content")), *notes]
                )
            continue
        content = message.get("content")
        head: list[dict[str, Any]] = (
            [dict(part) for part in content if isinstance(part, Mapping)]
            if isinstance(content, list)
            else [{"type": "text", "text": _text_of(content)}]
        )
        message["content"] = head + parts
    return out


def image_parts_of(message: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The resolved parts a send-time tool message carries (text and image)."""
    value = message.get(IMAGE_PARTS_KEY)
    if not isinstance(value, list):
        return []
    return [
        dict(part)
        for part in value
        if isinstance(part, Mapping)
        and (
            (part.get("type") == "text" and isinstance(part.get("text"), str))
            or (part.get("type") == "image" and (part.get("data") or part.get("url")))
        )
    ]


def carries_images(message: Mapping[str, Any]) -> bool:
    """Whether a send-time message would put an image on the wire."""
    content = message.get("content")
    if isinstance(content, list) and any(
        isinstance(part, Mapping) and part.get("type") == "image" for part in content
    ):
        return True
    return any(part.get("type") == "image" for part in image_parts_of(message))


def strip_image_parts(messages: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Copies without tool-result images, each replaced by the not-shown note."""
    out: list[dict[str, Any]] = []
    for message in messages:
        copy = dict(message)
        if IMAGE_PARTS_KEY in copy:
            copy.pop(IMAGE_PARTS_KEY, None)
            copy["content"] = _text_of(copy.get("content")) + "\n" + NOT_SHOWN_NOTE
        out.append(copy)
    return out


__all__ = [
    "DEFAULT_IMAGES_IN_CONTEXT",
    "DEFAULT_IMAGES_PER_TURN",
    "IMAGES_KEY",
    "IMAGE_PARTS_KEY",
    "IMAGE_REF_TYPE",
    "NOT_SHOWN_NOTE",
    "carries_images",
    "drop_old_images",
    "image_parts_of",
    "image_tokens_by_message",
    "images_in_context",
    "images_per_turn",
    "make_ref",
    "materialize",
    "normalize_crop",
    "refs_of",
    "resolve_ref",
    "sniff_mime",
    "strip_image_parts",
    "take_viewed_images",
]
