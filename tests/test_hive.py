"""The hive file reader, over hive files the builder writes; ``test_raw_windows.py`` uses real ones."""

import contextlib
import errno
import io
import os
import pickle
import random
import struct
import tracemalloc
from collections.abc import Callable
from pathlib import Path
from typing import BinaryIO, cast

import pytest
from hive_builder import BASE, NOWHERE, SEGMENT, HiveBuilder, HiveImage, K, RawCells, V

from lib_registry import (
    HiveKey,
    KeyInfo,
    RawSubkey,
    RawValue,
    RegistryHandleInvalidError,
    RegistryHiveDamagedError,
    RegistryHiveError,
    RegistryKeyError,
    RegistryKeyNotFoundError,
    RegistryNativeError,
    open_hive,
)
from lib_registry._helpers import printable
from lib_registry._regf import HiveFile

pytestmark = pytest.mark.os_agnostic

VALUES = [
    V("", b"a\0\0\0", 1),
    V("short dword", b"\x01\x02", 4),
    V("four", b"\x01\x02\x03\x04", 4),
    V("inner nul", "abc\0hidden\0".encode("utf-16-le"), 1),
    V("odd length", b"a\0b\0c\0x", 1),
    V("no data", b"", 3),
    V("nul\0name", b"\0\0", 1),
    V("Gr\u00f6\u00dfe", b"latin", 3),
    V("\u4e2d\ud800x", b"wide", 3),
    V("unknown type", b"\x00\xff", 0xFFFF0012),
]
Save = Callable[[HiveImage], Path]
#: More than the longest list of subkeys needs.
LONGEST_LIST_CELL = 524_296


@pytest.fixture
def save(tmp_path: Path) -> Save:
    def write(image: HiveImage) -> Path:
        path = tmp_path / "test.hiv"
        path.write_bytes(image.data)
        return path

    return write


def family() -> K:
    """A root with three keys; the middle one has a value and a subkey of its own."""
    middle = K("bravo", [V("v", b"12345678")], [K("inner")], written=77)
    return K("ROOT", [V("one", b"1"), V("two", b"22222222"), V("three", b"3")], [K("alpha"), middle, K("charlie")], written=5)


def walk(key: HiveKey) -> dict[str, list[str]]:
    """Every key below *key* with the names of its values, opened one listed name at a time."""
    found = {key.path: [value.name for value in key.values()]}
    for subkey in key.subkeys():
        with key.open_subkey(subkey.name) as child:
            found |= walk(child)
    return found


def test_values_come_back_byte_for_byte_with_their_type_and_full_name(save: Save) -> None:
    with open_hive(save(HiveBuilder().build(K("ROOT", VALUES)))) as hive:
        assert list(hive.root.values()) == [RawValue(value.name, value.data, value.reg_type) for value in VALUES]


@pytest.mark.parametrize("size", [5, 16343, 16344, 16345, 2 * 16344, 2 * 16344 + 1, 200_000])
@pytest.mark.parametrize("minor", [3, 4, 5, 6])
def test_a_value_of_any_size_is_read_whole(save: Save, minor: int, size: int) -> None:
    data = (b"db" + bytes(range(251)) * 800)[:size]
    with open_hive(save(HiveBuilder(minor=minor).build(K("ROOT", [V("big", data)])))) as hive:
        assert [value.data for value in hive.root.values()] == [data]


@pytest.mark.parametrize("index", ["li", "lf", "lh", "ri"])
def test_subkeys_are_listed_from_every_kind_of_list(save: Save, index: str) -> None:
    names = ["Alpha", "nul\0key", "\u4e2d\ud800", "delta", "echo"]
    root = K("ROOT", subkeys=[K(name, written=number) for number, name in enumerate(names)], index=index)
    with open_hive(save(HiveBuilder().build(root))) as hive:
        assert list(hive.root.subkeys()) == [RawSubkey(name, number) for number, name in enumerate(names)]


def test_info_gives_the_stored_counts_and_the_write_time(save: Save) -> None:
    with open_hive(save(HiveBuilder().build(family()))) as hive:
        assert hive.root.info() == KeyInfo(3, 3, 5)
        assert hive.root.open_subkey("bravo").info() == KeyInfo(1, 1, 77)


def test_a_walk_reaches_every_key_and_paths_start_below_the_root(save: Save) -> None:
    with open_hive(save(HiveBuilder().build(family()))) as hive:
        assert walk(hive.root) == {"": ["one", "two", "three"], "alpha": [], "bravo": ["v"], "bravo\\inner": [], "charlie": []}


def test_a_subkey_is_opened_by_path_and_in_any_case(save: Save) -> None:
    with open_hive(save(HiveBuilder().build(family()))) as hive:
        assert hive.root.open_subkey("BRAVO\\Inner").path == "BRAVO\\Inner"


def test_the_exact_name_wins_over_one_in_another_case(save: Save) -> None:
    root = K("ROOT", subkeys=[K("NAME", written=1), K("name", written=2)])
    with open_hive(save(HiveBuilder().build(root))) as hive:
        assert hive.root.open_subkey("name").info().last_modified_win_timestamp == 2


