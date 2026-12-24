"""The records of a registry hive file (``regf``), read and checked one at a time.

The layouts follow https://github.com/msuhanov/regf, versions 1.3 to 1.6. Nothing in the file is
trusted: every offset, size, count and signature is checked, and what does not hold raises
``RegistryHiveDamagedError`` with the place in the file.
"""

import os
import struct
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from .exceptions import RegistryHandleInvalidError, RegistryHiveDamagedError, RegistryHiveError
from .records import RawValue

__all__ = ["NOWHERE", "HiveFile", "KeyNode", "damaged"]

#: The offset of a list a key does not have.
NOWHERE = 0xFFFFFFFF

#: The header fills the first 4096 bytes; offsets stored in records count from its end.
_BASE = 4096
#: signature, sequence numbers 1 and 2, last write, version major and minor, file type and format,
#: root key, size of the data behind the header
_HEADER = struct.Struct("<4sIIQIIIIII")
_CHECKSUM_AT = 508
_MINOR_VERSIONS = range(3, 7)
_PRIMARY_FILE = 0

_CELL_SIZE = struct.Struct("<i")
_OFFSET = struct.Struct("<I")
#: signature, number of entries
_LIST_HEADER = struct.Struct("<2sH")
#: Two kinds of list hold a hint of the name behind each offset.
_WORDS_PER_ENTRY = {b"li": 1, b"ri": 1, b"lf": 2, b"lh": 2}
#: signature, flags, last write, access, parent, subkeys, volatile subkeys, subkey list, volatile
#: subkey list, values, value list, (security, class, maximum sizes), length of the name
_KEY = struct.Struct("<2sHQ8I28xH2x")
_KEY_NAME_IS_LATIN = 0x20
_KEY_IS_PREDEFINED_HANDLE = 0x40
#: signature, length of the name, size of the data, data or its offset, type, flags
_VALUE = struct.Struct("<2sHIIIH2x")
_VALUE_NAME_IS_LATIN = 0x1
#: The length of a name, and the count of a list of subkeys, are 16-bit numbers.
_LONGEST_NAME = 0xFFFF
_LONGEST_LIST = _LIST_HEADER.size + 8 * 0xFFFF
_DATA_IS_INLINE = 0x80000000
_MAX_INLINE = 4
#: signature, number of segments, segment list
_BIG_DATA = struct.Struct("<2sHI")
_BIG_DATA_FROM_MINOR = 4
_SEGMENT = 16344

#: Records of one key mostly lie close together, so few blocks serve most reads.
_BLOCK = 1 << 16
_BLOCKS_HELD = 64
#: How many offsets of a list of values are held at a time; the list has no limit of its own.
_OFFSETS_HELD = 4096


class KeyNode(NamedTuple):
    """One key record.

    Attributes:
        offset: Where the record is, as other records name it.
        name: The stored name.
        written: Last write time in 100 ns intervals since 1601-01-01.
        parent: The offset of the key above; it means nothing for the root.
        is_predefined_handle: Whether Windows generates the key's content instead of storing it.
        subkeys: How many subkeys the key has.
        subkey_list: The offset of their list.
        values: How many values the key has.
        value_list: The offset of their list.
    """

    offset: int
    name: str
    written: int
    parent: int
    is_predefined_handle: bool
    subkeys: int
    subkey_list: int
    values: int
    value_list: int


