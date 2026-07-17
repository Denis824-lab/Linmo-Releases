from __future__ import annotations

from PIL import Image
from PySide6.QtCore import QRect, QSize

from lingo.core.screen_snip import SCREEN_SNIP_ARGUMENT, is_screen_snip_request
from lingo.translator_window import crop_screen_selection


def test_screen_snip_argument_is_explicit() -> None:
    assert is_screen_snip_request([SCREEN_SNIP_ARGUMENT])
    assert is_screen_snip_request(["--other", SCREEN_SNIP_ARGUMENT])
    assert not is_screen_snip_request([])


def test_virtual_desktop_selection_maps_to_screenshot_pixels() -> None:
    image = Image.new("RGB", (300, 120), "white")
    crop = crop_screen_selection(image, QSize(150, 60), QRect(50, 10, 50, 30))

    assert crop is not None
    assert crop.size == (100, 60)


def test_invalid_virtual_desktop_selection_is_rejected() -> None:
    image = Image.new("RGB", (100, 100), "white")
    assert crop_screen_selection(image, QSize(100, 100), QRect(150, 0, 10, 10)) is None
