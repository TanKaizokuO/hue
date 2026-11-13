import builtins
import random
import time

from PIL import Image
import pytest

from hue.core.extract import ExtractError, extract, seed_color
from hue.core.palette import contrast_report


def wallpaper(path, index):
    rng = random.Random(index)
    image = Image.new("RGB", (64, 64))
    solids = [(0, 0, 0), (255, 255, 255), (128, 128, 128),
              (255, 0, 0), (255, 214, 226), (0, 255, 0), (0, 0, 255)]
    if index < len(solids):
        image.paste(solids[index], (0, 0, 64, 64))
    elif index < 14:
        image.putdata([((x * 4 + index * 7) % 256, (y * 4 + index * 11) % 256,
                        ((x + y) * (index - 5)) % 256)
                       for y in range(64) for x in range(64)])
    else:
        image.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256))
                       for _ in range(64 * 64)])
    image.save(path)


@pytest.mark.parametrize("index", range(20))
@pytest.mark.parametrize("mode", ["dark", "light"])
def test_wallpapers_pass_contrast(tmp_path, index, mode):
    path = tmp_path / f"wallpaper-{index}.png"
    wallpaper(path, index)
    theme = extract(path, mode)
    assert all(check.ok for check in contrast_report(theme))
    assert theme.wallpaper == str(path.resolve())


def test_determinism_and_presets(tmp_path):
    path = tmp_path / "example.png"
    wallpaper(path, 18)
    for vibrancy in ("material", "vivid", "muted"):
        assert extract(path, vibrancy=vibrancy).to_dict() == extract(path, vibrancy=vibrancy).to_dict()
    assert seed_color(path) == seed_color(path)


def test_large_wallpaper_performance(tmp_path):
    path = tmp_path / "large.png"
    Image.new("RGB", (3840, 2160), (57, 100, 160)).save(path)
    start = time.perf_counter()
    theme = extract(path)
    assert time.perf_counter() - start < 2
    assert all(check.ok for check in contrast_report(theme))


def test_non_image(tmp_path):
    path = tmp_path / "not-image"
    path.write_text("not an image")
    with pytest.raises(ExtractError):
        extract(path)
    with pytest.raises(ExtractError):
        seed_color(path)


def test_material_dependency_missing(tmp_path, monkeypatch):
    path = tmp_path / "fallback.png"
    wallpaper(path, 10)
    original_import = builtins.__import__
    def without_material(name, *args, **kwargs):
        if name == "materialyoucolor" or name.startswith("materialyoucolor."):
            raise ImportError("materialyoucolor unavailable")
        return original_import(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", without_material)
    theme = extract(path)
    assert all(check.ok for check in contrast_report(theme))
    assert extract(path).to_dict() == theme.to_dict()
