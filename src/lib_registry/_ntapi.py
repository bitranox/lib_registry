"""The native Windows registry calls the raw reader needs, and the layout of their answers.

The calls sit behind the ``NativeRegistry`` protocol, so everything above them runs on every
platform against a fake that answers in the same byte layouts.

``ntdll`` is used instead of ``advapi32`` because only it is exact: ``RegEnumValueW`` replaces the
last byte of a string of odd length with NUL, and ``RegOpenKeyExW`` cannot open a key whose name
holds a NUL.
"""

import struct
import sys
from typing import NamedTuple, Protocol

STATUS_SUCCESS = 0x00000000
STATUS_PREDEFINED_HANDLE = 0x40000016
STATUS_BUFFER_OVERFLOW = 0x80000005
STATUS_NO_MORE_ENTRIES = 0x8000001A
STATUS_INVALID_HANDLE = 0xC0000008
STATUS_ACCESS_DENIED = 0xC0000022
STATUS_BUFFER_TOO_SMALL = 0xC0000023
STATUS_OBJECT_NAME_NOT_FOUND = 0xC0000034
STATUS_OBJECT_PATH_NOT_FOUND = 0xC000003A
STATUS_KEY_DELETED = 0xC000017C

#: KEY_BASIC_INFORMATION: LastWriteTime, TitleIndex, NameLength; the name follows.
KEY_BASIC_HEADER = struct.Struct("<qII")
#: KEY_FULL_INFORMATION up to Values: LastWriteTime, TitleIndex, ClassOffset, ClassLength, SubKeys,
#: MaxNameLength, MaxClassLength, Values.
KEY_FULL_HEADER = struct.Struct("<qIIIIIII")
#: KEY_VALUE_FULL_INFORMATION: TitleIndex, Type, DataOffset, DataLength, NameLength; the name follows.
VALUE_FULL_HEADER = struct.Struct("<IIIII")


class NativeReply(NamedTuple):
    """The answer of one native call.

    Attributes:
        status: The NTSTATUS code as an unsigned 32-bit number.
        result: The opened handle (a status other than 0 can bring one too), or the number of bytes the full answer needs.
    """

    status: int
    result: int


class NativeRegistry(Protocol):
    """The native registry calls, reduced to what the raw reader uses."""

    def open_key(self, parent: int, name: bytes, *, access: int, open_link: bool) -> NativeReply:
        """Open ``name`` (UTF-16-LE) below the handle ``parent``, or from the root when it is 0."""
        ...

    def open_current_user(self, *, access: int) -> NativeReply:
        """Open the key of the user this process runs as."""
        ...

    def close(self, handle: int) -> None:
        """Close a handle."""
        ...

    def query_key(self, handle: int, buffer: bytearray) -> NativeReply:
        """Write KEY_FULL_INFORMATION into ``buffer``."""
        ...

    def enumerate_key(self, handle: int, index: int, buffer: bytearray) -> NativeReply:
        """Write the KEY_BASIC_INFORMATION of subkey ``index`` into ``buffer``."""
        ...

    def enumerate_value(self, handle: int, index: int, buffer: bytearray) -> NativeReply:
        """Write the KEY_VALUE_FULL_INFORMATION of value ``index`` into ``buffer``."""
        ...