def test_two_listed_keys_of_one_name_are_each_opened_in_a_walk(save: Save) -> None:
    root = K("ROOT", subkeys=[K("same", written=1), K("same", written=2)])
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(HiveBuilder().build(root)), on_damage=found.append) as hive:
        opened = [hive.root.open_subkey(subkey.name).info().last_modified_win_timestamp for subkey in hive.root.subkeys()]
    assert opened == [1, 2]
    # A caller that lists first and opens later gets one of them twice, so it must hear about it.
    assert ["the name of the one before" in str(error) for error in found] == [True]


@pytest.mark.parametrize(("stored", "asked"), [("adm\u0131n", "ADMIN"), ("\u017fys", "SYS"), ("\U00010428", "\U00010400")])
def test_letters_windows_keeps_apart_are_not_taken_for_each_other(save: Save, stored: str, asked: str) -> None:
    with open_hive(save(HiveBuilder().build(K("ROOT", subkeys=[K(stored)])))) as hive, pytest.raises(RegistryKeyNotFoundError):
        hive.root.open_subkey(asked)


def test_a_registry_link_is_an_ordinary_key(save: Save) -> None:
    link = K("link", [V("SymbolicLinkValue", b"\\\0A\0", 6)], flags=0x10)
    with open_hive(save(HiveBuilder().build(K("ROOT", subkeys=[link])))) as hive:
        assert [value.name for value in hive.root.open_subkey("link").values()] == ["SymbolicLinkValue"]


@pytest.mark.parametrize("name", ["missing", "bravo\\missing", "alpha\\inner"])
def test_a_missing_subkey_is_reported_as_missing(save: Save, name: str) -> None:
    with open_hive(save(HiveBuilder().build(family()))) as hive, pytest.raises(RegistryKeyNotFoundError, match="not found"):
        hive.root.open_subkey(name)


@pytest.mark.parametrize("name", ["", "bravo\\", "\\bravo"])
def test_an_empty_subkey_name_is_refused(save: Save, name: str) -> None:
    with open_hive(save(HiveBuilder().build(family()))) as hive, pytest.raises(RegistryKeyError, match="must not be empty"):
        hive.root.open_subkey(name)


def test_a_key_windows_generates_is_refused_as_in_the_live_registry(save: Save) -> None:
    root = K("ROOT", subkeys=[K("009", flags=0x40)])
    with open_hive(save(HiveBuilder().build(root))) as hive, pytest.raises(RegistryNativeError, match="generated by Windows"):
        hive.root.open_subkey("009")


def test_a_closed_hive_refuses_every_read(save: Save) -> None:
    hive = open_hive(save(HiveBuilder().build(family())))
    empty = hive.root.open_subkey("alpha")
    listed = next(hive.root.subkeys()).name
    hive.close()
    hive.close()
    for read in (
        lambda: list(hive.root.values()),
        lambda: list(hive.root.subkeys()),
        lambda: [hive.root.open_subkey(listed)],
        lambda: list(empty.values()),
        lambda: list(empty.subkeys()),
    ):
        with pytest.raises(RegistryHandleInvalidError, match="closed"):
            read()


# --- the file as a whole ---------------------------------------------------------------------------


