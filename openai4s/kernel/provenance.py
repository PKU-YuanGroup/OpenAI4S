"""Object-level data provenance.

Runs INSIDE the kernel worker. The design goal: observe data flow at the OBJECT
level — attach the source `version_id` of each
artifact to the objects read from it, then when an object is written back out,
collect every input version_id it carries and report the lineage edges to the
host.

Mechanism:
 _PROV_ATTR = "_openai4s_src"..... a frozenset[version_id] attached to objects.
 OPENAI4S_PROVENANCE_OFF=1......... global escape hatch.
 _prov_wrap_reader............... tags a reader's return value with the source
 version resolved from its path argument.
 _prov_wrap_method_writer........ on save, gathers __openai4s_runtime_inputs__
 off the object and reports edges to the host.
 scalar/container propagation.... __getitem__ / slices / json.loads etc. carry
 the tag forward; scalar binops merge tags.
 _PROV_JSON_LEAF_CAP = 10_000.... beyond this, side-table-only (no per-leaf
 wrapper) to avoid O(n) blowup.

We can't set attributes on builtin scalars (int/bytes), so like openai4s we keep a
side WeakValueDictionary-ish id->tags table for those and only set _openai4s_src
on rich objects (DataFrame/ndarray/dict/list) that accept attributes. A str is
never tagged in place: a read that yields one hands back a _TaggedStr copy.
"""

from __future__ import annotations

import builtins
import functools
import json as _json
import os
import sys
from typing import Any, Callable

_PROV_ATTR = "_openai4s_src"
_PROV_JSON_LEAF_CAP = 10_000
PROVENANCE_VERSION = "1"

_installed = False
_host_call: Callable[[str, list], Any] | None = None
_current_cell_id: list[str | None] = [None]
# Stable filesystem root captured when the worker installs provenance. User
# code may chdir later; absolute identity follows that live cwd, while logical
# artifact names stay relative to the kernel's original execution root.
_execution_root: list[str | None] = [None]
# Side table for objects that cannot hold attributes. EVERY builtin container
# lands here -- list and dict included, so this is the primary path for
# `json.loads` results, not a fallback for exotic scalars.
#
# It used to be `id(obj) -> frozenset`, and an id is not an identity: CPython
# reuses the address of a freed object immediately. Tag a tuple, let it go, and
# the very next allocation of the same shape inherits its lineage -- reproduced
# on the *first* allocation, not after a long run. The result was a fabricated
# provenance edge: an object that had never touched an artifact reporting that
# artifact as its source. For a system whose claim is that a result is
# reconstructible, provenance that is wrong is worse than provenance that is
# absent, because it is the kind that gets believed.
#
# So the entry holds the object itself. While an entry lives its id cannot be
# reused, and the identity check on read states the invariant rather than
# relying on it. The strong reference is a real cost -- a tagged list stays
# alive -- so the table is bounded twice and evicts oldest-first. Eviction
# loses a tag, which is the safe direction: absent, never wrong.
_side_tags: "dict[int, tuple[Any, frozenset]]" = {}

#: How many tagged objects the side table may pin, and roughly how many bytes.
#: `getsizeof` measures the container rather than its contents, so it is a
#: guard rather than an accounting -- the count is the real backstop.
MAX_SIDE_TAGS = 2048
MAX_SIDE_TAG_BYTES = 64 * 1024 * 1024

#: How many tags were dropped to stay inside those bounds. Read by nothing yet;
#: it exists so that "we do not know this object's origin" can later be
#: distinguished from "this object has no origin", which are different claims.
_side_tags_evicted = [0]
_side_tags_bytes = [0]


def _off() -> bool:
    return os.environ.get("OPENAI4S_PROVENANCE_OFF") == "1"


def set_cell_id(cell_id: str | None) -> None:
    _current_cell_id[0] = cell_id


def get_tags(obj: Any) -> frozenset:
    """Return the source version_id tags carried by obj (empty if none)."""
    t = getattr(obj, _PROV_ATTR, None)
    if isinstance(t, frozenset):
        return t
    entry = _side_tags.get(id(obj))
    # `entry[0] is obj` is the whole point: an id alone cannot tell you the
    # object it named still exists, and answering from a recycled address is
    # how an unrelated object acquires someone else's lineage.
    if entry is not None and entry[0] is obj:
        return entry[1]
    return frozenset()


#: Values a library hands out as one object: every missing string a CSV parses
#: is `numpy.nan`, every element of a boolean column `numpy.True_` or
#: `numpy.False_`, every missing timestamp `pandas.NaT`. The stdlib JSON
#: decoder also reuses its non-finite floats across independent parses.
#: Looked up in `sys.modules`, never imported.
_LIBRARY_CONSTANTS = (
    ("json.decoder", ("NaN", "PosInf", "NegInf")),
    ("numpy", ("True_", "False_", "nan")),
    ("pandas", ("NaT", "NA")),
)


