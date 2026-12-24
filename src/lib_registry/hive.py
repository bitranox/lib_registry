r"""Read a registry hive file exactly as it is stored, on every operating system.

A hive is the file Windows keeps a part of the registry in: ``SOFTWARE`` and ``SYSTEM`` below
``Windows\System32\config``, ``NTUSER.DAT`` of each user, or a file made by ``reg save``. The reader
gives the records ``open_raw_key`` gives for the live registry: the stored bytes, types and full names.

    with open_hive("backup/SOFTWARE") as hive:
        for value in hive.root.values():
            print(value.name, value.reg_type, value.data.hex())
        for subkey in hive.root.subkeys():
            with hive.root.open_subkey(subkey.name) as child:
                print(child.path, child.info())

It only reads, and it needs neither Windows nor special rights beyond reading the file.
"""

import os
from collections.abc import Callable, Iterator
from functools import partial
from types import TracebackType
from typing import TypeVar

from ._helpers import printable
from ._ntapi import STATUS_PREDEFINED_HANDLE
from ._regf import NOWHERE, HiveFile, KeyNode, damaged
from .exceptions import RegistryHiveDamagedError, RegistryKeyError, RegistryKeyNotFoundError, RegistryNativeError
from .records import KeyInfo, RawSubkey, RawValue

__all__ = ["Hive", "HiveKey", "open_hive"]

DamageCallback = Callable[[RegistryHiveDamagedError], None]
_T = TypeVar("_T")

#: Windows nests keys no deeper.
_MAX_DEPTH = 512
#: How often a walk may read the size of the file. Once is all an intact one needs; the rest is for
#: a damaged file whose records share a few others, so that it still gives all it holds.
_READINGS_PER_WALK = 4
_LONGEST_PATH_SHOWN = 300


