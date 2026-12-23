"""The raw reader: exact names, exact bytes, typed refusals. Runs on every platform against a fake."""

import copy
import pickle
import sys

import pytest
from fake_native import DENIED, PREDEFINED_HANDLE, FakeKey, FakeNativeRegistry

import lib_registry
from lib_registry import RawSubkey, RawValue, open_raw_key

HKLM = "\\Registry\\Machine"
ODD_VALUES = [
    ("", 1, b"a\0\0\0"),
    ("short dword", 4, b"\x01\x02"),
    ("inner nul", 1, "abc\0hidden\0".encode("utf-16-le")),
    ("odd length", 1, b"a\0b\0c\0x"),
    ("no data", 3, b""),
    ("nul\0name", 1, b"\0\0"),
    ("lone \ud800 surrogate", 1, b"\0\0"),
    ("unknown type", 0xFFFF0012, b"\x00\xff"),
    ("big", 3, bytes(range(256)) * 800),
]


def fake(key: FakeKey) -> FakeNativeRegistry:
    return FakeNativeRegistry({HKLM: FakeKey(subkeys={"K": key})})


@pytest.mark.os_agnostic
def test_values_come_back_with_their_exact_names_types_and_bytes() -> None:
    native = fake(FakeKey(values=list(ODD_VALUES)))

    with open_raw_key("HKLM/K", native=native) as key:
        values = list(key.values())

    assert values == [RawValue(name, data, reg_type) for name, reg_type, data in ODD_VALUES]


@pytest.mark.os_agnostic
def test_subkeys_come_back_with_exact_names_and_write_times() -> None:
    names = {"a": 5, "nul\0key": 7, "slash/key": 133_000_000_000_000_000, "x" * 255: 1}
    native = fake(FakeKey(subkeys={name: FakeKey(written=written) for name, written in names.items()}))

    with open_raw_key("HKLM/K", native=native) as key:
        subkeys = list(key.subkeys())

    assert subkeys == [RawSubkey(name, written) for name, written in names.items()]


@pytest.mark.os_agnostic
def test_info_counts_subkeys_and_values_of_a_key_with_a_class_name() -> None:
    native = fake(FakeKey(values=[("v", 1, b"")], subkeys={"a": FakeKey(), "b": FakeKey()}, written=99))

    with open_raw_key("HKLM/K", native=native) as key:
        assert key.info() == lib_registry.KeyInfo(2, 1, 99)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("name", ["nul\0key", "slash/key", "plain"])
def test_open_subkey_takes_the_exact_name_a_listing_gave(name: str) -> None:
    native = fake(FakeKey(subkeys={name: FakeKey(values=[("v", 1, b"x")])}))

    with open_raw_key("HKLM/K", native=native) as key, key.open_subkey(name) as child:
        assert [value.data for value in child.values()] == [b"x"]
        assert child.path == f"HKEY_LOCAL_MACHINE\\K\\{name}"


@pytest.mark.os_agnostic
def test_open_subkey_opens_a_link_itself_while_the_named_start_key_is_followed() -> None:
    native = fake(FakeKey(subkeys={"link": FakeKey()}))

    with open_raw_key("HKLM/K", native=native) as key, key.open_subkey("link"):
        pass

    assert [(name, link) for name, _access, link in native.opens] == [(HKLM, False), ("K", False), ("link", True)]


@pytest.mark.os_agnostic
def test_a_subkey_is_opened_with_the_access_of_its_parent() -> None:
    native = fake(FakeKey(subkeys={"child": FakeKey()}))

    with open_raw_key("HKLM/K", access=0x119, native=native) as key, key.open_subkey("child"):
        pass

    assert {access for _name, access, _link in native.opens} == {0x119}


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("key", "native_path"),
    [
        ("HKLM", HKLM),
        ("HKEY_USERS", "\\Registry\\User"),
        ("HKCC", "\\Registry\\Machine\\System\\CurrentControlSet\\Hardware Profiles\\Current"),
    ],
)
def test_each_hive_opens_at_its_native_path(key: str, native_path: str) -> None:
    native = FakeNativeRegistry({native_path: FakeKey(values=[("here", 1, b"")])})

    with open_raw_key(key, native=native) as opened:
        assert [value.name for value in opened.values()] == ["here"]