def _shared_by_identity(obj: Any) -> bool:
    """Whether this object is one of the known shared constants.

    A tag lives on an object's identity -- attribute or side-table entry alike
    -- so it is a claim about this read only while the object is this read's
    own. Equal immutables are often one object: CPython keeps one None, True
    and False, caches small ints, the empty str/bytes/tuple and one object per
    latin-1 character or byte. Tagging those made `json.loads` of a tracked
    `false`, `null`, `1` or `"\\n"` tag every such value in the process, and a
    later write of one reported that file as its input. Refusing loses a tag,
    which is the safe direction: absent, never wrong.

    Every exact str is refused as well: even a long string may be interned or
    held by user code. Readers carry its tag on a fresh _TaggedStr instead.
    This is not a general alias detector for other user-shared values (see
    docs/TODO.md).
    """
    if any(obj is single for single in (None, True, False, Ellipsis, NotImplemented)):
        return True
    kind = type(obj)
    if kind is int:
        # The small-int cache, asked rather than restated: arithmetic draws its
        # results from it, so only a cached value comes back as itself.
        return obj + 0 is obj
    if kind is str:
        # Whether one is cannot be told from the string: the interpreter
        # interns identifier-like literals, equal constants of one Cell are one
        # object, and a frame hands back the very object assigned into it.
        # `_tag_read` carries a string's lineage on a `_TaggedStr` copy the
        # read owns instead; that subclass is unaffected.
        return True
    if kind is bytes:
        # The empty bytes and every single byte are one object each.
        return len(obj) <= 1
    if kind is tuple:
        return not obj
    for module_name, names in _LIBRARY_CONSTANTS:
        module = sys.modules.get(module_name)
        if module is not None and any(obj is getattr(module, n, None) for n in names):
            return True
    return False


def set_tags(obj: Any, tags: frozenset) -> Any:
    """Attach tags to obj; fall back to the side table for atomic objects.

    Known shared constants are left untagged."""
    if not tags or _shared_by_identity(obj):
        return obj
    try:
        object.__setattr__(obj, _PROV_ATTR, frozenset(tags))
    except (AttributeError, TypeError):
        _remember_side_tag(obj, frozenset(tags))
    return obj


def _remember_side_tag(obj: Any, tags: frozenset) -> None:
    """Pin one object and its tags, evicting oldest-first to stay bounded."""
    key = id(obj)
    previous = _side_tags.pop(key, None)
    if previous is not None:
        _side_tags_bytes[0] -= _approx_size(previous[0])
    _side_tags[key] = (obj, tags)
    _side_tags_bytes[0] += _approx_size(obj)
    # Insertion-ordered eviction rather than true LRU: a read must not mutate
    # the table, because reads happen from the cell thread and from background
    # jobs, and a racing mutation on a read path is a worse bug than a slightly
    # less clever eviction order.
    while _side_tags and (
        len(_side_tags) > MAX_SIDE_TAGS or _side_tags_bytes[0] > MAX_SIDE_TAG_BYTES
    ):
        _oldest, dropped = next(iter(_side_tags.items()))
        del _side_tags[_oldest]
        _side_tags_bytes[0] -= _approx_size(dropped[0])
        _side_tags_evicted[0] += 1


def _approx_size(obj: Any) -> int:
    try:
        return int(sys.getsizeof(obj))
    except Exception:  # noqa: BLE001 - a size guard must never raise
        return 0


def merge_tags(*objs: Any) -> frozenset:
    out: frozenset = frozenset()
    for o in objs:
        out |= get_tags(o)
    return out


def _canonical_path(path: Any) -> tuple[str, str] | None:
    """Resolve one filesystem argument in the worker's real cwd.

    The host process can have a different cwd from this kernel.  Send it an
    absolute path for identity and a cwd-relative filename for display/logical
    artifact naming.  Paths outside the worker cwd fall back to their basename.
    """
    try:
        raw = os.fsdecode(os.fspath(path))
        # Match Python's file APIs exactly: relative paths use cwd, while a
        # literal '~' is not expanded unless user code expanded it first.
        lexical = os.path.abspath(raw)
        # Identity must follow filesystem symlinks before collapsing `..`.
        # `abspath("link/../x")` is only lexical and can name a different file
        # from the one open() actually reached through `link`.
        absolute = os.path.realpath(raw)
    except (TypeError, ValueError, OSError):
        return None
    try:
        relative = os.path.relpath(
            lexical,
            os.path.abspath(_execution_root[0] or os.getcwd()),
        )
    except (ValueError, OSError):
        relative = os.path.basename(absolute)
    if relative == os.pardir or relative.startswith(os.pardir + os.sep):
        relative = os.path.basename(absolute)
    elif relative == os.curdir:
        relative = os.path.basename(absolute)
    if not relative:
        return None
    return absolute, relative


def _resolve_version(path: Any) -> str | None:
    if _host_call is None or path is None:
        return None
    location = _canonical_path(path)
    if location is None:
        return None
    try:
        resolved = _host_call("prov_resolve_path", [location[0]])
    except Exception:  # noqa: BLE001 - provenance must never break user code
        return None
    # Enforce the ``str | None`` contract.  The host may return a non-scalar
    # (e.g. an error/metadata dict) for an untracked path; an unhashable value
    # would crash ``frozenset({vid})`` at the call sites and take the whole
    # worker down (e.g. opening /proc/self/status for the RSS accounting).
    return resolved if isinstance(resolved, str) else None


def _first_path_arg(args: tuple, kwargs: dict, path_kw: str | None) -> Any:
    if path_kw and path_kw in kwargs:
        return kwargs[path_kw]
    return args[0] if args else None


def _prov_wrap_reader(fn: Callable, path_kw: str | None = None) -> Callable:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        result = fn(*args, **kwargs)
        if _off():
            return result
        path = _first_path_arg(args, kwargs, path_kw)
        vid = _resolve_version(path)
        if vid:
            result = _tag_read(result, frozenset({vid}))
        return result

    wrapper._openai4s_wrapped = True  # type: ignore[attr-defined]
    return wrapper


