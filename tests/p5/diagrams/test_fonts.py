"""Actual approved font bytes/toolchain; not ELK or physical-store proof."""

import hashlib
from decimal import ROUND_HALF_EVEN, Decimal
from importlib.metadata import version

import pytest

from backend.platform.diagrams.fonts import ASSETS, DiagramFonts, _scaled
from backend.platform.diagrams.model import canonical_bytes


@pytest.fixture
def fonts():
    value = DiagramFonts()
    try:
        yield value
    finally:
        value.close()


def test_exact_assets_and_tool_are_acquired_and_reproducible(fonts):
    assert version("fonttools") == "4.68.0"
    for file in fonts.manifest.files:
        data = (ASSETS / file.name).read_bytes()
        assert len(data) == file.size_bytes
        assert hashlib.sha256(data).hexdigest() == file.sha256
    assert "Bitstream" in fonts.notice and "Tavmjong Bah" in fonts.notice


@pytest.mark.parametrize(
    "text",
    [
        "Hello",
        "Αρχιτεκτονική",
        "Сервис",
        "é",
        "e\u0301",
        "\ufeffA\r\n",
        "数据库",
        "👩‍💻",
        "\u202ehello",
        "\\",
    ],
)
def test_metrics_and_paths_repeat_exactly_without_host_fonts(fonts, text):
    first = fonts.prepare(text)
    second = fonts.prepare(text)
    assert first == second
    assert first.original_text == text
    assert tuple(canonical_bytes(g) for g in first.glyphs) == tuple(
        canonical_bytes(g) for g in second.glyphs
    )
    assert first.width >= 0


@pytest.mark.parametrize(
    "text,marker",
    [
        ("数据库", "[U+6570]"),
        ("😀", "[U+01F600]"),
        ("\ufeff", "[U+FEFF]"),
        ("e\u0301", "[U+0301]"),
        ("\r\n", "[U+000D][U+000A]"),
    ],
)
def test_unsupported_text_is_explicit_not_dropped(fonts, text, marker):
    prepared = fonts.prepare(text)
    assert prepared.escaped
    assert marker in prepared.display_text


def test_long_and_invalid_labels(fonts):
    prepared = fonts.prepare("W" * 200)
    assert prepared.clipped and len(prepared.display_text) <= 96
    assert prepared.original_text == "W" * 200
    assert prepared.width <= 240000
    assert prepared.display_text.count("\n") <= 1
    assert max((g.origin.y for g in prepared.placements), default=0) <= 18000
    with pytest.raises(UnicodeError):
        fonts.prepare("\ud800")
    with pytest.raises(ValueError):
        fonts.prepare("x" * 4097)


def test_scaled_matches_decimal_round_half_even_exhaustively():
    for units in (2048, 1000, 2049):
        for size in (8000, 10000, 12000, 14000, 18000, 24000):
            for value in range(-512, 513):
                expected = int(
                    (Decimal(str(value)) * size / units).quantize(
                        Decimal(1), rounding=ROUND_HALF_EVEN
                    )
                )
                assert _scaled(value, size, units) == expected
    # Exact half-ties for even and odd quotients with units=2048, size=1024
    assert _scaled(1, 1024, 2048) == 0
    assert _scaled(3, 1024, 2048) == 2
    assert _scaled(-1, 1024, 2048) == 0
    assert _scaled(-3, 1024, 2048) == -2


def test_font_bundle_wrapping_and_close_isolation():
    first_fonts = DiagramFonts()
    samples = [
        ("Short", False, 240000, None),
        ("OrderService -> PaymentGatewayRepository", True, 120000, None),
        ("Alpha Beta Gamma Delta Epsilon Zeta Eta Theta", False, 140000, 14000),
        ("VeryLongUnbrokenIdentifierWithoutSpaces" * 3, False, 100000, 12000),
        ("Mixed 数据库 & e\u0301 -> 👩‍💻", True, 160000, 10000),
    ]
    baseline = [
        first_fonts.prepare(text, bold=bold, max_width=mw, font_size=fs)
        for text, bold, mw, fs in samples
    ]
    first_fonts.close()
    with pytest.raises(KeyError):
        first_fonts.prepare("Short")

    second_fonts = DiagramFonts()
    try:
        repeated = [
            second_fonts.prepare(text, bold=bold, max_width=mw, font_size=fs)
            for text, bold, mw, fs in samples
        ]
        assert repeated == baseline
    finally:
        second_fonts.close()
