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
from ._regf import HiveFile, KeyNode, damaged
from .exceptions import RegistryHiveDamagedError, RegistryKeyError, RegistryKeyNotFoundError, RegistryNativeError
from .records import KeyInfo, RawSubkey, RawValue

__all__ = ["Hive", "HiveKey", "open_hive"]

DamageCallback = Callable[[RegistryHiveDamagedError], None]
_T = TypeVar("_T")


class HiveKey:
    """A key of a hive file, read like a ``RawKey`` of the live registry.

    Get one from ``Hive.root`` or ``open_subkey``. It is usable until the hive is closed.

    Attributes:
        path: The path below the root of the hive, ``""`` for the root itself; a name may hold a NUL.
    """

    def __init__(self, file: HiveFile, node: KeyNode, *, path: str, on_damage: DamageCallback) -> None:
        self.path = path
        self._file = file
        self._node = node
        self._on_damage = on_damage
        self._last_listed: KeyNode | None = None

    def info(self) -> KeyInfo:
        """Return the number of subkeys and values the key states and its last write time."""
        return KeyInfo(self._node.subkeys, self._node.values, self._node.written)

    def subkeys(self) -> Iterator[RawSubkey]:
        """Yield each direct subkey with its exact name and last write time.

        Raises:
            RegistryHiveDamagedError: If a subkey, or their list, is damaged and the hive was opened
                without *on_damage*.
            RegistryHandleInvalidError: If the hive is closed.
        """
        for node in self._subkey_nodes(self._on_damage):
            self._last_listed = node
            yield RawSubkey(node.name, node.written)

    def values(self) -> Iterator[RawValue]:
        """Yield each value with its exact name, its stored bytes and its stored type.

        Raises:
            RegistryHiveDamagedError: If a value, or their list, is damaged and the hive was opened
                without *on_damage*.
            RegistryHandleInvalidError: If the hive is closed.
        """
        offsets = self._attempt(lambda: self._file.value_offsets(self._node), self._on_damage)
        if offsets is None:
            return
        if len(offsets) != self._node.values:
            self._on_damage(self._damage(f"the key counts {self._node.values} values, its list has room for {len(offsets)}"))
        seen: set[int] = set()
        data_read = 0
        for offset in offsets:
            value = self._attempt(partial(self._value, offset, seen), self._on_damage)
            if value is None:
                continue
            data_read += len(value.data)
            if data_read > self._file.size:
                # Only values that share their data get here. Without this limit a small file could
                # make a listing run for days.
                self._on_damage(self._damage("the values hold more data than the file"))
                return
            yield value

    def open_subkey(self, name: str) -> "HiveKey":
        r"""Open a subkey by the exact name ``subkeys()`` gave, or by a ``\``-separated path below this key.

        As in Windows the case does not matter; a name equal in case is preferred. ``/`` is an
        ordinary character of a key name here. A registry link is opened itself; its target is the
        value ``SymbolicLinkValue``.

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
        return HiveKey(self._file, node, path=path, on_damage=self._on_damage)

    def _find(self, name: str, path: str) -> KeyNode:
        damage: list[RegistryHiveDamagedError] = []
        folded = _upper(name)
        similar: KeyNode | None = None
        for node in self._subkey_nodes(damage.append):
            if node.name == name:
                return node
            if similar is None and _upper(node.name) == folded:
                similar = node
        if similar is not None:
            return similar
        if damage:
            raise damage[0]
        raise RegistryKeyNotFoundError(f"registry key not found: {printable(path)}")

    def _subkey_nodes(self, report: DamageCallback) -> Iterator[KeyNode]:
        """Yield the record of each subkey and hand each damaged place to *report*."""
        seen: set[int] = set()
        for offset in self._subkey_offsets(report):
            node = self._attempt(partial(self._subkey, offset, seen), report)
            if node is not None:
                yield node

    def _subkey_offsets(self, report: DamageCallback) -> Iterator[int]:
        lists = self._attempt(lambda: self._file.subkey_lists(self._node), report)
        if lists is None:
            return
        listed = 0
        is_intact = True
        seen: set[int] = set()
        for list_offset in lists:
            offsets = self._attempt(partial(self._part_of_list, list_offset, seen), report)
            if offsets is None:
                is_intact = False
                continue
            listed += len(offsets)
            yield from offsets
        if is_intact and listed != self._node.subkeys:
            report(self._damage(f"the key counts {self._node.subkeys} subkeys, its list holds {listed}"))

    # Each of the three reads one record once: a damaged file may name the same one again and again,
    # and a walk would then never end.

    def _part_of_list(self, offset: int, seen: set[int]) -> tuple[int, ...]:
        self._refuse_repeated(offset, seen, "a list of subkeys")
        return self._file.subkey_offsets(offset)

    def _subkey(self, offset: int, seen: set[int]) -> KeyNode:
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

    def _value(self, offset: int, seen: set[int]) -> RawValue:
        self._refuse_repeated(offset, seen, "a value")
        return self._file.value(offset)

    @staticmethod
    def _refuse_repeated(offset: int, seen: set[int], what: str) -> None:
        if offset in seen:
            raise damaged(offset, f"{what} is listed twice")
        seen.add(offset)

    def _attempt(self, read: Callable[[], _T], report: DamageCallback) -> _T | None:
        """Return what *read* gives; hand damage to *report*, naming the key, and return ``None``."""
        try:
            return read()
        except RegistryHiveDamagedError as error:
            located = _located(error, self.path)
        report(located)
        return None

    def _damage(self, what: str) -> RegistryHiveDamagedError:
        return _located(damaged(self._node.offset, what), self.path)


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
        self.root = HiveKey(file, root, path="", on_damage=on_damage)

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
    where = f"registry key {printable(path)}" if path else "the root key"
    located = RegistryHiveDamagedError(f"the registry hive is damaged in {where}: {error}", offset=error.offset)
    located.__cause__ = error.__cause__
    return located


def _upper(name: str) -> str:
    """Return the name for comparing without case: character by character, as Windows does."""
    return "".join(upper if len(upper := char.upper()) == 1 else char for char in name)