class _Session:
    """What the keys of one open hive share.

    Attributes:
        file: The open file.
        on_damage: What a listing reports to.
        bytes_walked: How many bytes the first listings of all keys asked for.
    """

    def __init__(self, file: HiveFile, on_damage: DamageCallback) -> None:
        self.file = file
        self.on_damage = on_damage
        self.bytes_walked = 0
        # One bit for each place a record can start at.
        self._values_listed = bytearray(file.size // 64 + 1)
        self._subkeys_listed = bytearray(file.size // 64 + 1)

    def is_first_listing(self, node: KeyNode, *, of_values: bool) -> bool:
        """Return whether the values, or else the subkeys, of a key were not listed before."""
        listed = self._values_listed if of_values else self._subkeys_listed
        byte, bit = divmod(node.offset // 8, 8)
        is_first = not listed[byte] & 1 << bit
        listed[byte] |= 1 << bit
        return is_first


class _Listing:
    """One listing: where its damage goes, and how much it read.

    Records of an intact file do not overlap. Those of a file made for it can, and it then takes only
    a few kilobytes to describe terabytes. So a listing stops once it has read more than the file
    holds, and so do all of a walk together. A key listed again is not counted for the walk.
    """

    def __init__(self, session: _Session, key: "HiveKey", report: DamageCallback, *, is_first: bool) -> None:
        self._session = session
        self._key = key
        self._report = report
        self._is_first = is_first
        self._bytes = 0

    def attempt(self, read: Callable[[], _T]) -> _T | None:
        """Return what *read* gives; report damage, naming the key, and return ``None``."""
        file = self._session.file
        before = file.bytes_asked
        try:
            return read()
        except RegistryHiveDamagedError as error:
            located = _located(error, self._key.path)
        finally:
            self._bytes += file.bytes_asked - before
            if self._is_first:
                self._session.bytes_walked += file.bytes_asked - before
        self._report(located)
        return None

    def report(self, offset: int, what: str) -> None:
        self._report(_located(damaged(offset, what), self._key.path))

    def is_allowed(self, node: KeyNode) -> bool:
        """Return whether to go on, and report it if not."""
        size = self._session.file.size
        if self._bytes > size:
            self.report(node.offset, "the records of the key overlap: they add up to more than the file holds")
            return False
        if self._is_first and self._session.bytes_walked > _READINGS_PER_WALK * size:
            self.report(node.offset, "the keys share so many records that they add up to several times the file")
            return False
        return True


class _Places:
    """The places one listing has met, at most a twentieth of the size of the file."""

    def __init__(self) -> None:
        self._bits: dict[int, int] = {}

    def is_new(self, offset: int) -> bool:
        """Remember *offset* and return whether it was not remembered yet."""
        page, place = divmod(offset // 8, 512)
        bits = self._bits.get(page, 0)
        self._bits[page] = bits | 1 << place
        return not bits >> place & 1


class HiveKey:
    """A key of a hive file, read like a ``RawKey`` of the live registry.

    Get one from ``Hive.root`` or ``open_subkey``. It is usable until the hive is closed.

    Attributes:
        path: The path below the root of the hive, ``""`` for the root itself; a name may hold a NUL.
    """

    def __init__(self, session: _Session, node: KeyNode, *, path: str) -> None:
        self.path = path
        self._session = session
        self._file = session.file
        self._node = node
        self._last_listed: KeyNode | None = None

    def info(self) -> KeyInfo:
        """Return the number of subkeys and values the key states and its last write time.

        Subkeys that Windows kept in memory only are not in the file and not counted.
        """
        return KeyInfo(self._node.subkeys, self._node.values, self._node.written)

    def subkeys(self) -> Iterator[RawSubkey]:
        """Yield each direct subkey with its exact name and last write time.

        Open each while its name is the last one yielded: that costs nothing, while ``open_subkey``
        otherwise searches the list from its start.

        Raises:
            RegistryHiveDamagedError: If a subkey, or their list, is damaged and the hive was opened
                without *on_damage*.
            RegistryHandleInvalidError: If the hive is closed.
        """
        is_first = self._session.is_first_listing(self._node, of_values=False)
        listing = _Listing(self._session, self, self._session.on_damage, is_first=is_first)
        previous: str | None = None
        for node in self._subkey_nodes(listing):
            if node.name == previous:
                listing.report(node.offset, "a subkey has the name of the one before it")
            previous = node.name
            self._last_listed = node
            yield RawSubkey(node.name, node.written)

    def values(self) -> Iterator[RawValue]:
        """Yield each value with its exact name, its stored bytes and its stored type.

        Raises:
            RegistryHiveDamagedError: If a value, or their list, is damaged and the hive was opened
                without *on_damage*.
            RegistryHandleInvalidError: If the hive is closed.
        """
        self._file.ensure_open()
        node = self._node
        if not node.values:
            return
        listing = _Listing(self._session, self, self._session.on_damage, is_first=self._session.is_first_listing(node, of_values=True))
        # The keys listed before can have used up what a walk may read.
        length = listing.attempt(partial(self._file.value_list_length, node)) if listing.is_allowed(node) else None
        if length is None:
            return
        if length != node.values:
            listing.report(node.offset, f"the key counts {node.values} values, its list has room for {length}")
        offsets = self._file.value_offsets(node, length)
        seen = _Places()
        while (offset := listing.attempt(partial(next, offsets, None))) is not None:
            value = listing.attempt(partial(self._value, offset, seen))
            if not listing.is_allowed(node):
                return
            if value is not None:
                yield value

    def open_subkey(self, name: str) -> "HiveKey":
        r"""Open a subkey by the exact name ``subkeys()`` gave, or by a ``\``-separated path below this key.

        As in Windows the case does not matter; a name equal in case is preferred. ``/`` is an
        ordinary character of a key name here. A registry link is opened itself; its target is the
        value ``SymbolicLinkValue``, and a path does not lead through it. If a damaged hive holds two
        subkeys of one name, the one listed last is opened, else the first.

        Args:
            name: The name or relative path.

        Returns:
            The subkey.

        Raises:
            RegistryKeyNotFoundError: If the subkey does not exist.
            RegistryKeyError: If the name, or a part of the path, is empty.
            RegistryHiveDamagedError: If the subkey was not found and a part of the hive that could
                hold it is damaged; *on_damage* is not called for it.
            RegistryNativeError: For one of the performance keys below ``Perflib`` that Windows
                generates and does not store.
            RegistryHandleInvalidError: If the hive is closed.
        """
        key = self
        for part in name.split("\\"):
            key = key._open_child(part)
        return key

    def close(self) -> None:
        """Do nothing: a key holds nothing open. It is here so that code for ``RawKey`` works."""

    def __enter__(self) -> "HiveKey":
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None) -> None:
        self.close()

    def _open_child(self, name: str) -> "HiveKey":
        self._file.ensure_open()
        if not name:
            raise RegistryKeyError("a registry key name must not be empty")
        path = f"{self.path}\\{name}" if self.path else name
        # A walk opens each name right after it was listed; searching for it again would make a walk
        # over n subkeys read n * n records.
        listed = self._last_listed
        node = listed if listed is not None and listed.name == name else self._find(name, path)
        if node.is_predefined_handle:
            raise RegistryNativeError(
                f"registry key is generated by Windows and stores nothing: {printable(path)}",
                ntstatus=STATUS_PREDEFINED_HANDLE,
            )
        return HiveKey(self._session, node, path=path)

    def _find(self, name: str, path: str) -> KeyNode:
        damage: RegistryHiveDamagedError | None = None

        def keep_first(error: RegistryHiveDamagedError) -> None:
            nonlocal damage
            damage = damage or error

        folded = _upper(name)
        similar: KeyNode | None = None
        for node in self._subkey_nodes(_Listing(self._session, self, keep_first, is_first=False)):
            if node.name == name:
                return node
            if similar is None and len(node.name) == len(name) and _upper(node.name) == folded:
                similar = node
        if similar is not None:
            return similar
        if damage is not None:
            raise damage
        raise RegistryKeyNotFoundError(f"registry key not found: {printable(path)}")

    def _subkey_nodes(self, listing: _Listing) -> Iterator[KeyNode]:
        """Yield the record of each subkey."""
        self._file.ensure_open()
        seen = _Places()
        for offset in self._subkey_offsets(listing):
            node = listing.attempt(partial(self._subkey, offset, seen))
            if not listing.is_allowed(self._node):
                return
            if node is not None:
                yield node

    def _subkey_offsets(self, listing: _Listing) -> Iterator[int]:
        node = self._node
        if not listing.is_allowed(node):
            return
        if not node.subkeys and not listing.attempt(self._has_forgotten_subkeys):
            return
        if self.path.count("\\") >= _MAX_DEPTH - 1:
            listing.report(node.offset, f"keys are nested deeper than {_MAX_DEPTH} levels")
            return
        top = listing.attempt(partial(self._file.subkey_list, node.subkey_list))
        if top is None:
            return
        is_split, offsets = top
        listed = 0
        is_intact = True
        if not is_split:
            listed = len(offsets)
            yield from offsets
        else:
            seen = _Places()
            for list_offset in offsets:
                part = listing.attempt(partial(self._part_of_list, list_offset, seen))
                # Parts that yield nothing cost a reading too.
                if not listing.is_allowed(node):
                    return
                if part is None:
                    is_intact = False
                    continue
                listed += len(part)
                yield from part
        if is_intact and listed != node.subkeys:
            listing.report(node.offset, f"the key counts {node.subkeys} subkeys, its list holds {listed}")

    def _has_forgotten_subkeys(self) -> bool:
        """Return whether a key that counts no subkeys still names a list that holds some."""
        if self._node.subkey_list == NOWHERE:
            return False
        try:
            return bool(self._file.subkey_list(self._node.subkey_list)[1])
        except RegistryHiveDamagedError:
            return False

    # Each of the three reads one record once: a damaged file may name the same one again and again,
    # and a walk would then never end.

    def _part_of_list(self, offset: int, seen: _Places) -> tuple[int, ...]:
        self._refuse_repeated(offset, seen, "a list of subkeys")
        is_split, offsets = self._file.subkey_list(offset)
        if is_split:
            raise damaged(offset, "a part of a list of subkeys is split again")
        return offsets

    def _subkey(self, offset: int, seen: _Places) -> KeyNode:
        self._refuse_repeated(offset, seen, "a subkey")
        node = self._file.key(offset)
        # A key names the one above it, so a key reached from two places, or a circle, shows here.
        # What the root names means nothing.
        if node.parent != self._node.offset or offset == self._file.root:
            raise damaged(offset, "a listed subkey belongs to another key")
        # Windows cannot store such a name, and opening it as a path would lead to another key.
        if not node.name or "\\" in node.name:
            raise damaged(offset, "a subkey has an impossible name")
        return node

    def _value(self, offset: int, seen: _Places) -> RawValue:
        self._refuse_repeated(offset, seen, "a value")
        return self._file.value(offset)

    def _refuse_repeated(self, offset: int, seen: _Places, what: str) -> None:
        # Reading refuses the others, and remembering them could take more memory than the file has.
        if offset % 8 == 0 and offset < self._file.size and not seen.is_new(offset):
            raise damaged(offset, f"{what} is listed twice")


class Hive:
    """An open registry hive file. Use it in a ``with`` block, which closes it.

    Not for use from several threads at once; open the file once per thread instead.

    Attributes:
        root: The root key.
        needs_recovery: Whether the last write to the file did not finish. The file then lacks changes
            that are only in its transaction logs (``.LOG1`` and ``.LOG2`` beside it), which this
            reader does not read. A hive copied from a running Windows is often in this state.
    """

    def __init__(self, file: HiveFile, *, on_damage: DamageCallback) -> None:
        self._file = file
        self.needs_recovery = file.needs_recovery
        try:
            root = file.key(file.root)
        except RegistryHiveDamagedError as error:
            raise _located(error, "") from error
        if root.is_predefined_handle:
            raise damaged(root.offset, "the root key is marked as one Windows generates")
        self.root = HiveKey(_Session(file, on_damage), root, path="")

    def close(self) -> None:
        """Close the file; closing it again does nothing."""
        self._file.close()

    def __enter__(self) -> "Hive":
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, traceback: TracebackType | None) -> None:
        self.close()


def open_hive(file_name: str | os.PathLike[str], *, on_damage: DamageCallback | None = None) -> Hive:
    """Open a registry hive file for reading.

    Args:
        file_name: The hive file.
        on_damage: Called with the error for each damaged record a listing meets; the listing then
            goes on with the next record. Without it the first damaged record raises its error.

    Returns:
        The open hive; use it in a ``with`` block.

    Raises:
        OSError: If the file cannot be opened, such as ``FileNotFoundError`` or ``PermissionError``. Windows
            refuses to open the hives it is using; save a copy with ``reg save``.
        RegistryHiveError: If the file is not a hive, or one of a version older than Windows NT 4.0.
        RegistryHiveDamagedError: If the root key is damaged.
        ValueError: If *file_name* holds a NUL.
    """
    file = HiveFile(file_name)
    try:
        return Hive(file, on_damage=on_damage or _raise)
    except BaseException:
        file.close()
        raise


def _raise(error: RegistryHiveDamagedError) -> None:
    raise error


def _located(error: RegistryHiveDamagedError, path: str) -> RegistryHiveDamagedError:
    if len(path) > _LONGEST_PATH_SHOWN:
        # A stored name can have 65535 characters, and a caller may keep every error.
        path = f"{path[: _LONGEST_PATH_SHOWN // 2]}...{path[-_LONGEST_PATH_SHOWN // 2 :]}"
    where = f"registry key {printable(path)}" if path else "the root key"
    located = RegistryHiveDamagedError(f"the registry hive is damaged in {where}: {error}", offset=error.offset)
    located.__cause__ = error.__cause__
    return located


def _upper(name: str) -> str:
    """Return the name for comparing without case.

    Only pairs of letters count, in the first 65536 characters, as for Windows: Python would also turn
    a long s into S and a dotless i into I, and so open a key that only looks like the wanted one.
    """
    return "".join(upper if (upper := char.upper()).lower() == char and char <= "\uffff" else char for char in name)
