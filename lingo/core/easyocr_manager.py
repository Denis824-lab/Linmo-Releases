"""Process-wide, asynchronous EasyOCR reader lifecycle management."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable

from lingo.core.logging import get_logger

logger = get_logger("core.easyocr_manager")


@dataclass(frozen=True)
class EasyOcrState:
    status: str
    detail: str = ""


@dataclass
class _ReaderSlot:
    event: threading.Event = field(default_factory=threading.Event)
    reader: object | None = None
    error: str = ""
    loading: bool = False


class EasyOcrManager:
    """Cache readers by compatible language group for the whole process.

    EasyOCR/PyTorch reader construction is expensive and may download model
    weights.  A slot therefore has exactly one initializer; every consumer
    waits for that initializer and then shares its reader.  ``readtext`` is
    serialized because EasyOCR's PyTorch reader is not safe for concurrent
    inference from arbitrary Qt worker threads.
    """

    _DEFAULT_SOURCE = "auto"

    def __init__(self) -> None:
        self._slots: dict[tuple[str, ...], _ReaderSlot] = {}
        self._lock = threading.RLock()
        self._read_lock = threading.Lock()

    @staticmethod
    def language_set(source_lang: str) -> tuple[str, ...]:
        code = (source_lang or "auto").strip().lower()
        aliases = {"zh": "ch_sim", "zh-cn": "ch_sim", "zh-tw": "ch_tra", "iw": "he"}
        # English/Russian is the default Auto reader and is warmed on startup.
        if code in {"auto", "en", "ru"}:
            return ("en", "ru")
        return tuple(dict.fromkeys((aliases.get(code, code), "en")))

    def _slot_for(self, source_lang: str) -> tuple[tuple[str, ...], _ReaderSlot]:
        key = self.language_set(source_lang)
        with self._lock:
            return key, self._slots.setdefault(key, _ReaderSlot())

    def state(self, source_lang: str = _DEFAULT_SOURCE) -> EasyOcrState:
        _key, slot = self._slot_for(source_lang)
        with self._lock:
            if slot.reader is not None:
                return EasyOcrState("ready")
            if slot.loading:
                return EasyOcrState("loading")
            if slot.error:
                return EasyOcrState("failed", slot.error)
            return EasyOcrState("idle")

    def warm_up_async(
        self,
        source_lang: str = _DEFAULT_SOURCE,
        status_callback: Callable[[EasyOcrState], None] | None = None,
    ) -> bool:
        """Start one non-blocking initialization, returning whether it started."""
        key, slot = self._slot_for(source_lang)
        with self._lock:
            if slot.reader is not None or slot.loading:
                return False
            # Failed slots can be retried only by explicitly requesting a new
            # warm-up, never by every OCR click.
            slot.error = ""
            slot.event.clear()
            slot.loading = True
        thread = threading.Thread(
            target=self._initialize_slot,
            args=(key, slot, status_callback),
            name=f"Lingo-EasyOCR-{'-'.join(key)}",
            daemon=True,
        )
        thread.start()
        return True

    def _initialize_slot(
        self,
        key: tuple[str, ...],
        slot: _ReaderSlot,
        status_callback: Callable[[EasyOcrState], None] | None,
    ) -> None:
        try:
            import easyocr  # type: ignore

            reader = easyocr.Reader(list(key), gpu=False, verbose=False)
            with self._lock:
                slot.reader = reader
                slot.error = ""
        except Exception as exc:
            detail = str(exc) or exc.__class__.__name__
            logger.exception("EasyOCR initialization failed for %s", key)
            with self._lock:
                slot.error = detail
        finally:
            with self._lock:
                slot.loading = False
                slot.event.set()
                state = EasyOcrState("ready") if slot.reader is not None else EasyOcrState("failed", slot.error)
            if status_callback:
                status_callback(state)

    def reader_for_worker(
        self,
        source_lang: str = _DEFAULT_SOURCE,
        status_callback: Callable[[str], None] | None = None,
    ) -> object:
        """Return the cached reader, waiting for its single initialization."""
        key, slot = self._slot_for(source_lang)
        with self._lock:
            should_start = slot.reader is None and not slot.loading
        if should_start:
            if status_callback:
                status_callback("Preparing EasyOCR language module…")
            self.warm_up_async(source_lang)
        if status_callback and self.state(source_lang).status == "loading":
            status_callback("Loading EasyOCR model…")
        slot.event.wait()
        with self._lock:
            if slot.reader is not None:
                return slot.reader
            detail = slot.error or "unknown initialization error"
        raise RuntimeError(f"EasyOCR initialization failed for {key}: {detail}")

    def ready_reader(self, source_lang: str = _DEFAULT_SOURCE) -> object | None:
        """Return an already initialized reader without starting or waiting.

        QRunnable callers use this method so worker code can never trigger
        EasyOCR construction or a model download.
        """
        _key, slot = self._slot_for(source_lang)
        with self._lock:
            return slot.reader

    def readtext(self, reader: object, image, **kwargs):
        """Run a supplied, already-ready reader without concurrent access."""
        with self._read_lock:
            return reader.readtext(image, **kwargs)


EASYOCR_MANAGER = EasyOcrManager()


def warm_up_easyocr() -> None:
    """Compatibility hook used by startup callers."""
    EASYOCR_MANAGER.warm_up_async()
