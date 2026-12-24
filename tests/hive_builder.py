"""Writes small registry hive files, byte by byte, for the tests of the hive reader.

The layouts follow the published description of the format
(https://github.com/msuhanov/regf). Every record goes into a cell of its own, and the offset of each
is kept, so a test can damage exactly one field.
"""

import struct
from collections.abc import Sequence
from dataclasses import dataclass, field

BASE = 4096
BIN_HEADER = 32
SEGMENT = 16344
NOWHERE = 0xFFFFFFFF


@dataclass
class V:
    """A value to write."""

    name: str
    data: bytes = b""
    reg_type: int = 3


@dataclass
class K:
    """A key to write; ``index`` is the kind of its subkey list, ``ri`` splitting it into leaves of two."""

    name: str
    values: Sequence[V] = ()
    subkeys: Sequence["K"] = ()
    written: int = 0
    index: str = "lh"
    flags: int = 0


@dataclass
class HiveImage:
    """The bytes of a hive file and where its records are, as offsets into the file."""

    data: bytearray
    keys: dict[str, int] = field(default_factory=dict[str, int])
    values: dict[tuple[str, str], int] = field(default_factory=dict[tuple[str, str], int])
    lists: dict[str, int] = field(default_factory=dict[str, int])

    def put(self, offset: int, layout: str, *numbers: int | bytes) -> None:
        struct.pack_into(layout, self.data, offset, *numbers)

    def get(self, offset: int, layout: str = "<I") -> int:
        return int(struct.unpack_from(layout, self.data, offset)[0])

    def seal(self) -> None:
        """Write the checksum the header needs after a change to it."""
        checksum = 0
        for (number,) in struct.iter_unpack("<I", self.data[:508]):
            checksum ^= number
        self.put(508, "<I", {0: 1, NOWHERE: NOWHERE - 1}.get(checksum, checksum))


class HiveBuilder:
    def __init__(self, *, minor: int = 5) -> None:
        self._minor = minor
        self._cells = bytearray(BIN_HEADER)
        self._image = HiveImage(bytearray())

    def build(self, root: K) -> HiveImage:
        root_offset = self._key(root, parent=NOWHERE, path="")
        self._cells += b"\0" * (-len(self._cells) % 4096)
        self._cells[:12] = struct.pack("<4sII", b"hbin", 0, len(self._cells))
        self._image.data = bytearray(BASE) + self._cells
        self._image.put(0, "<4sIIQIIIIIII", b"regf", 7, 7, 0, 1, self._minor, 0, 1, root_offset, len(self._cells), 1)
        self._image.seal()
        return self._image

    def _cell(self, content: bytes) -> int:
        """Append an allocated cell and return its offset as records store it."""
        offset = len(self._cells)
        size = (len(content) + 4 + 7) // 8 * 8
        self._cells += struct.pack("<i", -size) + content.ljust(size - 4, b"\0")
        return offset

    def _key(self, key: K, *, parent: int, path: str) -> int:
        name, compressed = _name(key.name)
        values = [self._value(value, path=path) for value in key.values]
        value_list = self._cell(struct.pack(f"<{len(values)}I", *values)) if values else NOWHERE
        offset = self._cell(bytes(76) + name)
        subkeys = [self._key(sub, parent=offset, path=f"{path}\\{sub.name}" if path else sub.name) for sub in key.subkeys]
        subkey_list = self._subkey_list(key, subkeys) if subkeys else NOWHERE
        header = struct.pack(
            "<2sHQIIIIIIII",
            b"nk",
            key.flags | (0x20 if compressed else 0),
            key.written,
            0,
            parent,
            len(subkeys),
            0,
            subkey_list,
            NOWHERE,
            len(values),
            value_list,
        )
        start = offset + 4
        self._cells[start : start + len(header)] = header
        struct.pack_into("<HH", self._cells, start + 72, len(name), 0)
        self._image.keys[path] = BASE + start
        if subkeys:
            self._image.lists[path] = BASE + subkey_list + 4
        return offset

    def _subkey_list(self, key: K, offsets: list[int]) -> int:
        if key.index == "ri":
            leaves = [self._leaf("lh", offsets[start : start + 2]) for start in range(0, len(offsets), 2)]
            return self._cell(struct.pack(f"<2sH{len(leaves)}I", b"ri", len(leaves), *leaves))
        return self._leaf(key.index, offsets)

    def _leaf(self, kind: str, offsets: list[int]) -> int:
        entry = "<I" if kind == "li" else "<I4x"
        content = b"".join(struct.pack(entry, offset) for offset in offsets)
        return self._cell(struct.pack("<2sH", kind.encode(), len(offsets)) + content)

    def _value(self, value: V, *, path: str) -> int:
        name, compressed = _name(value.name)
        size = len(value.data)
        if size <= 4:
            stored, where = size | 0x80000000, int.from_bytes(value.data, "little")
        else:
            stored, where = size, self._data(value.data)
        header = struct.pack("<2sHIIIHH", b"vk", len(name), stored, where, value.reg_type, int(compressed), 0)
        offset = self._cell(header + name)
        self._image.values[path, value.name] = BASE + offset + 4
        return offset

    def _data(self, data: bytes) -> int:
        if self._minor < 4 or len(data) <= SEGMENT:
            return self._cell(data)
        segments = [self._cell(data[start : start + SEGMENT] + bytes(4)) for start in range(0, len(data), SEGMENT)]
        segment_list = self._cell(struct.pack(f"<{len(segments)}I", *segments))
        return self._cell(struct.pack("<2sHI", b"db", len(segments), segment_list))