def _report_location(location: tuple[str, str] | None, tags: frozenset) -> None:
    if _host_call is None or not tags:
        return
    if location is None:
        return
    try:
        _host_call(
            "prov_record",
            [
                {
                    "path": location[0],
                    "filename": location[1],
                    "input_version_ids": sorted(tags),
                    "producing_cell_id": _current_cell_id[0],
                }
            ],
        )
    except Exception:  # noqa: BLE001
        pass


def _report_write(path: Any, tags: frozenset) -> None:
    _report_location(_canonical_path(path), tags)


def _prov_wrap_method_writer(cls: type, name: str, path_argno: int = 0) -> None:
    orig = getattr(cls, name, None)
    if orig is None or getattr(orig, "_openai4s_wrapped", False):
        return

    @functools.wraps(orig)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        res = orig(self, *args, **kwargs)
        if _off():
            return res
        path = (
            kwargs.get("path_or_buf")
            or kwargs.get("fname")
            or (args[path_argno] if len(args) > path_argno else None)
        )
        tags = get_tags(self)
        if path is not None:
            _report_write(path, tags)
        return res

    wrapper._openai4s_wrapped = True  # type: ignore[attr-defined]
    try:
        setattr(cls, name, wrapper)
    except (AttributeError, TypeError):
        pass


def _prov_wrap_func_writer(
    mod: Any, name: str, path_argno: int = 0, obj_argno: int = 1
) -> None:
    orig = getattr(mod, name, None)
    if orig is None or getattr(orig, "_openai4s_wrapped", False):
        return

    @functools.wraps(orig)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        res = orig(*args, **kwargs)
        if _off():
            return res
        path = args[path_argno] if len(args) > path_argno else None
        obj = args[obj_argno] if len(args) > obj_argno else None
        tags = get_tags(obj)
        if path is not None:
            _report_write(path, tags)
        return res

    wrapper._openai4s_wrapped = True  # type: ignore[attr-defined]
    setattr(mod, name, wrapper)


# --- builtin open: "w" write fires lineage, read tags the handle ---------

_real_open = builtins.open


class _ProvFileWriter:
    """Wraps a write-mode file handle: on close, report lineage from what was
    written (tags gathered from any tagged strings that passed through write)."""

    def __init__(self, fh: Any, path: Any):
        self._fh = fh
        # Freeze the location when open() resolves the relative path. A user
        # may chdir before the handle closes, but that must not change identity.
        self._location = _canonical_path(path)
        self._tags: frozenset = frozenset()

    def write(self, s: Any) -> Any:
        self._tags |= get_tags(s)
        return self._fh.write(s)

    def writelines(self, lines: Any) -> Any:
        seq = list(lines)
        for ln in seq:
            self._tags |= get_tags(ln)
        return self._fh.writelines(seq)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._fh, item)

    def __enter__(self) -> "_ProvFileWriter":
        self._fh.__enter__()
        return self

    def __exit__(self, *exc: object) -> Any:
        res = self._fh.__exit__(*exc)
        _report_location(self._location, self._tags)
        return res

    def close(self) -> None:
        self._fh.close()
        _report_location(self._location, self._tags)


class _ProvFileReader:
    """Wraps a read-mode handle so.read/.readline(s) return TAGGED scalars,
    carrying the source version_id forward through downstream string ops."""

    def __init__(self, fh: Any, tags: frozenset):
        self._fh = fh
        self._tags = tags

    def read(self, *a: Any, **k: Any) -> Any:
        return _tag_scalar(self._fh.read(*a, **k), self._tags)

    def readline(self, *a: Any, **k: Any) -> Any:
        return _tag_scalar(self._fh.readline(*a, **k), self._tags)

    def readlines(self, *a: Any, **k: Any) -> Any:
        return [_tag_scalar(ln, self._tags) for ln in self._fh.readlines(*a, **k)]

    def __iter__(self):
        for ln in self._fh:
            yield _tag_scalar(ln, self._tags)

    def __next__(self) -> Any:
        # `header = next(f)` is the ordinary way to skip a header line. Special
        # methods are looked up on the type, so `__getattr__` below never
        # supplied this one: the call raised "object is not an iterator" for a
        # tracked file while the same cell worked on an untracked one.
        return _tag_scalar(next(self._fh), self._tags)

    def __getattr__(self, item: str) -> Any:
        return getattr(self._fh, item)

    def __enter__(self) -> "_ProvFileReader":
        self._fh.__enter__()
        return self

    def __exit__(self, *exc: object) -> Any:
        return self._fh.__exit__(*exc)


# --- tagged scalar subclasses (openai4s _prov_wrap_scalar / _PROV_SCALAR_BINOPS)

# str/bytes methods that return a same-typed value we should keep tagged
_STR_PROPAGATING = frozenset(
    {
        "upper",
        "lower",
        "strip",
        "lstrip",
        "rstrip",
        "replace",
        "title",
        "capitalize",
        "swapcase",
        "format",
        "format_map",
        "expandtabs",
        "join",
        "zfill",
        "center",
        "ljust",
        "rjust",
        "casefold",
        "encode",
        "decode",
        "__add__",
        "__radd__",
        "__mul__",
        "__rmul__",
        "__getitem__",
        "__mod__",
        "__format__",
    }
)


