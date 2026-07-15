from __future__ import annotations

from PIL import Image

from lingo.translator_window import TranslatorWindow


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    def emit(self, *args) -> None:
        self.calls.append(args)


class _Status:
    def showMessage(self, *args) -> None:
        pass


class _HotkeyWindow:
    """Minimal stand-in used to exercise the Alt+Z capture hand-off."""

    def __init__(self) -> None:
        self.status = _Status()
        self.mascot_state_requested = _Recorder()
        self.screen_capture_requested = _Recorder()
        self.source_lang = type("Combo", (), {"currentData": lambda _self: "en"})()
        self.target_lang = type("Combo", (), {"currentData": lambda _self: "ru"})()
        self.usage: list[str] = []

    def showNormal(self) -> None:
        pass

    def activateWindow(self) -> None:
        pass

    def raise_(self) -> None:
        pass

    def _feature_usage_add(self, feature: str) -> None:
        self.usage.append(feature)


def test_alt_z_capture_forwards_the_original_graphic_buffer_to_visual_pipeline() -> None:
    window = _HotkeyWindow()
    capture = Image.new("RGB", (320, 180), "white")

    TranslatorWindow._on_region_captured(window, capture)

    assert window.usage == ["ocr"]
    assert len(window.screen_capture_requested.calls) == 1
    image, source, target = window.screen_capture_requested.calls[0]
    assert image is capture
    assert source == "en"
    assert target == "ru"