def _name(name: str) -> tuple[bytes, bool]:
    """Return the stored name and whether it is stored one byte per character, as Windows does it."""
    if all(ord(char) < 256 for char in name):
        return name.encode("latin-1"), True
    return name.encode("utf-16-le", "surrogatepass"), False


class RawCells:
    """Cells written one by one, for files whose records overlap or share others on purpose."""

    def __init__(self) -> None:
        self.data = bytearray(BIN_HEADER)

    def add(self, content: bytes) -> int:
        """Append an allocated cell and return its offset as records store it."""
        offset = len(self.data)
        size = (len(content) + 4 + 7) // 8 * 8
        self.data += struct.pack("<i", -size) + content.ljust(size - 4, b"\0")
        return offset

    def key(self, name: str = "R", *, parent: int = NOWHERE, subkeys: tuple[int, int] = (0, NOWHERE), values: tuple[int, int] = (0, NOWHERE)) -> int:
        """Append a key; *subkeys* and *values* are each the count and the offset of the list."""
        header = struct.pack("<2sHQ8I28xHH", b"nk", 0x20, 0, 0, parent, subkeys[0], 0, subkeys[1], NOWHERE, *values, len(name), 0)
        return self.add(header + name.encode("latin-1"))

    def value(self, size: int, where: int) -> int:
        """Append a value without a name whose data is at *where*."""
        return self.add(struct.pack("<2sHIIIHH", b"vk", 0, size, where, 3, 1, 0))

    def offsets(self, *offsets: int) -> int:
        return self.add(struct.pack(f"<{len(offsets)}I", *offsets))

    def leaf(self, *offsets: int, kind: bytes = b"li") -> int:
        return self.add(struct.pack(f"<2sH{len(offsets)}I", kind, len(offsets), *offsets))

    def put(self, offset: int, layout: str, *numbers: int | bytes) -> None:
        """Write at *offset* of the cells; the content of a cell starts 4 bytes behind its offset."""
        struct.pack_into(layout, self.data, offset, *numbers)

    def image(self, root: int) -> HiveImage:
        self.data += b"\0" * (-len(self.data) % 4096)
        self.data[:12] = struct.pack("<4sII", b"hbin", 0, len(self.data))
        image = HiveImage(bytearray(BASE) + self.data)
        image.put(0, "<4sIIQIIIIIII", b"regf", 7, 7, 0, 1, 5, 0, 1, root, len(self.data), 1)
        image.seal()
        return image