def _make_tagged_class(base: type) -> type:
    """Build a base-subclass whose propagating methods re-tag their results."""

    class _Tagged(base):  # type: ignore[misc, valid-type]
        _openai4s_src: frozenset = frozenset()

        if base is str:

            def __str__(self) -> str:
                # print() and !s conversions must retain the read's carrier.
                return self

            def __rmod__(self, template: Any) -> Any:
                if not isinstance(template, str):
                    return NotImplemented
                return self._wrap(str.__mod__(template, self))

        def _wrap(self, value: Any) -> Any:
            if isinstance(value, (str, bytes)) and not isinstance(value, _Tagged):
                return _tag_scalar(value, self._openai4s_src)
            return value

        # A pickle names the class, and this one is local to a function, so
        # pickling one raised. It pickles as the plain value instead -- the tag
        # is dropped, which is the safe direction. A copy is this very value.
        def __reduce__(self) -> tuple:
            return base, (base.__getitem__(self, slice(None)),)

        def __copy__(self) -> Any:
            return self

        def __deepcopy__(self, memo: Any) -> Any:
            return self

    def _mk(name: str) -> Callable:
        orig = getattr(base, name)

        @functools.wraps(orig)
        def method(self: Any, *a: Any, **k: Any) -> Any:
            res = orig(self, *a, **k)
            return self._wrap(res)  # noqa: SLF001

        return method

    for _name in _STR_PROPAGATING:
        if hasattr(base, _name):
            setattr(_Tagged, _name, _mk(_name))
    return _Tagged


_TaggedStr = _make_tagged_class(str)
_TaggedBytes = _make_tagged_class(bytes)

#: Each tagged subclass with the plain type it copies, for worker code that
#: shows or observes a value as the value itself.
TAGGED_TYPES = ((_TaggedStr, str), (_TaggedBytes, bytes))


def _tag_scalar(value: Any, tags: frozenset) -> Any:
    """Return a tagged view of a str/bytes scalar (or side-table for others)."""
    if not tags:
        return value
    try:
        if isinstance(value, str):
            out = _TaggedStr(value)
            out._openai4s_src = frozenset(tags)  # noqa: SLF001
            return out
        if isinstance(value, bytes):
            out = _TaggedBytes(value)
            out._openai4s_src = frozenset(tags)  # noqa: SLF001
            return out
    except Exception:  # noqa: BLE001
        pass
    return set_tags(value, tags)


def _tag_read(value: Any, tags: frozenset) -> Any:
    """Tag what a read hands back. An exact `str` is never tagged in place --
    `_shared_by_identity` says why -- so it comes back as a tagged copy."""
    if type(value) is str:
        return _tag_scalar(value, tags)
    return set_tags(value, tags)


def _prov_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
    fh = _real_open(file, mode, *args, **kwargs)
    if _off():
        return fh
    if "w" in mode or "a" in mode or "x" in mode:
        return _ProvFileWriter(fh, file)
    # read mode: wrap so.read results carry the source version tag forward
    vid = _resolve_version(file)
    if vid:
        return _ProvFileReader(fh, frozenset({vid}))
    return fh


# --- json.loads propagation ------------------------------------------------

_real_json_loads = _json.loads


def _prov_json_loads(s: Any, *args: Any, **kwargs: Any) -> Any:
    obj = _real_json_loads(s, *args, **kwargs)
    if _off():
        return obj
    tags = get_tags(s)
    if tags:
        obj = _tag_read(obj, tags)
    return obj


def install(host_call: Callable[[str, list], Any]) -> None:
    """Monkeypatch the readers/writers. Idempotent; safe if libs are absent."""
    global _installed, _host_call
    _host_call = host_call
    if _installed:
        return
    _execution_root[0] = os.getcwd()
    _installed = True

    # builtins
    builtins.open = _prov_open  # type: ignore[assignment]
    _json.loads = _prov_json_loads  # type: ignore[assignment]

    # pandas
    try:
        import pandas as pd

        for rname, pkw in (
            ("read_csv", "filepath_or_buffer"),
            ("read_parquet", "path"),
            ("read_json", "path_or_buf"),
            ("read_pickle", "filepath_or_buffer"),
            ("read_excel", "io"),
        ):
            if hasattr(pd, rname):
                setattr(pd, rname, _prov_wrap_reader(getattr(pd, rname), pkw))
        for cls in (pd.DataFrame, pd.Series):
            for wname in ("to_csv", "to_parquet", "to_json", "to_pickle"):
                _prov_wrap_method_writer(cls, wname, path_argno=0)
        _patch_dataframe_getitem(pd)
        _patch_pandas_groupby(pd)
    except ImportError:
        pass

    # numpy
    try:
        import numpy as np

        np.load = _prov_wrap_reader(np.load, "file")  # type: ignore[assignment]
        _prov_wrap_func_writer(np, "save", path_argno=0, obj_argno=1)
    except ImportError:
        pass

    # matplotlib: wrapped as `matplotlib.figure` loads, never imported here.
    _install_matplotlib_figure_hook()


#: Imported by nothing in this module. Loading it loads matplotlib's font
#: manager, which scans every system font when its cache directory is empty --
#: and an enforced sandbox gives each kernel an empty private MPLCONFIGDIR. An
#: eager import here cost the first Cell of every new kernel 8-48 seconds on
#: macOS (`system_profiler`), `x = 1` included.
_MATPLOTLIB_FIGURE = "matplotlib.figure"


def _wrap_matplotlib_figure(module: Any) -> None:
    figure = getattr(module, "Figure", None)
    if isinstance(figure, type):
        _prov_wrap_method_writer(figure, "savefig", path_argno=0)
        _mark_figure_saves(figure)