class HiveFile:
    """An open hive file.

    It is read in blocks, of which the last used are kept. Mapping the file into memory would be
    faster, but then a disk error, or a file cut short meanwhile, ends the whole process.

    Attributes:
        root: The offset of the root key.
        size: The size of the file up to the end of its records.
        bytes_asked: How many bytes of records were asked for since it was opened, failed reads
            included. Records of an intact file do not overlap, so reading each once stays below ``size``.
        needs_recovery: Whether the last write to the file did not finish, so that its transaction
            logs hold changes it lacks.
    """

    def __init__(self, file_name: str | os.PathLike[str]) -> None:
        """Open the file and check its header.

        Raises:
            OSError: If the file cannot be opened or its header cannot be read.
            RegistryHiveError: If it is not a hive of a known version.
        """
        self._name = os.fspath(file_name)
        self._blocks: OrderedDict[int, bytes] = OrderedDict()
        self._unreadable_blocks: set[int] = set()
        self.bytes_asked = 0
        self._file = Path(file_name).open("rb", buffering=0)  # noqa: SIM115 - close() closes it
        try:
            self._read_header()
        except BaseException:
            self._file.close()
            raise

    def _read_header(self) -> None:
        header = self._read(0, _BASE)
        if len(header) < _BASE or header[:4] != b"regf":
            raise RegistryHiveError(f"not a registry hive: {self._name}")
        _, first, second, _, major, minor, file_type, _, root, data_size = _HEADER.unpack_from(header)
        if file_type != _PRIMARY_FILE:
            raise RegistryHiveError(f"this is a transaction log or a mirror of a registry hive, not the hive: {self._name}")
        if major != 1 or minor not in _MINOR_VERSIONS:
            raise RegistryHiveError(f"registry hive of unknown version {major}.{minor}: {self._name}")
        self.root = int(root)
        self.needs_recovery = first != second or _OFFSET.unpack_from(header, _CHECKSUM_AT)[0] != _checksum(header)
        self._minor = int(minor)
        self.size = min(_BASE + int(data_size), os.fstat(self._file.fileno()).st_size)

    def close(self) -> None:
        """Close the file; closing it again does nothing."""
        self._file.close()
        self._blocks.clear()

    def ensure_open(self) -> None:
        """Raise ``RegistryHandleInvalidError`` if the file was closed."""
        if self._file.closed:
            raise RegistryHandleInvalidError(f"the registry hive is closed: {self._name}")

    def key(self, offset: int) -> KeyNode:
        """Read the key record at *offset*."""
        cell = self._cell(offset, at_least=_KEY.size, at_most=_KEY.size + _LONGEST_NAME, what="key")
        signature, flags, written, _, parent, subkeys, _, subkey_list, _, values, value_list, name_size = _KEY.unpack_from(cell)
        if signature != b"nk":
            raise damaged(offset, "a key was expected")
        name = _name(cell, _KEY.size, name_size, is_latin=bool(flags & _KEY_NAME_IS_LATIN), offset=offset)
        return KeyNode(offset, name, written, parent, bool(flags & _KEY_IS_PREDEFINED_HANDLE), subkeys, subkey_list, values, value_list)

    def value(self, offset: int) -> RawValue:
        """Read the value record at *offset* with its data."""
        cell = self._cell(offset, at_least=_VALUE.size, at_most=_VALUE.size + _LONGEST_NAME, what="value")
        signature, name_size, size, where, reg_type, flags = _VALUE.unpack_from(cell)
        if signature != b"vk":
            raise damaged(offset, "a value was expected")
        name = _name(cell, _VALUE.size, name_size, is_latin=bool(flags & _VALUE_NAME_IS_LATIN), offset=offset)
        if not size & _DATA_IS_INLINE:
            return RawValue(name, self._data(where, size, value_offset=offset), reg_type)
        size ^= _DATA_IS_INLINE
        if size > _MAX_INLINE:
            raise damaged(offset, f"a value cannot hold {size} bytes of data in itself")
        return RawValue(name, _OFFSET.pack(where)[:size], reg_type)

    def value_list_length(self, node: KeyNode) -> int:
        """Return how many values the list of a key names: as many as it counts, or fewer if it is too short."""
        size = self._cell_size(node.value_list, at_least=_OFFSET.size, what="list of values")
        return min(node.values, size // _OFFSET.size)

    def value_offsets(self, node: KeyNode, length: int) -> Iterator[int]:
        """Yield where the values of a key are, *length* being what ``value_list_length`` gave."""
        for first in range(0, length, _OFFSETS_HELD):
            count = min(_OFFSETS_HELD, length - first)
            start = _BASE + node.value_list + _CELL_SIZE.size + _OFFSET.size * first
            yield from struct.unpack(f"<{count}I", self._bytes(start, _OFFSET.size * count, record=node.value_list))

    def subkey_list(self, offset: int) -> tuple[bool, tuple[int, ...]]:
        """Read a list of subkeys.

        Returns:
            Whether the list is split, and the offsets it holds: those of its parts if it is, those
            of the subkeys if not.
        """
        cell = self._cell(offset, at_least=_LIST_HEADER.size, at_most=_LONGEST_LIST, what="list of subkeys")
        signature, count = _LIST_HEADER.unpack_from(cell)
        words = _WORDS_PER_ENTRY.get(signature)
        if words is None:
            raise damaged(offset, "a list of subkeys was expected")
        if len(cell) < _LIST_HEADER.size + 4 * words * count:
            raise damaged(offset, f"a list of {count} subkeys is cut short")
        return signature == b"ri", struct.unpack_from(f"<{words * count}I", cell, _LIST_HEADER.size)[::words]

    def _data(self, offset: int, size: int, *, value_offset: int) -> bytes:
        if not size:
            return b""
        if size > self.size:
            # Checked first, so that a wrong size cannot make the reader ask for gigabytes.
            raise damaged(value_offset, f"a value of {size} bytes is larger than the file")
        if size > _SEGMENT and self._minor >= _BIG_DATA_FROM_MINOR:
            return self._big_data(offset, size)
        return self._cell(offset, at_least=size, at_most=size, what="data of a value")

    def _big_data(self, offset: int, size: int) -> bytes:
        signature, count, list_offset = _BIG_DATA.unpack_from(self._cell(offset, at_least=_BIG_DATA.size, at_most=_BIG_DATA.size, what="large value"))
        needed = -(-size // _SEGMENT)
        if signature != b"db" or count != needed:
            raise damaged(offset, f"a large value of {needed} segments was expected")
        segments = struct.unpack_from(f"<{count}I", self._cell(list_offset, at_least=4 * count, at_most=4 * count, what="list of segments"))
        sizes = [_SEGMENT] * (count - 1) + [size - _SEGMENT * (count - 1)]
        return b"".join(
            self._cell(segment, at_least=part, at_most=part, what="segment of a large value") for segment, part in zip(segments, sizes, strict=True)
        )

    def _cell(self, offset: int, *, at_least: int, at_most: int, what: str) -> bytes:
        """Return the first *at_most* bytes of the cell at *offset*: the unit every record is stored in.

        A damaged cell can claim the whole file, so no more is read than the record can use.
        """
        size = min(at_most, self._cell_size(offset, at_least=at_least, what=what))
        return self._bytes(_BASE + offset + _CELL_SIZE.size, size, record=offset)

    def _cell_size(self, offset: int, *, at_least: int, what: str) -> int:
        """Check the cell at *offset* and return how many bytes it can hold."""
        start = _BASE + offset
        if offset % 8 or start + _CELL_SIZE.size > self.size:
            raise damaged(offset, f"a {what} is outside the file")
        size = -_CELL_SIZE.unpack(self._bytes(start, _CELL_SIZE.size, record=offset))[0]
        if size <= 0:
            raise damaged(offset, f"the place of a {what} is marked as free")
        if start + size > self.size:
            raise damaged(offset, f"a {what} reaches beyond the end of the file")
        if size % 8 or size - _CELL_SIZE.size < at_least:
            raise damaged(offset, f"a {what} is cut short")
        return size - _CELL_SIZE.size

    def _bytes(self, start: int, size: int, *, record: int) -> bytes:
        """Read a part of the record at *record*, which an error then names."""
        self.ensure_open()
        self.bytes_asked += size
        number, inside = divmod(start, _BLOCK)
        block = self._block(number) if inside + size <= _BLOCK else None
        try:
            data = self._read(start, size) if block is None else block[inside : inside + size]
        except OSError as exc:
            raise damaged(record, f"the file cannot be read: {exc.strerror}") from exc
        if len(data) != size:
            raise damaged(record, "the file ends early")
        return data

    def _block(self, number: int) -> bytes | None:
        """Return a block, or ``None`` if a part of it cannot be read; its records are then read one by one."""
        block = self._blocks.get(number)
        if block is not None:
            self._blocks.move_to_end(number)
            return block
        if number in self._unreadable_blocks:
            return None
        try:
            block = self._read(number * _BLOCK, _BLOCK)
        except OSError:
            # A failing disk can take seconds for each try.
            self._unreadable_blocks.add(number)
            return None
        if len(self._blocks) == _BLOCKS_HELD:
            self._blocks.popitem(last=False)
        self._blocks[number] = block
        return block

    def _read(self, start: int, size: int) -> bytes:
        """Read up to *size* bytes, fewer only at the end of the file."""
        self._file.seek(start)
        parts: list[bytes] = []
        while size and (part := self._file.read(size)):
            parts.append(part)
            size -= len(part)
        return b"".join(parts)


def _checksum(header: bytes) -> int:
    checksum = 0
    for (number,) in struct.iter_unpack("<I", header[:_CHECKSUM_AT]):
        checksum ^= number
    # Windows never stores these two.
    return {0: 1, 0xFFFFFFFF: 0xFFFFFFFE}.get(checksum, checksum)


def _name(cell: bytes, start: int, size: int, *, is_latin: bool, offset: int) -> str:
    raw = cell[start : start + size]
    if len(raw) != size or (size % 2 and not is_latin):
        raise damaged(offset, "a name is cut short")
    # Windows checks no name for valid UTF-16, so a lone surrogate must survive.
    return raw.decode("latin-1") if is_latin else raw.decode("utf-16-le", "surrogatepass")


def damaged(offset: int, what: str) -> RegistryHiveDamagedError:
    """Build the error for a record, *offset* counting as records store it."""
    place = _BASE + offset
    return RegistryHiveDamagedError(f"{what}, at offset 0x{place:X} of the file", offset=place)
