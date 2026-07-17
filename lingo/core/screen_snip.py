"""Windows shell integration and single-instance dispatch for screen snips."""

from __future__ import annotations

import ctypes
import logging
import os
from pathlib import Path
import sys
from typing import Callable

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket


LOGGER = logging.getLogger("lingo.screen_snip")
APP_USER_MODEL_ID = "ru.lingoapp.desktop"
IPC_SERVER_NAME = "Lingo.ScreenSnip.v1"
SCREEN_SNIP_ARGUMENT = "--screen-snip"


def is_screen_snip_request(arguments: list[str] | None = None) -> bool:
    return SCREEN_SNIP_ARGUMENT in (arguments if arguments is not None else sys.argv[1:])


def enable_windows_dpi_awareness() -> None:
    """Opt into per-monitor DPI coordinates before Qt creates any windows."""
    if os.name != "nt":
        return
    try:
        # PER_MONITOR_AWARE_V2 makes the virtual desktop coordinates supplied
        # by Qt and mss consistent on mixed-DPI monitor setups.
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        LOGGER.debug("Per-monitor DPI awareness is unavailable", exc_info=True)


def set_windows_app_user_model_id() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        LOGGER.warning("Could not set the Windows AppUserModelID", exc_info=True)


def _com_method(pointer: ctypes.c_void_p, index: int, restype, *argtypes):
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    address = table[index]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(address)


def _release_com(pointer: ctypes.c_void_p | None) -> None:
    if pointer:
        _com_method(pointer, 2, ctypes.c_ulong)(pointer)


def _hr_ok(result: int) -> bool:
    return result >= 0


def _jump_list_command() -> tuple[str, str]:
    if getattr(sys, "frozen", False):
        return sys.executable, SCREEN_SNIP_ARGUMENT
    return sys.executable, f'"{Path(sys.argv[0]).resolve()}" {SCREEN_SNIP_ARGUMENT}'