#: H-24: what each figure showed when a Cell saved it to a file, by content:
#: the digest of its RGBA rendering at a fixed resolution -> the saved path.
#: The after-Cell capture (`server/artifacts.py`, `_capture_snippet`) looks an
#: unsaved figure's digest up here, so the same drawing made again -- a new
#: Figure object from re-run code, or one a no-op call marked changed -- is
#: not stored a second time beside the file the Cell wrote. Kernel lifetime,
#: oldest entries dropped first.
FIGURE_DIGEST_DPI = 72
#: The digest render's longest side, in pixels: a poster-sized figure is
#: rendered smaller rather than as a huge buffer (the same rule both sides).
_FIGURE_DIGEST_MAX_PIXELS = 1600
_SAVED_FIGURE_DIGESTS: dict[str, str] = {}
_SAVED_FIGURE_DIGESTS_MAX = 256


def figure_digest(fig: Any) -> str | None:
    """sha256 of ``fig`` rendered to raw RGBA, or None when it cannot render.

    The unwrapped ``Figure.savefig`` renders into a buffer, so neither the
    lineage writer nor the save mark sees it.
    """
    try:
        import hashlib
        import inspect
        import io

        width, height = fig.get_size_inches()
        dpi = min(
            FIGURE_DIGEST_DPI, _FIGURE_DIGEST_MAX_PIXELS / max(width, height, 1e-6)
        )
        buffer = io.BytesIO()
        inspect.unwrap(type(fig).savefig)(fig, buffer, format="rgba", dpi=dpi)
        return hashlib.sha256(buffer.getvalue()).hexdigest()
    except Exception:  # noqa: BLE001 - no digest is "not known to be saved"
        return None


def remember_saved_figure(digest: str | None, target: Any) -> None:
    if not digest:
        return
    try:
        path = os.path.abspath(os.fsdecode(os.fspath(target)))
    except (TypeError, ValueError):
        return
    _SAVED_FIGURE_DIGESTS.pop(digest, None)
    _SAVED_FIGURE_DIGESTS[digest] = path
    while len(_SAVED_FIGURE_DIGESTS) > _SAVED_FIGURE_DIGESTS_MAX:
        _SAVED_FIGURE_DIGESTS.pop(next(iter(_SAVED_FIGURE_DIGESTS)))


def saved_figure_path(digest: str | None) -> str | None:
    """The file a Cell saved this exact drawing to, while that file exists."""
    path = _SAVED_FIGURE_DIGESTS.get(digest) if digest else None
    return path if path and os.path.isfile(path) else None


#: H-21: a figure a Cell saves as a raster image also gets a PDF copy, staged
#: where the after-Cell capture freezes it beside that image's version as its
#: vector twin (`server/artifacts.py`, `attach_vector_twin`; the same staging
#: folder and name rules, pinned equal by a test). Written here, while the
#: Figure still exists: a Cell usually closes it right after.
VECTOR_TWIN_STAGING = (".openai4s", "figure-vectors")
#: R1-ART-19: what a PDF copy costs is the number of marks it draws one by one
#: -- a marker on a line, a collection item (scatter point, segment, mesh
#: cell), a patch -- at about 5-25 us apiece, against about 0.2 us for each
#: vertex of a plain line (measured with matplotlib 3.11). The copy was made
#: on every savefig below 200,000 points counted the line way, so a 150,000-
#: point scatter cost about 0.7 s a save (3.4 s coloured) and a pcolormesh
#: was not counted at all. Past either limit the figure keeps only its raster
#: and a note says why (`VECTOR_TWIN_OMITTED_SUFFIX`).
VECTOR_TWIN_MAX_MARKS = 10_000
VECTOR_TWIN_MAX_POINTS = 200_000
#: The note staged in place of the PDF: ``<staged pdf name>`` + this.
VECTOR_TWIN_OMITTED_SUFFIX = ".omitted.json"
_NO_MARKER = (None, "None", "none", "", " ")
_RASTER_FORMATS = frozenset({"png", "jpg", "jpeg", "tif", "tiff", "webp", "bmp"})
#: The savefig options that decide what the image shows, carried to the copy.
_TWIN_OPTIONS = (
    "bbox_inches",
    "pad_inches",
    "transparent",
    "facecolor",
    "edgecolor",
    "bbox_extra_artists",
)


def vector_twin_staged_name(relative: str) -> str:
    """The flat staging name of ``relative``'s vector twin (no sub-folders)."""
    stem = os.path.splitext(str(relative).replace(os.sep, "/"))[0]
    return stem.replace("/", "__") + ".pdf"


def figure_marks(fig: Any) -> tuple[int, int]:
    """``(marks, line vertices)`` a PDF of ``fig`` would draw.

    Counted from the artists, without rendering. A QuadMesh is counted by its
    cells: asking it for its paths would build one per cell.
    """
    marks = vertices = 0
    for ax in fig.axes:
        for line in ax.get_lines():
            count = len(line.get_xydata())
            vertices += count
            if line.get_marker() not in _NO_MARKER:
                marks += count
        for coll in ax.collections:
            coordinates = getattr(coll, "get_coordinates", None)
            if callable(coordinates):
                rows, cols = coordinates().shape[:2]
                marks += max(rows - 1, 0) * max(cols - 1, 0)
            else:
                marks += max(len(coll.get_offsets()), len(coll.get_paths()))
        marks += len(ax.patches)
    return marks, vertices


