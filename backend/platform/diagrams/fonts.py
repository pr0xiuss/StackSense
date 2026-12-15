"""Trusted bundled-font metrics and glyph paths; no user fonts or shaping."""

from __future__ import annotations

import hashlib
import os
import threading
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from typing import Any, Literal

from fontTools.pens.basePen import BasePen  # type: ignore[import-untyped]
from fontTools.ttLib import TTFont  # type: ignore[import-untyped]

from backend.platform.diagrams.contracts import (
    ClosedRecord,
    Glyph,
    GlyphPlacement,
    H,
    Id,
    N,
    PathCommand,
    Point,
)
from backend.platform.diagrams.model import canonical_bytes, visual_id

ASSETS = Path(__file__).parent / "assets" / "fonts"


class FontFile(ClosedRecord):
    name: Literal["DejaVuSans.ttf", "DejaVuSans-Bold.ttf"]
    sha256: H
    size_bytes: N


class FontManifest(ClosedRecord):
    profile: Literal["dejavu_paths_2_37_v1"]
    family: Literal["DejaVu Sans"]
    release: Literal["2.37"]
    files: tuple[FontFile, FontFile]
    source_url: Literal[
        "https://github.com/dejavu-fonts/dejavu-fonts/releases/download/version_2_37/dejavu-fonts-ttf-2.37.tar.bz2"
    ]
    license_sha256: H
    tool: Literal["fonttools"]
    tool_version: Literal["4.68.0"]


@dataclass(frozen=True, slots=True)
class PreparedText:
    original_text: str
    display_text: str
    escaped: bool
    clipped: bool
    width: int
    glyphs: tuple[Glyph, ...]
    placements: tuple[GlyphPlacement, ...]


def _scaled(value: int | float, size: int, units: int) -> int:
    if (
        type(value) is int
        and type(size) is int
        and type(units) is int
        and units > 0
        and size >= 0
    ):
        q, r = divmod(abs(value) * size, units)
        two_r = r * 2
        if two_r > units or (two_r == units and (q & 1)):
            q += 1
        return -q if value < 0 else q
    return int(
        (Decimal(str(value)) * size / units).quantize(
            Decimal(1), rounding=ROUND_HALF_EVEN
        )
    )


class _OutlinePen(BasePen):  # type: ignore[misc]
    """fontTools handles composite and multi-control-point TrueType contours."""

    def __init__(self, glyph_set: Any, size: int, units: int) -> None:
        super().__init__(glyph_set)
        self.commands: list[PathCommand] = []
        self.size, self.units = size, units

    def _emit(
        self, command: Literal["M", "L", "Q", "C", "Z"], points: tuple[Any, ...]
    ) -> None:
        operands = tuple(
            c
            for p in points
            for c in (
                _scaled(p[0], self.size, self.units),
                -_scaled(p[1], self.size, self.units),
            )
        )
        self.commands.append(PathCommand(command=command, operands=operands))

    def _moveTo(self, p: Any) -> None:
        self._emit("M", (p,))

    def _lineTo(self, p: Any) -> None:
        self._emit("L", (p,))

    def _qCurveToOne(self, p1: Any, p2: Any) -> None:
        self._emit("Q", (p1, p2))

    def _curveToOne(self, p1: Any, p2: Any, p3: Any) -> None:
        self._emit("C", (p1, p2, p3))

    def _closePath(self) -> None:
        self._emit("Z", ())

    def _endPath(self) -> None:
        raise ValueError("diagram_font_open_contour")


_GLYPH_CACHE_MAX = 512
_PREPARED_CACHE_MAX = 2048
_BUNDLE_LOCK = threading.RLock()


@dataclass(slots=True)
class _FontBundle:
    manifest: FontManifest
    notice: str
    hashes: dict[str, str]
    fonts: dict[str, Any]
    cmaps: dict[str, dict[int, str]]
    hmtx: dict[str, Any]
    units: dict[str, int]
    glyph_sets: dict[str, Any]
    stats: dict[str, tuple[int, int]]
    lock: threading.RLock = field(default_factory=threading.RLock)
    glyph_cache: OrderedDict[tuple[str, int, str], Glyph] = field(
        default_factory=OrderedDict
    )
    prepared_cache: OrderedDict[tuple[str, int, int, str], PreparedText] = field(
        default_factory=OrderedDict
    )


_SHARED_BUNDLES: dict[tuple[int, Path, str], _FontBundle] = {}