def test_a_missing_file_is_an_ordinary_file_error(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        open_hive(tmp_path / "none.hiv")


@pytest.mark.parametrize("content", [b"", b"regf", b"MZ" + bytes(8192), b"regf" + bytes(4000)])
def test_a_file_that_is_no_hive_is_refused(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "other.bin"
    path.write_bytes(content)
    with pytest.raises(RegistryHiveError, match="not a registry hive"):
        open_hive(path)


@pytest.mark.parametrize(("major", "minor"), [(1, 2), (1, 7), (2, 5)])
def test_an_unknown_format_version_is_refused(save: Save, major: int, minor: int) -> None:
    image = HiveBuilder().build(family())
    image.put(20, "<II", major, minor)
    with pytest.raises(RegistryHiveError, match=f"version {major}.{minor}"):
        open_hive(save(image))


@pytest.mark.parametrize("file_type", [1, 2, 6])
def test_a_transaction_log_is_refused(save: Save, file_type: int) -> None:
    image = HiveBuilder().build(family())
    image.put(28, "<I", file_type)
    with pytest.raises(RegistryHiveError, match="transaction log"):
        open_hive(save(image))


def test_a_hive_written_completely_needs_no_recovery(save: Save) -> None:
    with open_hive(save(HiveBuilder().build(family()))) as hive:
        assert hive.needs_recovery is False


def test_a_hive_whose_last_write_did_not_finish_says_so(save: Save) -> None:
    image = HiveBuilder().build(family())
    image.put(4, "<I", 8)
    image.seal()
    with open_hive(save(image)) as hive:
        assert hive.needs_recovery is True


def test_a_header_with_a_wrong_checksum_needs_recovery_too(save: Save) -> None:
    image = HiveBuilder().build(family())
    image.put(200, "<I", 1)
    with open_hive(save(image)) as hive:
        assert hive.needs_recovery is True


# --- damage ----------------------------------------------------------------------------------------


def damage_value_signature(image: HiveImage) -> None:
    image.put(image.values["", "two"], "<2s", b"xx")


def damage_value_offset(image: HiveImage) -> None:
    image.put(image.values["", "two"] + 8, "<I", 0x7FFFFFF8)


def damage_value_size(image: HiveImage) -> None:
    image.put(image.values["", "two"] + 4, "<I", 5000)


def damage_value_inline_size(image: HiveImage) -> None:
    image.put(image.values["", "two"] + 4, "<I", 0x80000005)


def damage_value_name_length(image: HiveImage) -> None:
    image.put(image.values["", "two"] + 2, "<H", 0xFFFF)


def damage_value_cell_freed(image: HiveImage) -> None:
    start = image.values["", "two"] - 4
    image.put(start, "<i", -image.get(start, "<i"))


def damage_value_wide_name_cut(image: HiveImage) -> None:
    image.put(image.values["", "two"] + 16, "<H", 0)


def damage_value_larger_than_file(image: HiveImage) -> None:
    image.put(image.values["", "two"] + 4, "<I", 0x7FFFFFFF)


def damage_value_cell_beyond_end(image: HiveImage) -> None:
    image.put(image.values["", "two"] - 4, "<i", -0x10000)


def damage_value_offset_not_aligned(image: HiveImage) -> None:
    value_list = BASE + image.get(image.keys[""] + 40) + 4
    image.put(value_list + 4, "<I", image.get(value_list + 4) + 4)


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        (damage_value_signature, "a value was expected"),
        (damage_value_offset, "outside the file"),
        (damage_value_offset_not_aligned, "outside the file"),
        (damage_value_size, "cut short"),
        (damage_value_larger_than_file, "larger than the file"),
        (damage_value_inline_size, "cannot hold 5 bytes"),
        (damage_value_name_length, "a name is cut short"),
        (damage_value_cell_freed, "marked as free"),
        (damage_value_cell_beyond_end, "beyond the end"),
        (damage_value_wide_name_cut, "a name is cut short"),
    ],
)
def test_a_damaged_value_is_reported_and_the_others_still_come(save: Save, damage: Callable[[HiveImage], None], reason: str) -> None:
    image = HiveBuilder().build(family())
    damage(image)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert [value.name for value in hive.root.values()] == ["one", "three"]
    assert [reason in str(error) for error in found] == [True]


def test_without_a_callback_damage_is_raised(save: Save) -> None:
    image = HiveBuilder().build(family())
    damage_value_signature(image)
    with open_hive(save(image)) as hive, pytest.raises(RegistryHiveDamagedError) as caught:
        list(hive.root.values())
    assert caught.value.offset == image.values["", "two"] - 4
    assert f"0x{caught.value.offset:X}" in str(caught.value)


def damage_key_signature(image: HiveImage) -> None:
    image.put(image.keys["bravo"], "<2s", b"xx")


def damage_key_name_length(image: HiveImage) -> None:
    image.put(image.keys["bravo"] + 72, "<H", 0xFFFF)


def damage_key_offset(image: HiveImage) -> None:
    image.put(image.lists[""] + 4 + 8, "<I", NOWHERE)


def damage_key_parent(image: HiveImage) -> None:
    image.put(image.keys["bravo"] + 16, "<I", 0)


def damage_key_listed_twice(image: HiveImage) -> None:
    image.put(image.lists[""] + 4 + 8, "<I", image.get(image.lists[""] + 4))


def damage_key_is_the_root(image: HiveImage) -> None:
    root = image.keys[""] - 4 - BASE
    image.put(image.lists[""] + 4 + 8, "<I", root)
    image.put(image.keys[""] + 16, "<I", root)


@pytest.mark.parametrize(
    "damage",
    [damage_key_signature, damage_key_name_length, damage_key_offset, damage_key_parent, damage_key_listed_twice, damage_key_is_the_root],
)
def test_a_damaged_subkey_is_reported_and_the_others_still_come(save: Save, damage: Callable[[HiveImage], None]) -> None:
    image = HiveBuilder().build(family())
    damage(image)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert list(walk(hive.root)) == ["", "alpha", "charlie"]
        assert len(found) == 1
        assert hive.root.open_subkey("charlie").path == "charlie"
        with pytest.raises(RegistryHiveDamagedError):
            hive.root.open_subkey("bravo")
    assert len(found) == 1


def test_a_value_listed_twice_is_reported_and_read_once(save: Save) -> None:
    image = HiveBuilder().build(family())
    value_list = BASE + image.get(image.keys[""] + 40) + 4
    image.put(value_list + 4, "<I", image.get(value_list))
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert [value.name for value in hive.root.values()] == ["one", "three"]
    assert len(found) == 1


