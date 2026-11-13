import pytest

from hue.core.color import (contrast_ratio, darken, from_hsl, hex_to_rgb, lighten,
                            mix, normalize_hex, relative_luminance, rgb_to_hex, to_hsl)


def test_hex_and_hsl_round_trips():
    for color in ("#123456", "#abcdef", "#ff0000", "#808080", "#000000", "#ffffff"):
        assert rgb_to_hex(*hex_to_rgb(color)) == color
        assert from_hsl(*to_hsl(color)) == color
    assert normalize_hex("ABC") == "#aabbcc"
    assert hex_to_rgb("#abc") == (170, 187, 204)
    assert rgb_to_hex(-1, 256, 128) == "#00ff80"
    for value in ("", "#ab", "#abcd", "not-hex", None):
        with pytest.raises(ValueError):
            hex_to_rgb(value)


def test_contrast_and_operations():
    assert contrast_ratio("#000", "#fff") == pytest.approx(21)
    assert contrast_ratio("#777", "#fff") == pytest.approx(4.478, abs=.001)
    assert relative_luminance("#fff") == pytest.approx(1)
    assert lighten("#000", 100) == "#ffffff"
    assert darken("#fff", 100) == "#000000"
    assert mix("#000", "#fff", .5) == "#808080"
