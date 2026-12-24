"""Both raw readers against the real registry: the live one, and the one for files Windows saved."""

import ctypes
import os
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from lib_registry import HiveKey, RawKey, RawValue, RegistryKeyNotFoundError, RegistryNativeError, open_hive, open_raw_key, winreg

if sys.platform != "win32":
    pytest.skip("needs the real Windows registry", allow_module_level=True)
assert sys.platform == "win32"  # what a type checker narrows on

NTDLL = ctypes.WinDLL("ntdll")
KEY_ALL_ACCESS = 0xF003F
REG_OPTION_CREATE_LINK = 2
VALUES = [
    ("", 1, b"a\0\0\0"),
    ("short dword", 4, b"\x01\x02"),
    ("inner nul", 1, "abc\0hidden\0".encode("utf-16-le")),
    ("odd length", 1, b"a\0b\0c\0x"),
    ("no data", 3, b""),
    ("nul\0name", 1, b"\0\0"),
    ("unknown type", 0xFFFF0012, b"\x00\xff"),
    ("big", 3, bytes(range(256)) * 800),
]


class UnicodeString(ctypes.Structure):
    _fields_ = (("Length", ctypes.c_uint16), ("MaximumLength", ctypes.c_uint16), ("Buffer", ctypes.c_void_p))


class ObjectAttributes(ctypes.Structure):
    _fields_ = (
        ("Length", ctypes.c_uint32),
        ("Root", ctypes.c_void_p),
        ("Name", ctypes.POINTER(UnicodeString)),
        ("Attributes", ctypes.c_uint32),
        ("Security", ctypes.c_void_p),
        ("Quality", ctypes.c_void_p),
    )


def unicode_string(text: str) -> tuple[UnicodeString, ctypes.Array[ctypes.c_char]]:
    raw = text.encode("utf-16-le", "surrogatepass")
    keep = ctypes.create_string_buffer(raw, len(raw) + 2)
    return UnicodeString(len(raw), len(raw), ctypes.addressof(keep)), keep


def set_value(handle: int, name: str, reg_type: int, data: bytes) -> None:
    text, _keep = unicode_string(name)
    status = NTDLL.NtSetValueKey(ctypes.c_void_p(handle), ctypes.byref(text), 0, ctypes.c_uint32(reg_type), data, len(data))
    assert status == 0, hex(status & 0xFFFFFFFF)


def create_subkey(parent: int, name: str, *, options: int = 0) -> int:
    text, _keep = unicode_string(name)
    attributes = ObjectAttributes(ctypes.sizeof(ObjectAttributes), parent, ctypes.pointer(text), 0x40, None, None)
    created = ctypes.c_void_p()
    status = NTDLL.NtCreateKey(ctypes.byref(created), KEY_ALL_ACCESS, ctypes.byref(attributes), 0, None, options, None)
    assert status == 0, hex(status & 0xFFFFFFFF)
    assert created.value is not None
    return created.value


@pytest.fixture
def planted() -> Iterator[str]:
    """A key with odd values, a subkey with a NUL in its name, and a link to HKCU\\Software."""
    path = f"Software\\lib_registry_raw_test_{uuid.uuid4().hex}"
    children: list[int] = []
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_ALL_ACCESS) as key:
        try:
            for name, reg_type, data in VALUES:
                set_value(int(key), name, reg_type, data)
            children.append(create_subkey(int(key), "nul\0key"))
            set_value(children[0], "inside", 1, b"x")
            children.append(create_subkey(int(key), "link", options=REG_OPTION_CREATE_LINK))
            target = f"\\Registry\\User\\{current_sid()}\\Software"
            set_value(children[1], "SymbolicLinkValue", 6, target.encode("utf-16-le"))
            yield f"HKCU\\{path}"
        finally:
            for child in children:
                NTDLL.NtDeleteKey(ctypes.c_void_p(child))
                NTDLL.NtClose(ctypes.c_void_p(child))
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)


def current_sid() -> str:
    text = UnicodeString()
    status = NTDLL.RtlFormatCurrentUserKeyPath(ctypes.byref(text))
    assert status == 0
    assert text.Buffer is not None
    path = ctypes.string_at(text.Buffer, text.Length).decode("utf-16-le")
    NTDLL.RtlFreeUnicodeString(ctypes.byref(text))
    return path.rsplit("\\", 1)[1]


def test_planted_values_come_back_byte_for_byte(planted: str) -> None:
    with open_raw_key(planted) as key:
        values = {value.name: value for value in key.values()}

    assert values == {name: RawValue(name, data, reg_type) for name, reg_type, data in VALUES}


def test_a_key_with_a_nul_in_its_name_is_listed_and_opened(planted: str) -> None:
    with open_raw_key(planted) as key:
        assert {subkey.name for subkey in key.subkeys()} == {"nul\0key", "link"}
        with key.open_subkey("nul\0key") as hidden:
            assert list(hidden.values()) == [RawValue("inside", b"x", 1)]