def _single_object_array(item: ctypes.c_void_p):
    """Create the minimal IObjectArray required by AddUserTasks.

    Some stripped-down Windows installations do not register
    CLSID_EnumerableObjectCollection. The shell only needs the IObjectArray
    side of that object, so this tiny in-process implementation avoids making
    Jump List support depend on that optional COM registration.
    """
    query_type = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
    ref_type = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    get_count_type = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint))
    get_at_type = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))

    class VTable(ctypes.Structure):
        _fields_ = [("query_interface", query_type), ("add_ref", ref_type), ("release", ref_type), ("get_count", get_count_type), ("get_at", get_at_type)]

    class ObjectArray(ctypes.Structure):
        _fields_ = [("vtable", ctypes.POINTER(VTable)), ("references", ctypes.c_ulong)]

    object_array = ObjectArray()
    import uuid
    supported_iids = {
        uuid.UUID("00000000-0000-0000-c000-000000000046").bytes_le,
        uuid.UUID("92ca9dcd-5622-4bba-a805-5e9f541bd8c9").bytes_le,
    }

    @query_type
    def query_interface(this, _iid, output):
        if not output:
            return -2147467261  # E_POINTER
        if not _iid or ctypes.string_at(_iid, 16) not in supported_iids:
            output[0] = None
            return -2147467262  # E_NOINTERFACE
        output[0] = ctypes.cast(ctypes.pointer(object_array), ctypes.c_void_p)
        object_array.references += 1
        return 0

    @ref_type
    def add_ref(this):
        object_array.references += 1
        return object_array.references

    @ref_type
    def release(this):
        object_array.references = max(1, object_array.references - 1)
        return object_array.references

    @get_count_type
    def get_count(this, output):
        if not output:
            return -2147467261
        output[0] = 1
        return 0

    @get_at_type
    def get_at(this, index, iid, output):
        if not output:
            return -2147467261
        if index != 0:
            return -2147024809  # E_INVALIDARG
        query = _com_method(item, 0, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        return query(item, iid, output)

    callbacks = (query_interface, add_ref, release, get_count, get_at)
    vtable = VTable(*callbacks)
    object_array.vtable = ctypes.pointer(vtable)
    object_array.references = 1
    # Keep callback and vtable objects alive while the shell consumes the array.
    return object_array, vtable, callbacks


def install_windows_jump_list(title: str, description: str) -> bool:
    """Publish the one-task Jump List used by the taskbar context menu.

    The implementation intentionally uses the Windows COM interfaces directly
    so the release build does not depend on pywin32 or comtypes.
    """
    if os.name != "nt":
        return False

    ole32 = ctypes.windll.ole32
    coinit = ole32.CoInitializeEx(None, 0x2)  # COINIT_APARTMENTTHREADED
    initialized = _hr_ok(coinit)
    destination_list = ctypes.c_void_p()
    link = ctypes.c_void_p()
    removed_destinations = ctypes.c_void_p()
    try:
        # Correct IIDs/CLSIDs are constructed from canonical GUID strings to
        # avoid architecture-specific ctypes GUID definitions.
        def guid(value: str):
            import uuid
            return (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(value).bytes_le)

        CLSCTX_INPROC_SERVER = 0x1
        co_create = ole32.CoCreateInstance
        co_create.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
        co_create.restype = ctypes.c_long

        result = co_create(guid("77f10cf0-3db5-4966-b520-b7c54fd35ed6"), None, CLSCTX_INPROC_SERVER, guid("6332debf-87b5-4670-90c0-5e57b408a49e"), ctypes.byref(destination_list))
        if not _hr_ok(result):
            raise OSError(f"ICustomDestinationList creation failed: 0x{result & 0xffffffff:08X}")
        set_app_id = _com_method(destination_list, 3, ctypes.c_long, ctypes.c_wchar_p)
        if not _hr_ok(set_app_id(destination_list, APP_USER_MODEL_ID)):
            raise OSError("ICustomDestinationList.SetAppID failed")
        max_slots = ctypes.c_uint()
        begin_list = _com_method(
            destination_list,
            4,
            ctypes.c_long,
            ctypes.POINTER(ctypes.c_uint),
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )
        if not _hr_ok(begin_list(destination_list, ctypes.byref(max_slots), guid("92ca9dcd-5622-4bba-a805-5e9f541bd8c9"), ctypes.byref(removed_destinations))):
            raise OSError("ICustomDestinationList.BeginList failed")

        result = co_create(guid("00021401-0000-0000-c000-000000000046"), None, CLSCTX_INPROC_SERVER, guid("000214f9-0000-0000-c000-000000000046"), ctypes.byref(link))
        if not _hr_ok(result):
            raise OSError("IShellLink creation failed")

        executable, arguments = _jump_list_command()
        set_path = _com_method(link, 20, ctypes.c_long, ctypes.c_wchar_p)
        set_arguments = _com_method(link, 11, ctypes.c_long, ctypes.c_wchar_p)
        set_description = _com_method(link, 7, ctypes.c_long, ctypes.c_wchar_p)
        set_working_dir = _com_method(link, 9, ctypes.c_long, ctypes.c_wchar_p)
        for method, value in ((set_path, executable), (set_arguments, arguments), (set_description, description), (set_working_dir, str(Path(executable).parent))):
            if not _hr_ok(method(link, value)):
                raise OSError("Could not configure the screen snip task")

        property_store = ctypes.c_void_p()
        query_link = _com_method(link, 0, ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))
        if _hr_ok(query_link(link, guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf99"), ctypes.byref(property_store))):
            class PropertyKey(ctypes.Structure):
                _fields_ = [("fmtid", ctypes.c_byte * 16), ("pid", ctypes.c_ulong)]
            class PropVariant(ctypes.Structure):
                _fields_ = [("vt", ctypes.c_ushort), ("reserved1", ctypes.c_ushort), ("reserved2", ctypes.c_ushort), ("reserved3", ctypes.c_ushort), ("value", ctypes.c_void_p)]
            title_buffer = ctypes.create_unicode_buffer(title)
            key = PropertyKey(guid("f29f85e0-4ff9-1068-ab91-08002b27b3d9"), 2)
            value = PropVariant(31, 0, 0, 0, ctypes.cast(title_buffer, ctypes.c_void_p))  # VT_LPWSTR
            set_value = _com_method(property_store, 6, ctypes.c_long, ctypes.POINTER(PropertyKey), ctypes.POINTER(PropVariant))
            commit_store = _com_method(property_store, 7, ctypes.c_long)
            if not _hr_ok(set_value(property_store, ctypes.byref(key), ctypes.byref(value))) or not _hr_ok(commit_store(property_store)):
                _release_com(property_store)
                raise OSError("Could not set the screen snip task title")
            _release_com(property_store)

        object_array, object_array_vtable, object_array_callbacks = _single_object_array(link)
        add_tasks = _com_method(destination_list, 7, ctypes.c_long, ctypes.c_void_p)
        result = add_tasks(destination_list, ctypes.byref(object_array))
        if not _hr_ok(result):
            raise OSError(f"Could not add Jump List tasks: 0x{result & 0xffffffff:08X}")
        commit = _com_method(destination_list, 8, ctypes.c_long)
        if not _hr_ok(commit(destination_list)):
            raise OSError("Could not publish the Jump List")
        LOGGER.info("Windows Jump List installed: %s", title)
        return True
    except Exception:
        LOGGER.warning("Could not install the Windows Jump List", exc_info=True)
        return False
    finally:
        _release_com(link)
        _release_com(removed_destinations)
        _release_com(destination_list)
        if initialized:
            ole32.CoUninitialize()


def send_screen_snip_request(timeout_ms: int = 700) -> bool:
    """Ask an existing Lingo process to begin capture, without creating a UI."""
    socket = QLocalSocket()
    socket.connectToServer(IPC_SERVER_NAME)
    if not socket.waitForConnected(timeout_ms):
        return False
    socket.write(b"screen-snip\n")
    socket.flush()
    socket.waitForBytesWritten(timeout_ms)
    socket.disconnectFromServer()
    return True


class ScreenSnipCommandServer(QObject):
    """Receives Jump List capture requests for the primary application process."""

    screen_snip_requested = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._server = QLocalServer(self)
        self._server.newConnection.connect(self._consume_connections)

    def listen(self) -> bool:
        if self._server.listen(IPC_SERVER_NAME):
            return True
        # A previous crash can leave the local server name behind. Never
        # remove it while a reachable primary process is handling requests.
        if send_screen_snip_request(180):
            return False
        QLocalServer.removeServer(IPC_SERVER_NAME)
        return self._server.listen(IPC_SERVER_NAME)

    def _consume_connections(self) -> None:
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            if socket is None:
                continue
            if not socket.waitForReadyRead(250):
                socket.deleteLater()
                continue
            command = bytes(socket.readAll()).decode("utf-8", errors="ignore").strip()
            socket.disconnectFromServer()
            socket.deleteLater()
            if command == "screen-snip":
                self.screen_snip_requested.emit()