def vector_twin_omission(fig: Any) -> dict | None:
    """Why ``fig`` gets no vector copy, or None when it gets one."""
    marks, vertices = figure_marks(fig)
    if marks > VECTOR_TWIN_MAX_MARKS:
        return {"reason": "marks", "count": marks, "limit": VECTOR_TWIN_MAX_MARKS}
    if vertices > VECTOR_TWIN_MAX_POINTS:
        return {"reason": "points", "count": vertices, "limit": VECTOR_TWIN_MAX_POINTS}
    return None


def stage_vector_twin(fig: Any, target: Any, options: dict) -> None:
    """Stage a PDF of ``fig`` for the raster file it was just saved to.

    A figure past the limits stages a note saying why instead. Whichever of
    the two a save stages, the other one, left by an earlier save to the same
    file, no longer describes it and is removed.
    """
    try:
        relative = os.path.relpath(os.path.abspath(os.fsdecode(os.fspath(target))))
        if relative.startswith("..") or os.path.isabs(relative):
            return
        fmt = str(options.get("format") or os.path.splitext(relative)[1][1:]).lower()
        if fmt not in _RASTER_FORMATS:
            return
        staging = os.path.join(*VECTOR_TWIN_STAGING)
        staged = os.path.join(staging, vector_twin_staged_name(relative))
        note = staged + VECTOR_TWIN_OMITTED_SUFFIX
        omission = vector_twin_omission(fig)
        os.makedirs(staging, exist_ok=True)
        try:
            os.unlink(staged if omission is not None else note)
        except OSError:
            pass
        if omission is not None:
            with _real_open(note, "w", encoding="utf-8") as handle:
                handle.write(_json.dumps(omission))
            return
        import inspect

        inspect.unwrap(type(fig).savefig)(
            fig,
            staged,
            format="pdf",
            **{name: options[name] for name in _TWIN_OPTIONS if name in options},
        )
    except Exception:  # noqa: BLE001 - a missing copy never fails the save
        pass


#: H-90: a figure a Cell saves as a PDF also gets a small PNG of what its page
#: shows, staged where the after-Cell capture freezes it beside the PDF's
#: version as the card's thumbnail (`server/artifacts.py`,
#: `attach_page_preview`; same folder and name rule, pinned equal by a test).
PAGE_PREVIEW_STAGING = (".openai4s", "figure-previews")
#: The preview's longest side, in pixels (a card is about 240 px wide).
PAGE_PREVIEW_EDGE = 480


def page_preview_staged_name(relative: str) -> str:
    """The flat staging name of ``relative``'s page preview."""
    stem = os.path.splitext(str(relative).replace(os.sep, "/"))[0]
    return stem.replace("/", "__") + ".png"


def stage_page_preview(fig: Any, target: Any, options: dict) -> None:
    """Stage a small PNG of ``fig`` for the PDF file it was just saved to."""
    try:
        relative = os.path.relpath(os.path.abspath(os.fsdecode(os.fspath(target))))
        if relative.startswith("..") or os.path.isabs(relative):
            return
        fmt = str(options.get("format") or os.path.splitext(relative)[1][1:]).lower()
        if fmt != "pdf":
            return
        width, height = fig.get_size_inches()
        dpi = max(10.0, min(100.0, PAGE_PREVIEW_EDGE / max(width, height, 0.1)))
        staging = os.path.join(*PAGE_PREVIEW_STAGING)
        os.makedirs(staging, exist_ok=True)
        import inspect

        inspect.unwrap(type(fig).savefig)(
            fig,
            os.path.join(staging, page_preview_staged_name(relative)),
            format="png",
            dpi=dpi,
            **{name: options[name] for name in _TWIN_OPTIONS if name in options},
        )
    except Exception:  # noqa: BLE001 - a missing preview never fails the save
        pass


def _mark_figure_saves(figure: type) -> None:
    """Have each Figure know whether it is on disk as it now looks.

    The gateway saves every figure a Cell leaves open unless the Cell already
    saved it to a file and has not changed it since (`server/artifacts.py`,
    `_capture_snippet`). `Figure.stale` cannot answer that: matplotlib 3.11
    leaves it True after any `fig.savefig`, so every saved figure was stored a
    second time. Saving to a path sets `_openai4s_saved`; a later change clears
    it through the figure's stale callback. Drawing, or saving again, raises
    that same callback without changing what the figure shows, so both put
    back the mark they found. Done at import, like the lineage wrapper, so the
    Cell that imports, plots and saves in one go is covered.
    """
    save, draw = getattr(figure, "savefig", None), getattr(figure, "draw", None)
    if save is None or draw is None or getattr(save, "_openai4s_marks", False):
        return

    def mark(fig: Any, saved: bool) -> None:
        fig._openai4s_saved = saved
        if not saved or getattr(fig.stale_callback, "_openai4s_marks", False):
            return
        previous = fig.stale_callback

        def changed(artist: Any, stale: bool) -> None:
            if stale:
                artist._openai4s_saved = False
            if previous is not None:
                previous(artist, stale)

        changed._openai4s_marks = True  # type: ignore[attr-defined]
        fig.stale_callback = changed

    @functools.wraps(save)
    def savefig(self: Any, *args: Any, **kwargs: Any) -> Any:
        was_saved = getattr(self, "_openai4s_saved", False)
        result = save(self, *args, **kwargs)
        target = args[0] if args else kwargs.get("fname")
        # A buffer (an inline display) is not a file the Cell delivered.
        to_file = isinstance(target, (str, bytes)) or hasattr(target, "__fspath__")
        if to_file:
            # H-24: remembered by content. Before `mark`: the render changes
            # the dpi for a moment, which raises the stale callback.
            remember_saved_figure(figure_digest(self), target)
            stage_vector_twin(self, target, kwargs)
            stage_page_preview(self, target, kwargs)
        try:
            mark(self, to_file or was_saved)
            if to_file:
                # G-99: the after-cell figure check names the file it judged.
                self._openai4s_saved_path = os.fsdecode(os.fspath(target))
        except Exception:  # noqa: BLE001 - a mark must never fail a save
            pass
        return result

    @functools.wraps(draw)
    def redraw(self: Any, *args: Any, **kwargs: Any) -> Any:
        was_saved = getattr(self, "_openai4s_saved", False)
        try:
            return draw(self, *args, **kwargs)
        finally:
            if was_saved:
                self._openai4s_saved = True

    savefig._openai4s_marks = True  # type: ignore[attr-defined]
    try:
        figure.savefig = savefig  # type: ignore[attr-defined]
        figure.draw = redraw  # type: ignore[attr-defined]
    except (AttributeError, TypeError):
        pass