def test_a_link_is_read_itself_and_not_the_key_it_points_at(planted: str) -> None:
    with open_raw_key(planted) as key, key.open_subkey("link") as link:
        assert [(value.name, value.reg_type) for value in link.values()] == [("SymbolicLinkValue", 6)]
        assert list(link.subkeys()) == []


def test_info_agrees_with_winreg(planted: str) -> None:
    with open_raw_key(planted) as key, winreg.OpenKey(winreg.HKEY_CURRENT_USER, planted[5:]) as plain:
        assert tuple(key.info()) == winreg.QueryInfoKey(plain)


@pytest.mark.parametrize("hive", ["HKLM", "HKU", "HKCU", "HKCC"])
def test_each_hive_lists_the_subkeys_winreg_lists(hive: str) -> None:
    handle = {"HKLM": winreg.HKEY_LOCAL_MACHINE, "HKU": winreg.HKEY_USERS, "HKCU": winreg.HKEY_CURRENT_USER, "HKCC": winreg.HKEY_CURRENT_CONFIG}[hive]

    with open_raw_key(hive) as key:
        names = {subkey.name for subkey in key.subkeys()}

    assert names == {winreg.EnumKey(handle, index) for index in range(winreg.QueryInfoKey(handle)[0])}


def test_a_missing_key_is_reported_as_missing() -> None:
    with pytest.raises(RegistryKeyNotFoundError):
        open_raw_key("HKCU/Software/lib_registry_no_such_key")


def test_walking_a_thousand_keys_leaves_no_handle_open() -> None:
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.GetProcessHandleCount.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]

    def handles() -> int:
        count = ctypes.c_uint32()
        assert kernel32.GetProcessHandleCount(kernel32.GetCurrentProcess(), ctypes.byref(count))
        return count.value

    before = handles()
    with open_raw_key("HKLM/SOFTWARE/Classes") as key:
        for index, subkey in enumerate(key.subkeys()):
            if index == 1000:
                break
            with key.open_subkey(subkey.name) as child:
                child.info()
    assert handles() - before < 50


def test_a_hive_and_a_path_open_the_same_key_as_one_path() -> None:
    with open_raw_key("HKLM", "SOFTWARE") as split, open_raw_key("HKLM/SOFTWARE") as joined:
        assert split.path == joined.path
        assert split.info() == joined.info()


def test_a_performance_key_windows_generates_is_refused() -> None:
    perflib = "HKLM/SOFTWARE/Microsoft/Windows NT/CurrentVersion/Perflib"
    with open_raw_key(perflib) as key, pytest.raises(RegistryNativeError, match="generated by Windows"):
        key.open_subkey("009")


def records(key: RawKey | HiveKey) -> list[object]:
    """Every record below *key*, both readers alike; the start key's own write time is left out."""
    info = key.info()
    found: list[object] = [info[:2], *key.values()]
    for subkey in key.subkeys():
        with key.open_subkey(subkey.name) as child:
            found += [subkey, records(child)]
    return found


@pytest.fixture
def saved(tmp_path: Path) -> Callable[[str], Path]:
    """Save a key to a hive file as an administrator does it."""
    if not ctypes.WinDLL("shell32").IsUserAnAdmin():
        pytest.skip("only an administrator may save a key to a file")

    def save(key: str) -> Path:
        path = tmp_path / "saved.hiv"
        reg = Path(os.environ["SYSTEMROOT"], "System32", "reg.exe")
        subprocess.run([str(reg), "save", key, str(path), "/y"], check=True, capture_output=True)  # noqa: S603 - fixed program, own key
        return path

    return save


def test_a_saved_key_reads_the_same_from_the_file_as_live(planted: str, saved: Callable[[str], Path]) -> None:
    with open_raw_key(planted) as live, open_hive(saved(planted)) as hive:
        assert records(hive.root) == records(live)
        assert {value.name for value in hive.root.values()} == {name for name, _, _ in VALUES}


@pytest.mark.parametrize(
    "key",
    ["HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Time Zones", "HKLM\\SYSTEM\\CurrentControlSet\\Control\\Nls"],
)
def test_a_key_of_windows_reads_the_same_from_a_saved_file_as_live(key: str, saved: Callable[[str], Path]) -> None:
    with open_raw_key(key) as live, open_hive(saved(key)) as hive:
        assert not hive.needs_recovery
        found = records(hive.root)
        assert found == records(live)
        assert len(found) > 10


def test_a_hive_windows_is_using_is_refused_as_a_file_error() -> None:
    with pytest.raises(PermissionError):
        open_hive(Path(os.environ["SYSTEMROOT"], "System32", "config", "SOFTWARE"))