@pytest.mark.parametrize("count", [0, 2, 4])
def test_a_subkey_count_that_does_not_fit_its_list_is_reported(save: Save, count: int) -> None:
    image = HiveBuilder().build(family())
    image.put(image.keys[""] + 20, "<I", count)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert [subkey.name for subkey in hive.root.subkeys()] == ["alpha", "bravo", "charlie"]
    assert [str(count) in str(error) for error in found] == [True]


def test_a_value_count_beyond_the_list_is_reported_and_the_listed_ones_come(save: Save) -> None:
    image = HiveBuilder().build(K("ROOT", [V("one"), V("two"), V("three")]))
    image.put(image.keys[""] + 36, "<I", 0x10000000)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert [value.name for value in hive.root.values()] == ["one", "two", "three"]
    assert len(found) == 1


def test_one_damaged_part_of_a_split_subkey_list_leaves_the_others(save: Save) -> None:
    root = K("ROOT", subkeys=[K(name) for name in "abcdef"], index="ri")
    image = HiveBuilder().build(root)
    image.put(image.lists[""] + 4 + 4, "<I", image.lists[""] - 4 - BASE)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert [subkey.name for subkey in hive.root.subkeys()] == ["a", "b", "e", "f"]
    assert len(found) == 1


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("fewer segments", "3 segments was expected"),
        ("other record", "3 segments was expected"),
        ("segment too short", "segment of a large value is cut short"),
        ("larger than the file", "larger than the file"),
    ],
)
def test_a_damaged_large_value_is_reported(save: Save, change: str, reason: str) -> None:
    image = HiveBuilder().build(K("ROOT", [V("big", bytes(40_000)), V("next")]))
    value = image.values["", "big"]
    big_data = BASE + image.get(value + 8) + 4
    segment = BASE + image.get(BASE + image.get(big_data + 4) + 4) + 4
    if change == "fewer segments":
        image.put(big_data + 2, "<H", 2)
    elif change == "other record":
        image.put(big_data, "<2s", b"xx")
    elif change == "segment too short":
        image.put(segment - 4, "<i", -16)
    else:
        image.put(value + 4, "<I", 0x7FFFFFFF)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert [value.name for value in hive.root.values()] == ["next"]
    assert [reason in str(error) for error in found] == [True]


def test_a_hive_cut_short_gives_what_is_left(save: Save) -> None:
    image = HiveBuilder().build(K("ROOT", [V("small", b"12345678")], [K("sub")]))
    image.data = image.data[: image.keys["sub"] + 10]
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert [value.name for value in hive.root.values()] == ["small"]
        assert list(hive.root.subkeys()) == []
    assert found


def test_a_damaged_root_key_is_refused_when_opening(save: Save) -> None:
    image = HiveBuilder().build(family())
    image.put(image.keys[""], "<2s", b"xx")
    with pytest.raises(RegistryHiveDamagedError):
        open_hive(save(image))


def test_a_damage_error_survives_pickling_and_is_a_key_error_and_a_hive_error() -> None:
    error = RegistryHiveDamagedError("broken", offset=0x1234)
    copy = pickle.loads(pickle.dumps(error))  # noqa: S301 - its own output
    assert (type(copy), str(copy), copy.offset) == (RegistryHiveDamagedError, "broken", 0x1234)
    assert isinstance(error, RegistryKeyError)
    assert isinstance(error, RegistryHiveError)


def walk_past_damage(key: HiveKey) -> int:
    """Read all that can be read below *key*; return how many keys that were."""
    list(key.values())
    keys = 1
    for subkey in key.subkeys():
        with contextlib.suppress(RegistryNativeError):
            keys += walk_past_damage(key.open_subkey(subkey.name))
    return keys


@pytest.mark.parametrize("seed", range(8))
def test_random_damage_never_hangs_or_raises_anything_else(save: Save, seed: int) -> None:
    pick = random.Random(seed)  # noqa: S311 - damage that is the same in every run
    children = [K(f"key{number}", [V(f"v{index}", bytes(index * 3)) for index in range(5)], [K("a"), K("b")]) for number in range(20)]
    clean = HiveBuilder().build(K("ROOT", subkeys=children, index="ri")).data
    kept: list[int] = []
    for _ in range(40):
        image = HiveImage(bytearray(clean))
        for _ in range(12):
            image.data[pick.randrange(BASE, len(clean))] = pick.randrange(256)
        with contextlib.suppress(RegistryHiveDamagedError), open_hive(save(image), on_damage=lambda _: None) as hive:
            kept.append(walk_past_damage(hive.root))
    assert max(kept) <= 61
    assert sum(kept) > 40 * 30


@pytest.mark.parametrize("name", ["", "alpha\\inner", "\\"])
def test_a_stored_key_name_windows_cannot_have_is_damage(save: Save, name: str) -> None:
    # Opened by its listed name, such a key would lead to another one.
    root = K("ROOT", subkeys=[K("alpha", subkeys=[K("inner")]), K(name)])
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(HiveBuilder().build(root)), on_damage=found.append) as hive:
        assert [subkey.name for subkey in hive.root.subkeys()] == ["alpha"]
    assert len(found) == 1