#: matplotlib's state-machine interface, which this module never imports. As
#: it first loads, the figure-style Skill's defaults are applied
#: (`_apply_figure_defaults`), so a figure is drawn with them whether or not
#: the Skill was loaded.
_MATPLOTLIB_PYPLOT = "matplotlib.pyplot"
#: The name the G-99 after-cell check (`server/artifacts.py`) caches the
#: bundled figure-style Skill's kernel module under: one copy per kernel,
#: whichever of the two loads it first.
_FIGURE_STYLE_MODULE = "_openai4s_figure_check"


def _figure_style_module() -> Any:
    """The bundled figure-style Skill's kernel module, or None without one.

    Found where the G-99 check looks: ``skills/figure-style/kernel.py`` next
    to the ``openai4s`` package.
    """

    loaded = sys.modules.get(_FIGURE_STYLE_MODULE)
    if loaded is not None:
        return loaded
    import importlib.util

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    path = os.path.join(root, "skills", "figure-style", "kernel.py")
    if not os.path.isfile(path):
        return None
    spec = importlib.util.spec_from_file_location(_FIGURE_STYLE_MODULE, path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    sys.modules[_FIGURE_STYLE_MODULE] = module
    return module


#: What ``apply_figure_style()`` sets that pyplot does not load with. Its left
#: title: ``ax.set_title`` places a title by ``axes.titlelocation`` but
#: ``ax.get_title()`` reads the centre one whatever it says, so code reading a
#: title back got "" -- ``ax.set_title(ax.get_title())`` erased the title. A
#: Cell that calls ``apply_figure_style()`` itself still gets it.
_NOT_FIGURE_DEFAULTS = frozenset({"axes.titlelocation"})


def _apply_figure_defaults() -> None:
    """``apply_figure_style()`` with its defaults, as pyplot first loads.

    Publication font sizes, outward ticks, frameless legends, 300-dpi
    ``savefig`` with a tight box and, where one is installed, a CJK fallback
    family; titles stay where matplotlib puts them (``_NOT_FIGURE_DEFAULTS``).
    A key the loaded ``matplotlibrc`` names (one in the working directory,
    say), or a value already moved off matplotlib's default before this (a
    style, an ``rcParams`` assignment), keeps its value; one set afterwards
    wins by coming later.
    """

    module = _figure_style_module()
    apply = getattr(module, "apply_figure_style", None)
    if not callable(apply):
        return
    import matplotlib as mpl

    # The stored values, read without `RcParams.__getitem__`'s deprecation
    # warnings for retired keys.
    before = dict.copy(mpl.rcParams)
    defaults = dict.copy(mpl.rcParamsDefault)
    chosen = _matplotlibrc_keys(mpl)
    apply()
    after = dict.copy(mpl.rcParams)
    for key, value in before.items():
        if after.get(key) == value or key not in defaults:
            continue
        if key in chosen or value != defaults[key] or key in _NOT_FIGURE_DEFAULTS:
            mpl.rcParams[key] = value


def _matplotlibrc_keys(mpl: Any) -> set[str]:
    """The keys the ``matplotlibrc`` matplotlib loaded names, if not its own.

    Even one set to matplotlib's default value (``axes.spines.top: True``)
    was chosen, and an rcParams comparison cannot tell it from an unset one.
    """

    import warnings

    try:
        used = os.path.abspath(mpl.matplotlib_fname())
        bundled = os.path.abspath(os.path.join(mpl.get_data_path(), "matplotlibrc"))
        if used == bundled:
            return set()
        with warnings.catch_warnings():
            # Already parsed, and warned about, when matplotlib imported.
            warnings.simplefilter("ignore")
            listed = mpl.rc_params_from_file(
                used, fail_on_error=False, use_default_template=False
            )
        return {str(key) for key in dict.keys(listed)}
    except Exception:  # noqa: BLE001 - then only values off the default count
        return set()


class _WrapAfterExecLoader:
    """Runs one module's real loader, then wraps its writers.

    Only the object the import system calls is replaced. The module gets its
    real loader back *before* its body runs, so nothing that later reads
    `__loader__` or `__spec__.loader` -- resources, `inspect`, a reload --
    ever meets this shim.
    """

    def __init__(self, loader: Any) -> None:
        self._loader = loader

    def create_module(self, spec: Any) -> Any:
        create = getattr(self._loader, "create_module", None)
        return create(spec) if create is not None else None

    def exec_module(self, module: Any) -> None:
        module.__loader__ = self._loader
        spec = getattr(module, "__spec__", None)
        if spec is not None and spec.loader is self:
            spec.loader = self._loader
        self._loader.exec_module(module)
        try:
            if getattr(module, "__name__", None) == _MATPLOTLIB_PYPLOT:
                _apply_figure_defaults()
            else:
                _wrap_matplotlib_figure(module)
        except Exception:  # noqa: BLE001 - provenance must never break an import
            pass

    def __getattr__(self, name: str) -> Any:
        return getattr(self._loader, name)


class _MatplotlibFigureImportHook:
    """A `sys.meta_path` entry that wraps `Figure.savefig` as it is imported.

    Wrapping between Cells instead would miss the commonest plotting Cell there
    is: import, plot and save in one go. The hook resolves the spec through the
    finders behind it, exactly as the import system would, and only swaps the
    loader, so a module it cannot wrap still imports normally -- untracked,
    which is the safe direction for provenance. `matplotlib.pyplot` passes
    through it for the same reason: its figure-style defaults are in place
    before the Cell that imports it draws anything.
    """

    _openai4s_provenance_hook = True

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> Any:
        if fullname not in (_MATPLOTLIB_FIGURE, _MATPLOTLIB_PYPLOT):
            return None
        finders = list(sys.meta_path)
        start = finders.index(self) + 1 if self in finders else 0
        for finder in finders[start:]:
            if getattr(finder, "_openai4s_provenance_hook", False):
                continue
            find_spec = getattr(finder, "find_spec", None)
            if find_spec is None:
                continue
            spec = find_spec(fullname, path, target)
            if spec is None:
                continue
            if getattr(spec.loader, "exec_module", None) is None:
                return None
            spec.loader = _WrapAfterExecLoader(spec.loader)
            return spec
        return None


def _install_matplotlib_figure_hook() -> None:
    loaded = sys.modules.get(_MATPLOTLIB_FIGURE)
    if loaded is not None:
        _wrap_matplotlib_figure(loaded)
    if not any(
        getattr(finder, "_openai4s_provenance_hook", False) for finder in sys.meta_path
    ):
        sys.meta_path.insert(0, _MatplotlibFigureImportHook())


def _patch_dataframe_getitem(pd: Any) -> None:
    """DataFrame[...] / Series[...] carry the parent's tags forward."""
    for cls in (pd.DataFrame, pd.Series):
        orig = cls.__getitem__
        if getattr(orig, "_openai4s_wrapped", False):
            continue

        @functools.wraps(orig)
        def wrapper(self: Any, key: Any, _orig=orig) -> Any:
            res = _orig(self, key)
            if not _off():
                tags = get_tags(self)
                if tags:
                    res = _tag_read(res, tags)
            return res

        wrapper._openai4s_wrapped = True  # type: ignore[attr-defined]
        try:
            cls.__getitem__ = wrapper  # type: ignore[assignment]
        except (AttributeError, TypeError):
            pass


#: Immutable atoms CPython shares by identity -- None, the bools, small ints,
#: one-character strings. A side-table tag on one is not this call's input:
#: `json.loads("false")` from a tracked file would otherwise attribute that file
#: to every `as_index=False` grouping. A `_TaggedStr` is a subclass and counts.
_SHARED_ATOM_TYPES = (type(None), bool, int, float, complex, str, bytes)


def _prov_wrap_grouped_result(fn: Callable, *, is_groupby: bool = False) -> Callable:
    """Forward native pandas behavior, then retain only known operand tags."""

    @functools.wraps(fn)
    def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        result = fn(self, *args, **kwargs)
        if _off():
            return result
        try:
            operands = [
                value
                for value in (*args, *kwargs.values())
                if type(value) not in _SHARED_ATOM_TYPES
            ]
            tags = merge_tags(self, result, *operands)
            if tags:
                set_tags(result, tags)
            if is_groupby:
                _patch_groupby_methods(type(result))
        except Exception:  # noqa: BLE001 - tracing must never interrupt pandas
            pass
        return result

    wrapper._openai4s_wrapped = True  # type: ignore[attr-defined]
    return wrapper


def _patch_grouped_method(cls: type, name: str, *, is_groupby: bool = False) -> None:
    original = getattr(cls, name, None)
    if original is None or getattr(original, "_openai4s_wrapped", False):
        return
    try:
        setattr(cls, name, _prov_wrap_grouped_result(original, is_groupby=is_groupby))
    except (AttributeError, TypeError):
        pass


def _patch_groupby_methods(cls: type) -> None:
    # The public groupby/selection calls supply their real runtime types. Avoid
    # importing pandas internals or requiring the newer api.typing namespace.
    _patch_grouped_method(cls, "__getitem__", is_groupby=True)
    for name in ("agg", "aggregate", "count", "size", "sum", "mean", "min", "max"):
        _patch_grouped_method(cls, name)


def _patch_pandas_groupby(pd: Any) -> None:
    for cls in (pd.DataFrame, pd.Series):
        _patch_grouped_method(cls, "groupby", is_groupby=True)


def uninstall() -> None:
    """Restore builtins (best-effort; used by tests)."""
    global _installed
    builtins.open = _real_open  # type: ignore[assignment]
    _json.loads = _real_json_loads  # type: ignore[assignment]
    sys.meta_path[:] = [
        finder
        for finder in sys.meta_path
        if not getattr(finder, "_openai4s_provenance_hook", False)
    ]
    _execution_root[0] = None
    _installed = False