@pytest.mark.os_agnostic
def test_hkcu_opens_the_key_of_the_running_user() -> None:
    native = FakeNativeRegistry({}, current_user=FakeKey(subkeys={"Software": FakeKey(values=[("mine", 1, b"")])}))

    with open_raw_key("HKCU/Software", native=native) as opened:
        assert [value.name for value in opened.values()] == ["mine"]


@pytest.mark.os_agnostic
@pytest.mark.parametrize("key", ["HKCR", "HKPD", "HKDD"])
def test_a_hive_without_a_key_of_its_own_is_refused_by_name(key: str) -> None:
    with pytest.raises(lib_registry.RegistryHKeyError, match="has no key of its own"):
        open_raw_key(key, native=FakeNativeRegistry({}))


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (DENIED, lib_registry.RegistryKeyAccessDeniedError),
        (0xC0000034, lib_registry.RegistryKeyNotFoundError),
        (0xC000003A, lib_registry.RegistryKeyNotFoundError),
        (0xC000017C, lib_registry.RegistryKeyNotFoundError),
        (0xC0000008, lib_registry.RegistryHandleInvalidError),
        (0xC000009A, lib_registry.RegistryNativeError),
    ],
)
def test_a_refused_subkey_raises_the_typed_error_naming_the_key(status: int, expected: type[Exception]) -> None:
    native = fake(FakeKey(subkeys={"nul\0sub": FakeKey(open_status=status)}))

    with open_raw_key("HKLM/K", native=native) as key, pytest.raises(expected) as caught:
        key.open_subkey("nul\0sub")

    assert "HKEY_LOCAL_MACHINE\\K\\nul\\x00sub" in str(caught.value)


@pytest.mark.os_agnostic
def test_an_undescribed_status_is_carried_by_the_error() -> None:
    native = fake(FakeKey())
    native.query_status = 0xC000009A

    with open_raw_key("HKLM/K", native=native) as key, pytest.raises(lib_registry.RegistryNativeError, match="0xC000009A") as caught:
        key.info()

    assert caught.value.ntstatus == 0xC000009A


@pytest.mark.os_agnostic
def test_every_handle_is_closed_also_when_a_subkey_is_refused() -> None:
    native = fake(FakeKey(subkeys={"denied": FakeKey(open_status=DENIED)}))

    with pytest.raises(lib_registry.RegistryKeyAccessDeniedError), open_raw_key("HKLM/K", native=native) as key:
        key.open_subkey("denied")
    with pytest.raises(lib_registry.RegistryKeyNotFoundError):
        open_raw_key("HKLM/missing", native=native)

    assert native.open_handles == {}


@pytest.mark.os_agnostic
def test_a_closed_key_is_refused_even_in_the_middle_of_a_listing() -> None:
    native = fake(FakeKey(values=[("a", 1, b""), ("b", 1, b"")]))
    key = open_raw_key("HKLM/K", native=native)
    listing = key.values()
    next(listing)

    key.close()
    key.close()

    with pytest.raises(lib_registry.RegistryHandleInvalidError, match="closed"):
        next(listing)


@pytest.mark.os_agnostic
@pytest.mark.parametrize("name", ["", "x" * 40_000])
def test_a_name_windows_cannot_hold_is_refused_before_the_call(name: str) -> None:
    native = fake(FakeKey())

    with open_raw_key("HKLM/K", native=native) as key, pytest.raises(lib_registry.RegistryKeyError, match="name"):
        key.open_subkey(name)

    assert [opened for opened, _access, _link in native.opens] == [HKLM, "K"]