@pytest.mark.parametrize("size", [-4, -8, -12])
def test_a_value_list_without_room_for_its_values_is_reported(save: Save, size: int) -> None:
    image = HiveBuilder().build(family())
    image.put(BASE + image.get(image.keys[""] + 40), "<i", size)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert len(list(hive.root.values())) == (1 if size == -8 else 0)
    assert len(found) == 1


def test_a_record_in_a_huge_cell_costs_only_its_own_size(save: Save) -> None:
    image = HiveBuilder().build(K("ROOT", [V("small", b"12345678"), V("filler", bytes(4_000_000))]))
    # The cell of the record, and that of its data, now claim the rest of the file.
    data = BASE + image.get(image.values["", "small"] + 8)
    for cell in (image.values["", "small"] - 4, data):
        image.put(cell, "<i", -((len(image.data) - cell) // 8 * 8))
    with open_hive(save(image)) as hive:
        values = hive.root.values()
        tracemalloc.start()
        try:
            first = next(values)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert first == RawValue("small", b"12345678", 3)
    assert peak < 1_000_000


def test_a_key_without_subkeys_may_name_a_place_that_holds_no_list(save: Save) -> None:
    image = HiveBuilder().build(K("ROOT", subkeys=[K("alpha", [V("v", b"12345678")])]))
    image.put(image.keys["alpha"] + 28, "<I", image.get(image.keys["alpha"] + 40))
    with open_hive(save(image)) as hive:
        assert list(hive.root.open_subkey("alpha").subkeys()) == []


def test_a_root_that_windows_would_generate_is_damage(save: Save) -> None:
    with pytest.raises(RegistryHiveDamagedError, match="root"):
        open_hive(save(HiveBuilder().build(K("ROOT", flags=0x40))))


def chain_of(levels: int) -> HiveImage:
    cells = RawCells()
    root = above = cells.key()
    for _ in range(levels):
        below = cells.key("k", parent=above)
        cells.put(above + 4 + 20, "<I", 1)
        cells.put(above + 4 + 28, "<I", cells.leaf(below))
        above = below
    return cells.image(root)


def test_keys_nested_deeper_than_windows_allows_are_damage(save: Save) -> None:
    with open_hive(save(chain_of(512))) as hive:
        assert len(walk(hive.root)) == 513
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(chain_of(3000)), on_damage=found.append) as hive:
        assert len(walk(hive.root)) == 513
    assert ["512 levels" in str(error) for error in found] == [True]


def test_a_damage_message_stays_short_and_printable_for_any_name(save: Save) -> None:
    name = "n\0" + "x" * 60_000
    image = HiveBuilder().build(K("ROOT", subkeys=[K(name, [V("v")])]))
    image.put(image.values[name, "v"], "<2s", b"xx")
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert list(hive.root.open_subkey(name).values()) == []
    assert "n\\x00xx" in str(found[0])
    assert len(str(found[0])) < 1000


# --- files whose records overlap, so that a small one could cost a lot of work ---------------------


def bytes_read(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The size of every record part read from here on."""
    sizes: list[int] = []
    original = HiveFile._bytes  # pyright: ignore[reportPrivateUsage]

    def counting(self: HiveFile, start: int, size: int, *, record: int) -> bytes:
        sizes.append(size)
        return original(self, start, size, record=record)

    monkeypatch.setattr(HiveFile, "_bytes", counting)
    return sizes


def broken_values_sharing_a_large_one() -> HiveImage:
    """Each value reads 60 segments before it meets the broken last one."""
    cells = RawCells()
    segment = cells.add(bytes(SEGMENT))
    data = cells.add(struct.pack("<2sHI", b"db", 60, cells.offsets(*[segment] * 59, NOWHERE)))
    cells.add(bytes(SEGMENT * 60))
    values = [cells.value(SEGMENT * 60, data) for _ in range(200)]
    return cells.image(cells.key(values=(200, cells.offsets(*values))))


def values_with_overlapping_names() -> HiveImage:
    cells = RawCells()
    first = len(cells.data)
    for _ in range(1000):
        cells.data += struct.pack("<i2sHII", -65568, b"vk", 65534, 0x80000000, 0)
    cells.data += struct.pack("<iI", -65568, 0) + bytes(70_000)
    return cells.image(cells.key(values=(1000, cells.offsets(*(first + 16 * number for number in range(1000))))))


def overlapping_lists_of_subkeys() -> HiveImage:
    cells = RawCells()
    count = 500
    first = len(cells.data)
    size = -((8 + 4 * count + 7) // 8 * 8)
    for _ in range(count):
        cells.data += struct.pack("<i2sH", size, b"li", count)
    cells.data += bytes(8 * count)
    index = cells.leaf(*(first + 8 * number for number in range(count)), kind=b"ri")
    return cells.image(cells.key(subkeys=(5, index)))


def parts_without_entries(signature: bytes) -> HiveImage:
    """A split list whose parts claim the longest cell and yield no subkey at all."""
    cells = RawCells()
    first = len(cells.data)
    for _ in range(1000):
        cells.data += struct.pack("<i2sH", -LONGEST_LIST_CELL, signature, 0)
    cells.data += bytes(LONGEST_LIST_CELL)
    index = cells.leaf(*(first + 8 * number for number in range(1000)), kind=b"ri")
    return cells.image(cells.key(subkeys=(5, index)))


def broken_parts() -> HiveImage:
    return parts_without_entries(b"xx")


def empty_parts() -> HiveImage:
    return parts_without_entries(b"li")


ATTACKS = [broken_values_sharing_a_large_one, values_with_overlapping_names, overlapping_lists_of_subkeys, broken_parts, empty_parts]


@pytest.mark.parametrize("build", ATTACKS)
def test_overlapping_records_cost_about_one_reading_of_the_file(save: Save, monkeypatch: pytest.MonkeyPatch, build: Callable[[], HiveImage]) -> None:
    image = build()
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        read = bytes_read(monkeypatch)
        for _ in hive.root.values():
            pass
        for _ in hive.root.subkeys():
            pass
    assert sum(read) < 2.5 * len(image.data)
    assert ["more than the file holds" in str(error) for error in found].count(True) == 1
    assert "more than the file holds" in str(found[-1])


def test_looking_for_forgotten_subkeys_counts_as_work_too(save: Save, monkeypatch: pytest.MonkeyPatch) -> None:
    cells = RawCells()
    empty_list = cells.add(struct.pack("<2sH", b"li", 0) + bytes(LONGEST_LIST_CELL))
    root = cells.key()
    keys = [cells.key(f"k{number}", parent=root, subkeys=(0, empty_list)) for number in range(100)]
    cells.put(root + 4 + 20, "<I", len(keys))
    cells.put(root + 4 + 28, "<I", cells.leaf(*keys))
    image = cells.image(root)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        read = bytes_read(monkeypatch)
        for subkey in hive.root.subkeys():
            assert list(hive.root.open_subkey(subkey.name).subkeys()) == []
    assert sum(read) < 6 * len(image.data)
    assert "the keys share" in str(found[-1])


@pytest.mark.parametrize("of_values", [True, False])
def test_keys_opened_beforehand_share_the_limit_of_the_walk(save: Save, monkeypatch: pytest.MonkeyPatch, *, of_values: bool) -> None:
    cells = RawCells()
    root = cells.key()
    if of_values:
        values = cells.offsets(cells.value(500_000, cells.add(struct.pack("<2sHI", b"db", 31, cells.offsets(*[cells.add(bytes(SEGMENT))] * 31)))))
        cells.add(bytes(500_000))
        keys = [cells.key(f"k{number}", parent=root, values=(1, values)) for number in range(100)]
    else:
        empty_list = cells.add(struct.pack("<2sH", b"li", 0) + bytes(LONGEST_LIST_CELL))
        keys = [cells.key(f"k{number}", parent=root, subkeys=(0, empty_list)) for number in range(100)]
    cells.put(root + 4 + 20, "<I", len(keys))
    cells.put(root + 4 + 28, "<I", cells.leaf(*keys))
    image = cells.image(root)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        opened = [hive.root.open_subkey(subkey.name) for subkey in hive.root.subkeys()]
        assert (len(opened), found) == (100, [])
        read = bytes_read(monkeypatch)
        for key in opened:
            assert len(list(key.values() if of_values else key.subkeys())) <= 1
    assert sum(read) < 6 * len(image.data)
    assert "the keys share" in str(found[-1])


def test_a_damage_message_never_escapes_a_whole_long_name(save: Save, monkeypatch: pytest.MonkeyPatch) -> None:
    lengths: list[int] = []

    def recording(path: str) -> str:
        lengths.append(len(path))
        return printable(path)

    name = "x" * 60_000
    image = HiveBuilder().build(K("ROOT", subkeys=[K(name, [V("v")])]))
    image.put(image.values[name, "v"], "<2s", b"xx")
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        key = hive.root.open_subkey(name)
        monkeypatch.setattr("lib_registry.hive.printable", recording)
        assert list(key.values()) == []
    assert len(found) == 1
    assert max(lengths) <= 1000


def test_a_failed_search_raises_the_first_damage_it_met(save: Save) -> None:
    image = HiveBuilder().build(K("ROOT", subkeys=[K("a"), K("b"), K("c")]))
    for name in ("a", "c"):
        image.put(image.keys[name], "<2s", b"xx")
    with open_hive(save(image)) as hive, pytest.raises(RegistryHiveDamagedError) as caught:
        hive.root.open_subkey("missing")
    assert caught.value.offset == image.keys["a"] - 4


def test_a_place_outside_the_file_is_called_that_each_time(save: Save) -> None:
    cells = RawCells()
    image = cells.image(cells.key(values=(2, cells.offsets(0x10000000, 0x10000000))))
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        assert list(hive.root.values()) == []
    assert ["outside the file" in str(error) for error in found] == [True, True]


def test_a_key_that_claims_a_large_cell_is_read_only_as_far_as_needed(save: Save, monkeypatch: pytest.MonkeyPatch) -> None:
    cells = RawCells()
    root = cells.key()
    cells.add(bytes(1_000_000))
    cells.put(root, "<i", -1_000_000)
    path = save(cells.image(root))
    read = bytes_read(monkeypatch)
    with open_hive(path) as hive:
        assert list(hive.root.values()) == []
    assert 0 < sum(read) < 100_000


def test_a_search_among_overlapping_lists_keeps_one_error_not_all(save: Save) -> None:
    with open_hive(save(overlapping_lists_of_subkeys())) as hive:
        tracemalloc.start()
        try:
            with pytest.raises(RegistryHiveDamagedError):
                hive.root.open_subkey("x")
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert peak < 500_000


def test_keys_that_share_their_values_cannot_multiply_the_file_in_a_walk(save: Save) -> None:
    cells = RawCells()
    values = cells.offsets(*(cells.value(16_000, cells.add(bytes(16_000))) for _ in range(12)))
    root = cells.key()
    keys = [cells.key(f"k{number}", parent=root, values=(12, values)) for number in range(200)]
    cells.put(root + 4 + 20, "<I", len(keys))
    cells.put(root + 4 + 28, "<I", cells.leaf(*keys))
    image = cells.image(root)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        read = 0
        for subkey in hive.root.subkeys():
            read += sum(len(value.data) for value in hive.root.open_subkey(subkey.name).values())
        assert 2 * len(image.data) < read < 5 * len(image.data)
        # The limit is for a walk; listing one key again is the caller's choice.
        first = hive.root.open_subkey("k0")
        assert [sum(1 for _ in first.values()) for _ in range(20)] == [12] * 20
    assert ["the keys share" in str(error) for error in found].count(True) >= 1


def test_listing_the_same_keys_again_and_again_is_allowed(save: Save) -> None:
    image = HiveBuilder().build(K("ROOT", [V("big", bytes(300_000))], [K("a"), K("b")]))
    with open_hive(save(image)) as hive:
        assert [(len(list(hive.root.values())), len(list(hive.root.subkeys()))) for _ in range(20)] == [(1, 2)] * 20


def test_a_file_filled_with_records_is_read_whole(save: Save) -> None:
    """Records that do not overlap stay below every limit, however full the file is."""
    values = [V(f"value {number}", bytes(100)) for number in range(3000)]
    keys = [K(f"key {number}") for number in range(3000)]
    for index in ("lh", "ri"):
        with open_hive(save(HiveBuilder().build(K("ROOT", values, keys, index=index)))) as hive:
            assert (len(list(hive.root.values())), len(list(hive.root.subkeys()))) == (3000, 3000)


def test_the_longest_possible_list_of_subkeys_is_read(save: Save) -> None:
    cells = RawCells()
    index = cells.leaf(*[NOWHERE] * 0xFFFF)
    found = 0

    def count(_: RegistryHiveDamagedError) -> None:
        nonlocal found
        found += 1

    with open_hive(save(cells.image(cells.key(subkeys=(0xFFFF, index)))), on_damage=count) as hive:
        assert list(hive.root.subkeys()) == []
    assert found == 0xFFFF


def test_values_that_share_their_data_cannot_multiply_the_file(save: Save) -> None:
    size = 200_000
    image = HiveBuilder().build(K("ROOT", [V("big", bytes(size)), *(V(f"v{number}", b"12345678") for number in range(50))]))
    where = image.get(image.values["", "big"] + 8)
    for number in range(50):
        image.put(image.values["", f"v{number}"] + 4, "<II", size, where)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(save(image), on_damage=found.append) as hive:
        read = sum(len(value.data) for value in hive.root.values())
    assert read <= len(image.data)
    assert len(found) == 1


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[BinaryIO]:
    """Every file opened from here on, to see whether it is closed again."""
    files: list[BinaryIO] = []

    class DiskPath:
        def __init__(self, path: Path) -> None:
            self.path = path

        def open(self, mode: str, buffering: int = -1) -> BinaryIO:
            assert (mode, buffering) == ("rb", 0)
            files.append(FailingDisk(self.path))
            return files[-1]

    monkeypatch.setattr("lib_registry._regf.Path", DiskPath)
    return files


class FailingDisk(io.BufferedReader):
    """A file on a disk that can no longer be read behind the first 128 KiB."""

    def __init__(self, path: Path) -> None:
        super().__init__(io.FileIO(path))

    def read(self, size: int | None = -1, /) -> bytes:
        if self.tell() >= 128 * 1024:
            raise OSError(errno.EIO, "Input/output error")
        return super().read(size)


def test_a_disk_error_is_damage_and_names_its_cause(save: Save, opened: list[BinaryIO]) -> None:
    path = save(HiveBuilder().build(K("ROOT", [V("near", b"12345678")], [K("far", [V("filler", bytes(200_000))])])))
    found: list[RegistryHiveDamagedError] = []
    with open_hive(path, on_damage=found.append) as hive:
        assert [value.name for value in hive.root.values()] == ["near"]
        assert list(hive.root.subkeys()) == []
    assert opened[0].closed
    assert ["cannot be read" in str(error) for error in found] == [True]
    assert isinstance(found[0].__cause__, OSError)


def test_a_bad_place_on_the_disk_costs_only_the_records_in_it(save: Save, monkeypatch: pytest.MonkeyPatch) -> None:
    image = HiveBuilder().build(K("ROOT", [V(f"v{number}", b"12345678") for number in range(5000)]))
    bad = range(100_000, 101_024)
    tries: list[int] = []

    class BadPlace(io.FileIO):
        def read(self, size: int | None = -1, /) -> bytes:
            start = self.tell()
            if start < bad.stop and start + (size or 0) > bad.start:
                tries.append(size or 0)
                raise OSError(errno.EIO, "Input/output error")
            return super().read(size) or b""

    class DiskPath:
        def __init__(self, path: Path) -> None:
            self.path = path

        def open(self, mode: str, buffering: int = -1) -> BinaryIO:
            return cast("BinaryIO", BadPlace(self.path))

    path = save(image)
    monkeypatch.setattr("lib_registry._regf.Path", DiskPath)
    found: list[RegistryHiveDamagedError] = []
    with open_hive(path, on_damage=found.append) as hive:
        names = {value.name for value in hive.root.values()}
    assert len(names) + len(found) == 5000
    assert len(found) < 40
    # The whole block is tried once, then only the records themselves.
    assert [size > 1000 for size in tries].count(True) == 1
    starts = {place - 4 for place in image.values.values()} | {BASE + image.get(place + 8) for place in image.values.values()}
    assert {error.offset for error in found} <= starts


def test_a_refused_file_is_closed_again(save: Save, opened: list[BinaryIO]) -> None:
    no_hive = HiveImage(bytearray(8192))
    no_root = HiveBuilder().build(family())
    no_root.put(no_root.keys[""], "<2s", b"xx")
    for image in (no_hive, no_root):
        with pytest.raises(RegistryHiveError):
            open_hive(save(image))
    assert [file.closed for file in opened] == [True, True]


def test_a_file_cut_short_while_it_is_open_is_damage(save: Save) -> None:
    path = save(HiveBuilder().build(K("ROOT", [V("big", bytes(400_000))])))
    with open_hive(path) as hive:
        os.truncate(path, 300_000)
        with pytest.raises(RegistryHiveDamagedError, match="ends early"):
            list(hive.root.values())


def test_what_lies_behind_the_stated_size_is_not_read(save: Save) -> None:
    # Windows leaves old records behind the end of a hive that became smaller.
    image = HiveBuilder().build(K("ROOT", subkeys=[K("inside")]))
    old = len(image.data) - BASE
    image.data += bytes(4096)
    cell = image.keys["inside"] - 4
    image.data[BASE + old : BASE + old + 88] = image.data[cell : cell + 88]
    image.put(image.lists[""] + 4, "<I", old)
    with open_hive(save(image)) as hive, pytest.raises(RegistryHiveDamagedError, match="outside the file"):
        list(hive.root.subkeys())


@pytest.mark.parametrize("wanted", [0, 0xFFFFFFFF])
def test_the_two_checksums_windows_never_stores_are_replaced(save: Save, wanted: int) -> None:
    image = HiveBuilder().build(family())
    checksum = image.get(508)
    image.put(200, "<I", checksum ^ wanted)
    image.put(508, "<I", {0: 1, 0xFFFFFFFF: 0xFFFFFFFE}[wanted])
    with open_hive(save(image)) as hive:
        assert hive.needs_recovery is False


def peak_of_listing(path: Path) -> int:
    with open_hive(path) as hive:
        tracemalloc.start()
        try:
            count = sum(1 for _ in hive.root.values())
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
    assert count
    return peak


def test_memory_does_not_grow_with_the_file(save: Save) -> None:
    def hive_of(count: int) -> Path:
        return save(HiveBuilder().build(K("ROOT", [V(f"v{number}", bytes(16_000)) for number in range(count)])))

    def hive_of_small_values(count: int) -> Path:
        cells = RawCells()
        values = [cells.value(0x80000000, 0) for _ in range(count)]
        return save(cells.image(cells.key(values=(count, cells.offsets(*values)))))

    # The blocks of the file kept take 4 MiB.
    assert peak_of_listing(hive_of_small_values(300_000)) < 6_500_000
    peak_of_listing(hive_of(10))
    small = peak_of_listing(hive_of(700))
    large = peak_of_listing(hive_of(2100))
    assert large < small * 1.2