if sys.platform == "win32":
    import ctypes

    # Fixed-width types rather than ctypes.wintypes: the field sizes stay readable here.
    _OBJ_CASE_INSENSITIVE = 0x40
    _OBJ_OPENLINK = 0x100
    _KEY_BASIC_INFORMATION = 0
    _KEY_FULL_INFORMATION = 2
    _KEY_VALUE_FULL_INFORMATION = 1

    class _UnicodeString(ctypes.Structure):
        _fields_ = (
            ("Length", ctypes.c_uint16),
            ("MaximumLength", ctypes.c_uint16),
            ("Buffer", ctypes.c_void_p),
        )

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = (
            ("Length", ctypes.c_uint32),
            ("RootDirectory", ctypes.c_void_p),
            ("ObjectName", ctypes.POINTER(_UnicodeString)),
            ("Attributes", ctypes.c_uint32),
            ("SecurityDescriptor", ctypes.c_void_p),
            ("SecurityQualityOfService", ctypes.c_void_p),
        )

    class WindowsRegistry:
        """The native calls of this machine's ``ntdll.dll``."""

        def __init__(self) -> None:
            ntdll = ctypes.WinDLL("ntdll")
            u32, handle, u32_out = ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)
            enumerate_arguments = [handle, u32, u32, handle, u32, u32_out]
            self._open = ntdll.NtOpenKeyEx
            self._open.argtypes = [ctypes.POINTER(handle), u32, ctypes.POINTER(_ObjectAttributes), u32]
            self._open_user = ntdll.RtlOpenCurrentUser
            self._open_user.argtypes = [u32, ctypes.POINTER(handle)]
            self._close = ntdll.NtClose
            self._close.argtypes = [handle]
            self._query = ntdll.NtQueryKey
            self._query.argtypes = [handle, u32, handle, u32, u32_out]
            self._enumerate_key = ntdll.NtEnumerateKey
            self._enumerate_key.argtypes = enumerate_arguments
            self._enumerate_value = ntdll.NtEnumerateValueKey
            self._enumerate_value.argtypes = enumerate_arguments
            for call in (self._open, self._open_user, self._close, self._query, self._enumerate_key, self._enumerate_value):
                call.restype = u32

        def open_key(self, parent: int, name: bytes, *, access: int, open_link: bool) -> NativeReply:
            """Open ``name`` (UTF-16-LE) below the handle ``parent``, or from the root when it is 0."""
            text = ctypes.create_string_buffer(name, len(name) + 2)
            unicode_name = _UnicodeString(len(name), len(name), ctypes.addressof(text))
            flags = _OBJ_CASE_INSENSITIVE | (_OBJ_OPENLINK if open_link else 0)
            attributes = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), parent or None, ctypes.pointer(unicode_name), flags, None, None)
            opened = ctypes.c_void_p()
            status = self._open(ctypes.byref(opened), access, ctypes.byref(attributes), 0)
            return NativeReply(status, opened.value or 0)

        def open_current_user(self, *, access: int) -> NativeReply:
            """Open the key of the user this process runs as."""
            opened = ctypes.c_void_p()
            status = self._open_user(access, ctypes.byref(opened))
            return NativeReply(status, opened.value or 0)

        def close(self, handle: int) -> None:
            """Close a handle."""
            self._close(handle)

        def query_key(self, handle: int, buffer: bytearray) -> NativeReply:
            """Write KEY_FULL_INFORMATION into ``buffer``."""
            needed = ctypes.c_uint32()
            target = (ctypes.c_char * len(buffer)).from_buffer(buffer)
            status = self._query(handle, _KEY_FULL_INFORMATION, target, len(buffer), ctypes.byref(needed))
            return NativeReply(status, needed.value)

        def enumerate_key(self, handle: int, index: int, buffer: bytearray) -> NativeReply:
            """Write the KEY_BASIC_INFORMATION of subkey ``index`` into ``buffer``."""
            needed = ctypes.c_uint32()
            target = (ctypes.c_char * len(buffer)).from_buffer(buffer)
            status = self._enumerate_key(handle, index, _KEY_BASIC_INFORMATION, target, len(buffer), ctypes.byref(needed))
            return NativeReply(status, needed.value)

        def enumerate_value(self, handle: int, index: int, buffer: bytearray) -> NativeReply:
            """Write the KEY_VALUE_FULL_INFORMATION of value ``index`` into ``buffer``."""
            needed = ctypes.c_uint32()
            target = (ctypes.c_char * len(buffer)).from_buffer(buffer)
            status = self._enumerate_value(handle, index, _KEY_VALUE_FULL_INFORMATION, target, len(buffer), ctypes.byref(needed))
            return NativeReply(status, needed.value)

    def native_registry() -> NativeRegistry | None:
        """Return the native calls of this machine."""
        return WindowsRegistry()

else:

    def native_registry() -> NativeRegistry | None:
        """Return None: only Windows has these calls."""
        return None
