r"""Read the live Windows registry exactly as it is stored.

``Registry.values()`` decodes data by its declared type, as ``winreg`` does. That loses what a tool
comparing or recording a registry needs: ``winreg`` returns random extra bytes for a ``REG_DWORD``
stored with fewer than four, drops text behind an inner NUL, and cuts value names at a NUL. The raw
reader returns the stored bytes, the stored type and the full names.

    with open_raw_key("HKLM/SOFTWARE") as key:
        for value in key.values():
            print(value.name, value.reg_type, value.data.hex())
        for subkey in key.subkeys():
            with key.open_subkey(subkey.name) as child:
                print(child.info())

It reads only, only the local machine, and only on Windows: ``fake_winreg`` stores decoded data, so it
has no raw bytes to give.
"""

import sys
from collections.abc import Callable, Iterator
from types import TracebackType

from . import _ntapi
from ._helpers import get_key_as_string, normalize_separators, resolve_key, strip_backslashes
from ._ntapi import NativeRegistry, NativeReply
from ._winreg_setup import (
    KEY_ENUMERATE_SUB_KEYS,
    KEY_QUERY_VALUE,
    KEY_WOW64_32KEY,
    KEY_WOW64_64KEY,
    hive_names_hashed_by_int,
    main_key_hashed_by_name,
)
from .exceptions import (
    RegistryError,
    RegistryHandleInvalidError,
    RegistryHKeyError,
    RegistryKeyAccessDeniedError,
    RegistryKeyError,
    RegistryKeyNotFoundError,
    RegistryNativeError,
    RegistryPlatformError,
)
from .records import KeyInfo, RawSubkey, RawValue

__all__ = ["RawKey", "open_raw_key"]

_NATIVE_HIVE_PATHS = {
    main_key_hashed_by_name["hklm"]: "\\Registry\\Machine",
    main_key_hashed_by_name["hku"]: "\\Registry\\User",
    main_key_hashed_by_name["hkcc"]: "\\Registry\\Machine\\System\\CurrentControlSet\\Hardware Profiles\\Current",
}
_CURRENT_USER = main_key_hashed_by_name["hkcu"]

#: KEY_READ also asks for rights reading does not need, and some readable keys refuse those.
_READ_ACCESS = KEY_QUERY_VALUE | KEY_ENUMERATE_SUB_KEYS | KEY_WOW64_64KEY

#: Enough for nearly every answer; a larger one is asked for again with the size Windows names.
_FIRST_BUFFER_SIZE = 4096
#: The length field of a native string is 16 bits wide.
_MAX_NAME_BYTES = 0xFFFE

_MISSING = frozenset({_ntapi.STATUS_OBJECT_NAME_NOT_FOUND, _ntapi.STATUS_OBJECT_PATH_NOT_FOUND, _ntapi.STATUS_KEY_DELETED})
_BUFFER_TOO_SHORT = frozenset({_ntapi.STATUS_BUFFER_OVERFLOW, _ntapi.STATUS_BUFFER_TOO_SMALL})


