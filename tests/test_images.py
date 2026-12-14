"""Images: only real images are kept, big ones shrink, unused ones are pruned."""

import io
import os
import time

import pytest
from PIL import Image

from amy_common.images import ImageError, Images, names_in


def png(w: int = 40, h: int = 30, fmt: str = "PNG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (w, h), "#2a78d6").save(out, format=fmt)
    return out.getvalue()


def test_save_read_and_refuse(tmp_path):
    images = Images(tmp_path / "images")
    src = images.save(png())
    assert src.startswith("/images/") and src.endswith(".png")
    data, mime = images.read_src(src)
    assert mime == "image/png" and data.startswith(b"\x89PNG")
    assert images.save(png(fmt="JPEG")).endswith(".jpg")
    assert images.read_src("/images/../../etc/passwd") is None
    assert images.path("x.png") is None
    for bad in (b"not an image", b"<svg onload='x'/>"):
        with pytest.raises(ImageError):
            images.save(bad)


def test_big_images_shrink(tmp_path):
    images = Images(tmp_path)
    src = images.save(png(5000, 100))
    data, _ = images.read_src(src)
    assert Image.open(io.BytesIO(data)).size[0] == 2400


def test_prune_keeps_used_and_new(tmp_path):
    images = Images(tmp_path)
    used, unused, fresh = (images.save(png()) for _ in range(3))
    old = time.time() - 2 * 86400
    for src in (used, unused):
        os.utime(images.path(src.rsplit("/", 1)[1]), (old, old))
    html = f'<p><img src="{used}"></p><img src="{fresh}">'
    assert names_in(html) == {used.rsplit("/", 1)[1], fresh.rsplit("/", 1)[1]}
    assert images.prune(names_in(html) - {fresh.rsplit("/", 1)[1]}) == 1
    assert images.read_src(unused) is None and images.read_src(used) and images.read_src(fresh)
