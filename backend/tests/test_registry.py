import importlib.util
from pathlib import Path

import pytest

from plainconvert.config import _keys
from plainconvert.registry import BY_ID, CONVERTERS, OptionError, extension

image, video, split = BY_ID["image"], BY_ID["video"], BY_ID["pdf-split"]


def test_declarations_are_consistent():
    assert len(BY_ID) == len(CONVERTERS)
    for c in CONVERTERS:
        keys = {o.key for o in c.options}
        assert len(keys) == len(c.options)
        module, _, function = c.run.partition(":")
        spec = importlib.util.find_spec(f"plainconvert.converters.{module}")
        assert f"def {function}(ctx" in Path(spec.origin).read_text()
        for o in c.options:
            assert (o.outputs or set()) <= set(c.outputs), (c.id, o.key)
            assert (o.inputs or set()) <= set(c.inputs), (c.id, o.key)
            assert o.show_if is None or o.show_if[0] in keys
            if o.default is not None and o.type != "bool":
                assert o.parse(o.default) == o.default


def test_extension():
    assert extension("a.b.JPEG") == "jpg"
    assert extension("Photo.HEIF") == "heic"
    for bad in ("noext", "x.", "x.p/g", "x.../../etc", "x.verylongext"):
        assert extension(bad) == ""


def test_options():
    ok = image.validate(["png"], "jpg", {"quality": "70", "width": None, "strip": "false"})
    assert (ok["quality"], ok["width"], ok["strip"]) == (70, None, False)
    assert video.validate(["mp4"], "mp4", {"start": "1:30", "end": "0:02:00.5"})["end"] == 120.5
    # Does not apply to PNG, so it is ignored rather than refused.
    assert image.validate(["png"], "png", {"quality": 5})["quality"] == 82
    for conv, exts, out, opts in (
        (image, ["png"], "jpg", {"quality": 101}), (image, ["png"], "jpg", {"quality": "nan"}),
        (image, ["png"], "jpg", {"quality": 1.5}), (image, ["png"], "jpg", {"quality": True}),
        (image, ["png"], "jpg", {"quality": [1]}), (image, ["png"], "jpg", {"quality": "inf"}),
        (image, ["png"], "jpg", {"background": "red;"}), (image, ["png"], "jpg", {"nope": 1}),
        (image, ["png"], "jpg", {"resize": "x"}), (image, ["png"], "exe", {}),
        (image, ["pdf"], "jpg", {}), (video, ["mp4"], "mp4", {"start": "-1"}),
        (split, ["pdf"], "pdf", {"ranges": "1;rm"}), (BY_ID["pdf-merge"], ["pdf"], "pdf", {}),
        (BY_ID["document"], ["docx"], "docx", {}),
    ):  # fmt: skip
        with pytest.raises(OptionError):
            conv.validate(exts, out, opts)


def test_api_keys(monkeypatch):
    monkeypatch.setenv("API_KEYS", "a:" + "x" * 24)
    assert _keys() == {"a": "x" * 24}
    for bad in ("a:short", "x" * 30, f"a:{'x' * 24},a:{'y' * 24}"):
        monkeypatch.setenv("API_KEYS", bad)
        with pytest.raises(ValueError):
            _keys()
