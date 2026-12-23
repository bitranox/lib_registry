"""A native registry held in memory that answers in the byte layouts of ``ntdll``."""

import struct
from dataclasses import dataclass, field

from lib_registry._ntapi import NativeReply

SUCCESS = 0
NO_MORE = 0x8000001A
OVERFLOW = 0x80000005
TOO_SMALL = 0xC0000023
DENIED = 0xC0000022
NOT_FOUND = 0xC0000034
BAD_PATH = 0xC000003B
PREDEFINED_HANDLE = 0x40000016
NO_DATA_OFFSET = 0xFFFFFFFF


@dataclass
class FakeKey:
    """One key: its values, its subkeys, and the status opening it gives."""

    values: list[tuple[str, int, bytes]] = field(default_factory=list[tuple[str, int, bytes]])
    subkeys: dict[str, "FakeKey"] = field(default_factory=dict[str, "FakeKey"])
    written: int = 0
    open_status: int = SUCCESS
    class_name: str = "a class name"


def _utf16(text: str) -> bytes:
    return text.encode("utf-16-le", "surrogatepass")


def _reply(answer: bytes, header_size: int, buffer: bytearray) -> NativeReply:
    """Answer the way Windows does: too small for the header, cut off after it, or whole."""
    if len(buffer) < header_size:
        return NativeReply(TOO_SMALL, len(answer))
    fits = min(len(answer), len(buffer))
    buffer[:fits] = answer[:fits]
    return NativeReply(SUCCESS if fits == len(answer) else OVERFLOW, len(answer))


class FakeNativeRegistry:
    """Hands out handles to ``FakeKey`` objects and records which are still open."""

    def __init__(self, roots: dict[str, FakeKey], *, current_user: FakeKey | None = None) -> None:
        self.roots = roots
        self.current_user = current_user or FakeKey()
        self.open_handles: dict[int, FakeKey] = {}
        self.opens: list[tuple[str, int, bool]] = []
        self.query_status = SUCCESS
        self.enumerate_failure: tuple[int, int] | None = None
        self._next_handle = 4

    def _hand_out(self, key: FakeKey) -> NativeReply:
        if key.open_status not in (SUCCESS, PREDEFINED_HANDLE):
            return NativeReply(key.open_status, 0)
        self._next_handle += 4
        self.open_handles[self._next_handle] = key
        return NativeReply(key.open_status, self._next_handle)

    def open_key(self, parent: int, name: bytes, *, access: int, open_link: bool) -> NativeReply:
        text = name.decode("utf-16-le", "surrogatepass")
        self.opens.append((text, access, open_link))
        if not parent:
            return self._hand_out(self.roots[text]) if text in self.roots else NativeReply(NOT_FOUND, 0)
        if text.startswith("\\"):
            return NativeReply(BAD_PATH, 0)
        key = self.open_handles[parent]
        for part in text.split("\\"):
            if part not in key.subkeys:
                return NativeReply(NOT_FOUND, 0)
            key = key.subkeys[part]
        return self._hand_out(key)

    def open_current_user(self, *, access: int) -> NativeReply:
        return self._hand_out(self.current_user)

    def close(self, handle: int) -> None:
        del self.open_handles[handle]

    def query_key(self, handle: int, buffer: bytearray) -> NativeReply:
        if self.query_status != SUCCESS:
            return NativeReply(self.query_status, 0)
        key = self.open_handles[handle]
        class_name = _utf16(key.class_name)
        answer = struct.pack("<qIIIIIIIII", key.written, 0, 44, len(class_name), len(key.subkeys), 0, 0, len(key.values), 0, 0)
        return _reply(answer + class_name, len(answer), buffer)

    def enumerate_key(self, handle: int, index: int, buffer: bytearray) -> NativeReply:
        if self.enumerate_failure and index == self.enumerate_failure[0]:
            return NativeReply(self.enumerate_failure[1], 0)
        items = list(self.open_handles[handle].subkeys.items())
        if index >= len(items):
            return NativeReply(NO_MORE, 0)
        name, key = items[index]
        answer = struct.pack("<qII", key.written, 0, len(_utf16(name))) + _utf16(name)
        return _reply(answer, 16, buffer)

    def enumerate_value(self, handle: int, index: int, buffer: bytearray) -> NativeReply:
        if self.enumerate_failure and index == self.enumerate_failure[0]:
            return NativeReply(self.enumerate_failure[1], 0)
        values = self.open_handles[handle].values
        if index >= len(values):
            return NativeReply(NO_MORE, 0)
        name, reg_type, data = values[index]
        raw_name = _utf16(name)
        offset = (20 + len(raw_name) + 7) & ~7 if data else NO_DATA_OFFSET
        answer = struct.pack("<IIIII", 0, reg_type, offset, len(data), len(raw_name)) + raw_name
        if data:
            answer = answer.ljust(offset, b"\0") + data
        return _reply(answer, 20, buffer)