@pytest.mark.os_posix
def test_without_windows_the_reader_says_so() -> None:
    with pytest.raises(lib_registry.RegistryPlatformError, match=sys.platform):
        open_raw_key("HKLM/SOFTWARE")


@pytest.mark.os_agnostic
@pytest.mark.parametrize(
    ("key", "sub_key"),
    [("HKLM", "K/child"), ("/HKLM/K", "child"), ("HKLM/K/", "/child/"), ("HKLM//K", "child"), (lib_registry.winreg.HKEY_LOCAL_MACHINE, "\\K\\child")],
)
def test_every_spelling_of_the_start_key_opens_it_under_one_path(key: str | int, sub_key: str) -> None:
    native = fake(FakeKey(subkeys={"child": FakeKey(values=[("found", 1, b"")])}))

    with open_raw_key(key, sub_key, native=native) as opened:
        assert [value.name for value in opened.values()] == ["found"]
        assert opened.path == "HKEY_LOCAL_MACHINE\\K\\child"


@pytest.mark.os_agnostic
@pytest.mark.parametrize("listing", ["values", "subkeys"])
def test_a_listing_that_fails_midway_raises_instead_of_ending_early(listing: str) -> None:
    native = fake(FakeKey(values=[("a", 1, b""), ("b", 1, b"")], subkeys={"a": FakeKey(), "b": FakeKey()}))
    native.enumerate_failure = (1, 0xC000017C)

    with open_raw_key("HKLM/K", native=native) as key:
        entries = key.values() if listing == "values" else key.subkeys()
        assert next(entries).name == "a"
        with pytest.raises(lib_registry.RegistryKeyNotFoundError):
            next(entries)


@pytest.mark.os_agnostic
def test_info_works_when_the_class_name_does_not_fit_the_buffer() -> None:
    native = fake(FakeKey(values=[("v", 1, b"")], written=99, class_name="c" * 3000))

    with open_raw_key("HKLM/K", native=native) as key:
        assert key.info() == lib_registry.KeyInfo(0, 1, 99)


@pytest.mark.os_agnostic
def test_the_default_access_asks_only_for_reading_the_64_bit_view() -> None:
    native = fake(FakeKey())

    with open_raw_key("HKLM/K", native=native):
        pass

    wanted = lib_registry.KEY_QUERY_VALUE | lib_registry.KEY_ENUMERATE_SUB_KEYS | lib_registry.KEY_WOW64_64KEY
    assert {access for _name, access, _link in native.opens} == {wanted}


@pytest.mark.os_agnostic
def test_the_32_bit_view_is_refused_with_the_path_to_use_instead() -> None:
    native = fake(FakeKey())

    with pytest.raises(lib_registry.RegistryKeyError, match="WOW6432Node"):
        open_raw_key("HKLM/K", access=lib_registry.KEY_READ | lib_registry.KEY_WOW64_32KEY, native=native)

    assert native.opens == []


@pytest.mark.os_agnostic
def test_a_key_windows_generates_is_refused_and_its_handle_closed() -> None:
    native = fake(FakeKey(subkeys={"009": FakeKey(open_status=PREDEFINED_HANDLE)}))

    with open_raw_key("HKLM/K", native=native) as key:
        with pytest.raises(lib_registry.RegistryNativeError, match="generated by Windows") as caught:
            key.open_subkey("009")
        assert len(native.open_handles) == 1

    assert caught.value.ntstatus == PREDEFINED_HANDLE


@pytest.mark.os_agnostic
def test_one_except_clause_covers_every_key_a_walk_cannot_open() -> None:
    assert issubclass(lib_registry.RegistryNativeError, lib_registry.RegistryKeyError)


@pytest.mark.os_agnostic
def test_the_native_error_survives_a_copy_and_a_process_boundary() -> None:
    error = lib_registry.RegistryNativeError("text", ntstatus=0xC000009A)

    for twin in (copy.copy(error), pickle.loads(pickle.dumps(error))):  # noqa: S301 - our own bytes
        assert (str(twin), twin.ntstatus) == ("text", 0xC000009A)