def _file_stat_key(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (int(st.st_size), int(st.st_mtime_ns))


def _load_font_bundle() -> _FontBundle:
    assets_dir = ASSETS.resolve()
    manifest_path = ASSETS / "font-manifest.json"
    manifest_bytes = manifest_path.read_bytes()
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    bundle_key = (os.getpid(), assets_dir, manifest_sha)
    with _BUNDLE_LOCK:
        cached = _SHARED_BUNDLES.get(bundle_key)
        if cached is not None:
            notice_path = ASSETS / "LICENSE.dejavu.txt"
            if _file_stat_key(notice_path) == cached.stats.get(
                "LICENSE.dejavu.txt"
            ) and all(
                _file_stat_key(ASSETS / entry.name) == cached.stats.get(entry.name)
                for entry in cached.manifest.files
            ):
                return cached

    manifest = FontManifest.from_bytes(manifest_bytes, max_bytes=8192)
    if tuple(f.name for f in manifest.files) != (
        "DejaVuSans-Bold.ttf",
        "DejaVuSans.ttf",
    ):
        raise ValueError("diagram_font_manifest_invalid")
    notice_path = ASSETS / "LICENSE.dejavu.txt"
    notice = notice_path.read_text(encoding="utf-8")
    if hashlib.sha256(notice.encode()).hexdigest() != manifest.license_sha256:
        raise ValueError("diagram_font_notice_integrity")
    stats: dict[str, tuple[int, int]] = {
        "LICENSE.dejavu.txt": _file_stat_key(notice_path)
    }
    loaded_fonts: dict[str, Any] = {}
    hashes: dict[str, str] = {}
    cmaps: dict[str, dict[int, str]] = {}
    hmtx: dict[str, Any] = {}
    units: dict[str, int] = {}
    glyph_sets: dict[str, Any] = {}
    try:
        for entry in manifest.files:
            path = ASSETS / entry.name
            stats[entry.name] = _file_stat_key(path)
            content = path.read_bytes()
            if (
                len(content) != entry.size_bytes
                or hashlib.sha256(content).hexdigest() != entry.sha256
            ):
                raise ValueError("diagram_font_integrity")
            font = TTFont(
                BytesIO(content), lazy=False, recalcBBoxes=False, recalcTimestamp=False
            )
            if font["name"].getDebugName(5) != "Version 2.37":
                font.close()
                raise ValueError("diagram_font_version")
            style = "bold" if "Bold" in entry.name else "regular"
            loaded_fonts[style], hashes[style] = font, entry.sha256
            cmap = font.getBestCmap()
            if any(ord(c) not in cmap for c in "[U+0123456789ABCDEF] "):
                raise ValueError("diagram_font_escape_glyph_unavailable")
            cmaps[style] = cmap
            hmtx[style] = font["hmtx"].metrics
            units[style] = font["head"].unitsPerEm
            glyph_sets[style] = font.getGlyphSet()
    except Exception:
        for font in loaded_fonts.values():
            font.close()
        raise

    bundle = _FontBundle(
        manifest=manifest,
        notice=notice,
        hashes=hashes,
        fonts=loaded_fonts,
        cmaps=cmaps,
        hmtx=hmtx,
        units=units,
        glyph_sets=glyph_sets,
        stats=stats,
    )
    with _BUNDLE_LOCK:
        if len(_SHARED_BUNDLES) >= 8:
            _SHARED_BUNDLES.clear()
        existing = _SHARED_BUNDLES.get(bundle_key)
        if existing is not None:
            for font in loaded_fonts.values():
                font.close()
            return existing
        _SHARED_BUNDLES[bundle_key] = bundle
    return bundle


class DiagramFonts:
    def __init__(self) -> None:
        if version("fonttools") != "4.68.0":
            raise ValueError("diagram_runtime_unavailable")
        bundle = _load_font_bundle()
        self._bundle = bundle
        self.manifest = bundle.manifest
        self.notice = bundle.notice
        self._fonts: dict[str, Any] = dict(bundle.fonts)
        self._hashes: dict[str, str] = dict(bundle.hashes)

    def close(self) -> None:
        self._fonts.clear()

    def prepare(
        self,
        text: str,
        *,
        bold: bool = False,
        max_width: int = 240000,
        font_size: int | None = None,
    ) -> PreparedText:
        if not 1 <= max_width <= 240000:
            raise ValueError("diagram_limit_exceeded")
        text.encode("utf-8", "strict")
        if len(text.encode()) > 4096:
            raise ValueError("diagram_limit_exceeded")
        style: Literal["regular", "bold"] = "bold" if bold else "regular"
        size = font_size if font_size is not None else (12000 if bold else 14000)
        if not 8000 <= size <= 24000:
            raise ValueError("diagram_limit_exceeded")
        # Trigger KeyError if fonts were closed cleanly via close().
        _ = self._fonts[style]
        bundle = self._bundle
        cache_key = (style, size, max_width, text)
        with bundle.lock:
            cached = bundle.prepared_cache.get(cache_key)
            if cached is not None:
                bundle.prepared_cache.move_to_end(cache_key)
                return cached
        cmap = bundle.cmaps[style]
        hmtx = bundle.hmtx[style]
        units = bundle.units[style]
        parts: list[str] = []
        escaped = False
        for c in text:
            n = ord(c)
            supported = 0x20 <= n <= 0x7E or 0xA0 <= n <= 0x24F or 0x370 <= n <= 0x52F
            if supported and c != "\\" and not unicodedata.combining(c) and n in cmap:
                parts.append(c)
            else:
                parts.append(f"[U+{n:04X}]" if n <= 0xFFFF else f"[U+{n:06X}]")
                escaped = True
        display = "".join(parts)
        clipped = len(display) > 96
        if clipped:
            display = display[:95] + ("…" if 0x2026 in cmap else ".")

        def prefix_widths(value: str) -> list[int]:
            widths = [0]
            acc = 0
            for ch in value:
                acc += int(hmtx[cmap[ord(ch)]][0])
                widths.append(acc)
            return widths

        lines: list[str] = []
        rest = display
        ellipsis = "…" if 0x2026 in cmap else "."
        ellipsis_units = int(hmtx[cmap[ord(ellipsis)]][0])
        for line_number in range(2):
            if not rest:
                break
            punits = prefix_widths(rest)
            end = 0
            n_rest = len(rest)
            while end < n_rest and _scaled(punits[end + 1], size, units) <= max_width:
                end += 1
            if end == n_rest:
                lines.append(rest)
                rest = ""
                break
            if line_number == 0:
                space = rest.rfind(" ", 0, end + 1)
                cut = space if space > 0 else end
                lines.append(rest[:cut])
                rest = rest[cut:].lstrip(" ")
            else:
                clipped = True
                while (
                    end > 0
                    and _scaled(punits[end] + ellipsis_units, size, units) > max_width
                ):
                    end -= 1
                lines.append(rest[:end] + ellipsis)
        display = "\n".join(lines)
        if len(display) > 96:
            display = display[:95] + ellipsis
            clipped = True

        glyph_set = bundle.glyph_sets[style]
        font = bundle.fonts[style]
        style_hash = self._hashes[style]
        glyphs: dict[Id, Glyph] = {}
        placements: list[GlyphPlacement] = []
        advance_units = 0
        line = 0
        widest = 0
        for c in display:
            if c == "\n":
                widest = max(widest, _scaled(advance_units, size, units))
                advance_units = 0
                line += 1
                continue
            name = cmap[ord(c)]
            gkey = (style, size, name)
            with bundle.lock:
                glyph = bundle.glyph_cache.get(gkey)
                if glyph is not None:
                    bundle.glyph_cache.move_to_end(gkey)
            if glyph is None:
                with bundle.lock:
                    glyph = bundle.glyph_cache.get(gkey)
                    if glyph is None:
                        glyph_id = visual_id(
                            "glyph",
                            (style_hash, style, font.getGlyphID(name), size),
                        )
                        pen = _OutlinePen(glyph_set, size, units)
                        glyph_set[name].draw(pen)
                        glyph = Glyph(
                            id=glyph_id, font=style, commands=tuple(pen.commands)
                        )
                        bundle.glyph_cache[gkey] = glyph
                        if len(bundle.glyph_cache) > _GLYPH_CACHE_MAX:
                            bundle.glyph_cache.popitem(last=False)
            glyphs[glyph.id] = glyph
            placements.append(
                GlyphPlacement(
                    glyph_id=glyph.id,
                    origin=Point(x=_scaled(advance_units, size, units), y=line * 18000),
                )
            )
            advance_units += int(hmtx[name][0])
        prepared = PreparedText(
            text,
            display,
            escaped,
            clipped,
            max(widest, _scaled(advance_units, size, units)),
            tuple(glyphs[k] for k in sorted(glyphs)),
            tuple(placements),
        )
        with bundle.lock:
            bundle.prepared_cache[cache_key] = prepared
            bundle.prepared_cache.move_to_end(cache_key)
            if len(bundle.prepared_cache) > _PREPARED_CACHE_MAX:
                bundle.prepared_cache.popitem(last=False)
        return prepared

    def manifest_digest(self) -> str:
        return hashlib.sha256(canonical_bytes(self.manifest)).hexdigest()