class RawKey:
    """An open registry key that lists names and data exactly as stored.

    Get one from ``open_raw_key`` or ``open_subkey`` and use it in a ``with`` block, which closes it.

    A listing is read entry by entry from the live key. Entries added or removed meanwhile can make it
    skip or repeat one, as with every registry listing.

    Attributes:
        path: The key's path with the full hive name, for messages; a name may hold a NUL.
    """

    def __init__(self, native: NativeRegistry, handle: int, *, path: str, access: int) -> None:
        self.path = path
        self._native = native
        self._handle: int | None = handle
        self._access = access

    def info(self) -> KeyInfo:
        """Return the number of subkeys and values and the last write time.

        Raises:
            RegistryKeyNotFoundError: If the key was deleted meanwhile.
            RegistryKeyAccessDeniedError: If the key was opened without the right to query it.
            RegistryHandleInvalidError: If this key is closed.
            RegistryNativeError: For any other status Windows returns.
        """
        # KEY_FULL_INFORMATION ends with the class name, which is not needed, so an answer cut off
        # inside it is complete here: the buffer always holds the header.
        buffer = bytearray(_FIRST_BUFFER_SIZE)
        status = self._native.query_key(self._open_handle(), buffer).status
        if status != _ntapi.STATUS_BUFFER_OVERFLOW:
            _raise_for_status(status, self.path)
        written, _, _, _, subkeys, _, _, values = _ntapi.KEY_FULL_HEADER.unpack_from(buffer)
        return KeyInfo(subkeys, values, written)

    def subkeys(self) -> Iterator[RawSubkey]:
        """Yield each direct subkey with its exact name and last write time.

        Raises:
            RegistryKeyNotFoundError: If the key was deleted meanwhile.
            RegistryKeyAccessDeniedError: If the key was opened without the right to list subkeys.
            RegistryHandleInvalidError: If this key is closed.
            RegistryNativeError: For any other status Windows returns.
        """
        start = _ntapi.KEY_BASIC_HEADER.size
        for answer in self._listing(self._native.enumerate_key):
            written, _, name_size = _ntapi.KEY_BASIC_HEADER.unpack_from(answer)
            yield RawSubkey(_text(answer[start : start + name_size]), written)

    def values(self) -> Iterator[RawValue]:
        """Yield each value with its exact name, its stored bytes and its stored type.

        Only the current value is held, so memory is bounded by the largest single value.

        Raises:
            RegistryKeyNotFoundError: If the key was deleted meanwhile.
            RegistryKeyAccessDeniedError: If the key was opened without the right to read values.
            RegistryHandleInvalidError: If this key is closed.
            RegistryNativeError: For any other status Windows returns.
        """
        start = _ntapi.VALUE_FULL_HEADER.size
        for answer in self._listing(self._native.enumerate_value):
            _, reg_type, data_start, data_size, name_size = _ntapi.VALUE_FULL_HEADER.unpack_from(answer)
            # Without data Windows leaves an offset that points nowhere.
            data = bytes(answer[data_start : data_start + data_size]) if data_size else b""
            yield RawValue(_text(answer[start : start + name_size]), data, reg_type)

    def open_subkey(self, name: str) -> "RawKey":
        r"""Open a subkey by the exact name ``subkeys()`` gave, or by a ``\``-separated path below this key.

        ``/`` is an ordinary character of a key name here. A registry link is opened itself instead
        of the key it points at, so a walk that opens one listed name at a time cannot loop. Only
        the last part of a path is treated so: links before it are followed.

        Args:
            name: The name or relative path.

        Returns:
            The open subkey, with the access this key was opened with.

        Raises:
            RegistryKeyNotFoundError: If the subkey does not exist.
            RegistryKeyAccessDeniedError: If the caller may not read the subkey.
            RegistryKeyError: If the name is empty or longer than 65534 bytes.
            RegistryHandleInvalidError: If this key is closed.
            RegistryNativeError: For any other status Windows returns, among them a name part too
                long for a key, and the performance keys below ``Perflib`` that Windows generates.
        """
        path = f"{self.path}\\{name}"
        parent = self._open_handle()
        reply = self._native.open_key(parent, _name_bytes(name), access=self._access, open_link=True)
        return _opened(self._native, reply, path=path, access=self._access)

    def close(self) -> None:
        """Close the key; closing it again does nothing."""
        handle, self._handle = self._handle, None
        if handle is not None:
            self._native.close(handle)

    def __enter__(self) -> "RawKey":
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None) -> None:
        self.close()

    def _open_handle(self) -> int:
        """Return the handle, refusing a closed key: Windows may already use its number for another."""
        if self._handle is None:
            raise RegistryHandleInvalidError(f"the registry key is closed: {_printable(self.path)}")
        return self._handle

    def _listing(self, enumerate_entry: Callable[[int, int, bytearray], NativeReply]) -> Iterator[memoryview]:
        """Yield the raw answer of each entry; it is valid until the next one is asked for."""
        buffer = bytearray(_FIRST_BUFFER_SIZE)
        index = 0
        while True:
            status, needed = enumerate_entry(self._open_handle(), index, buffer)
            if status == _ntapi.STATUS_NO_MORE_ENTRIES:
                return
            if status in _BUFFER_TOO_SHORT:
                # At least doubled, so a value that keeps growing meanwhile cannot hold the loop.
                buffer = bytearray(max(needed, 2 * len(buffer)))
                continue
            _raise_for_status(status, self.path)
            yield memoryview(buffer)
            index += 1


def open_raw_key(
    key: str | int,
    sub_key: str = "",
    *,
    access: int = _READ_ACCESS,
    native: NativeRegistry | None = None,
) -> RawKey:
    r"""Open a registry key for exact reading.

    The start key is named as everywhere in this library, ``/`` and ``\`` both separating; a subkey
    whose own name holds a ``/`` is reached through ``RawKey.open_subkey``. A link on the way, such as
    ``CurrentControlSet``, is followed.

    Args:
        key: A path starting with a hive (``'HKLM/SOFTWARE'``) or a ``HKEY_*`` constant.
        sub_key: A path relative to *key*.
        access: The access mask; the default asks for reading only, in the 64-bit view.
        native: The native calls to use instead of this machine's; for tests.

    Returns:
        The open key; use it in a ``with`` block.

    Raises:
        RegistryPlatformError: If this is not Windows.
        RegistryHKeyError: If the hive is unknown, or is a view with no key of its own
            (``HKEY_CLASSES_ROOT``, ``HKEY_PERFORMANCE_DATA``, ``HKEY_DYN_DATA``).
        RegistryKeyNotFoundError: If the key does not exist.
        RegistryKeyAccessDeniedError: If the caller may not read the key.
        RegistryKeyError: If the path is longer than 65534 bytes, or *access* asks for the 32-bit
            view, which Windows does not offer here: name ``WOW6432Node`` in the path instead.
        RegistryNativeError: For any other status Windows returns.
    """
    native = native or _ntapi.native_registry()
    if native is None:
        raise RegistryPlatformError(f"the raw registry reader needs Windows; this is {sys.platform}")
    if access & KEY_WOW64_32KEY:
        # A 64-bit process gets the 64-bit view whatever this flag says: ntdll ignores it.
        raise RegistryKeyError("the raw reader has no 32-bit view; read the WOW6432Node key instead")
    start = strip_backslashes(normalize_separators(key)) if isinstance(key, str) else key
    hive, path = resolve_key(start, sub_key)
    # ntdll refuses a relative path with a leading separator, and one key gets one spelling.
    path = "\\".join(part for part in path.split("\\") if part)
    name = get_key_as_string(hive)
    reply = _open_hive(native, hive, access=access)
    root = _opened(native, reply, path=name, access=access)
    if not path:
        return root
    with root:
        full_path = f"{name}\\{path}"
        reply = native.open_key(reply.result, _name_bytes(path), access=access, open_link=False)
        return _opened(native, reply, path=full_path, access=access)


def _opened(native: NativeRegistry, reply: NativeReply, *, path: str, access: int) -> RawKey:
    """Wrap the handle of a successful open; close it when Windows returned one with another status."""
    if reply.status != _ntapi.STATUS_SUCCESS and reply.result:
        native.close(reply.result)
    _raise_for_status(reply.status, path)
    return RawKey(native, reply.result, path=path, access=access)


def _open_hive(native: NativeRegistry, hive: int, *, access: int) -> NativeReply:
    if hive == _CURRENT_USER:
        return native.open_current_user(access=access)
    if hive not in _NATIVE_HIVE_PATHS:
        raise RegistryHKeyError(
            f"{hive_names_hashed_by_int[hive]} has no key of its own; for HKEY_CLASSES_ROOT read HKLM\\SOFTWARE\\Classes and HKCU\\Software\\Classes"
        )
    return native.open_key(0, _name_bytes(_NATIVE_HIVE_PATHS[hive]), access=access, open_link=False)


def _name_bytes(name: str) -> bytes:
    raw = name.encode("utf-16-le", "surrogatepass")
    if not raw:
        raise RegistryKeyError("a registry key name must not be empty")
    if len(raw) > _MAX_NAME_BYTES:
        raise RegistryKeyError(f"the registry key name is too long: {len(raw)} bytes, at most {_MAX_NAME_BYTES}")
    return raw


def _text(raw: memoryview) -> str:
    # Windows checks no name for valid UTF-16, so a lone surrogate must survive.
    return str(raw, "utf-16-le", "surrogatepass")


def _printable(path: str) -> str:
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in path)


def _raise_for_status(status: int, path: str) -> None:
    if status == _ntapi.STATUS_SUCCESS:
        return
    raise _error_for_status(status, _printable(path))


def _error_for_status(status: int, path: str) -> RegistryError:
    if status in _MISSING:
        return RegistryKeyNotFoundError(f"registry key not found: {path}")
    if status == _ntapi.STATUS_ACCESS_DENIED:
        return RegistryKeyAccessDeniedError(f"access denied to registry key: {path}")
    if status == _ntapi.STATUS_INVALID_HANDLE:
        return RegistryHandleInvalidError(f"invalid handle for registry key: {path}")
    if status == _ntapi.STATUS_PREDEFINED_HANDLE:
        return RegistryNativeError(f"registry key is generated by Windows and stores nothing: {path}", ntstatus=status)
    return RegistryNativeError(f"Windows returned status 0x{status:08X} for registry key: {path}", ntstatus=status)
