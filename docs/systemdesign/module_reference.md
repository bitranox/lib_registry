# Module Reference: lib_registry

## Status

Complete

## Links & References
**Repository:** https://github.com/bitranox/lib_registry
**Related Files:**

* src/lib_registry/registry.py (the `Registry` class)
* src/lib_registry/raw.py (the raw reader)
* src/lib_registry/_ntapi.py (native Windows calls of the raw reader)
* src/lib_registry/hive.py (the hive file reader)
* src/lib_registry/_regf.py (the records of a hive file)
* src/lib_registry/exceptions.py (exception hierarchy)
* src/lib_registry/records.py (`NamedTuple` records)
* src/lib_registry/_helpers.py (key-path helpers)
* src/lib_registry/_winreg_setup.py (winreg / fake_winreg selection, constants, lookup tables)
* src/lib_registry/cli.py (rich-click CLI adapter)
* src/lib_registry/_cli_helpers.py (CLI parsing, walkers, JSON writer)
* src/lib_registry/typed_click.py (strict-typed click decorator wrappers)
* src/lib_registry/__main__.py
* src/lib_registry/__init__.py
* src/lib_registry/__init__conf__.py
* tests/test_cli.py, tests/test_walks.py, tests/test_remote.py, tests/test_metadata.py,
  tests/test_module_entry.py, tests/test_packaging.py, tests/test_platform_markers.py

---

## Problem Statement

Python's built-in `winreg` module provides low-level access to the Windows
registry but requires manual handle management, verbose error handling, and
platform-specific code. `lib_registry` wraps `winreg` (and `fake_winreg` on
non-Windows platforms) with a high-level `Registry` class that provides
connection caching, automatic type detection, recursive operations, and a
cross-platform development experience.

## Solution Overview

* `registry.py` contains the `Registry` class and re-exports, through its
  `__all__`, every name it defined before the 3.1.1 module split, so
  `from lib_registry.registry import ...` written against 3.0 keeps working
  (pinned by `tests/test_public_api.py`).
* `raw.py` holds the raw reader (`open_raw_key`, `RawKey`): the exact stored
  bytes, types and names of the live Windows registry, which `winreg` does not
  give. `_ntapi.py` holds the `ntdll` calls behind the `NativeRegistry`
  protocol, so `raw.py` runs on every platform against a fake.
* `hive.py` holds the hive file reader (`open_hive`, `Hive`, `HiveKey`), which
  gives the same records for a file, on every platform. `_regf.py` reads and
  checks one record at a time. The file is read in blocks, not mapped into
  memory: a disk error under a mapping ends the process. A listed subkey must
  name its parent, so a damaged file cannot send a walk in circles.
* `exceptions.py` holds the exception hierarchy, `records.py` the `NamedTuple`
  records, `_helpers.py` the key-path helpers (including `normalize_separators`
  for forward-slash support).
* `_winreg_setup.py` picks `winreg` on Windows or `fake_winreg` elsewhere and
  holds the `RegData` alias, the `HKEY_*`/`REG_*`/`KEY_*` constants, the named
  winerror constants and the lookup tables.
* `cli.py` provides a rich-click CLI adapter with 18 commands for registry
  operations, delegating to `Registry` methods; `_cli_helpers.py` holds its
  value parsing, the recursive walkers and the streaming JSON writer.
* `__main__.py` delegates to `cli.main()` for `python -m` execution.
* `__init__.py` re-exports the public API for library consumers.
* `__init__conf__.py` holds static metadata constants synced from
  `pyproject.toml` by automation.

---

## Architecture Integration

**Layer Structure** (the import-linter `layers` contract in `pyproject.toml`,
each layer importing only from those below it):
```
cli.py (and __main__.py)
_cli_helpers.py
registry.py | raw.py | hive.py
_regf.py
_helpers.py
records.py
exceptions.py | _winreg_setup.py | _ntapi.py   -> winreg / fake_winreg / ntdll
```

**Data Flow:**
1. Library consumers import `Registry` from `lib_registry` and call methods
   directly. Both `/` and `\` are accepted in key paths.
2. CLI commands parse arguments with rich-click, delegate to `Registry` methods.
3. `resolve_key()` normalizes forward slashes to backslashes, parses hive
   names, and returns (hive_int, sub_key) tuples.
4. `Registry` methods manage cached connections/handles and delegate to
   `winreg` API functions.
5. On non-Windows, `fake_winreg` provides an in-memory simulated registry.

**System Dependencies:**
* `winreg` (stdlib, Windows only) or `fake_winreg` (PyPI, non-Windows)
* `rich_click` for CLI UX
* `rich` for enhanced tracebacks, console output, and table rendering

---

## Core Components

### registry.Registry

* **Purpose:** High-level Windows registry accessor with connection caching,
  handle management, and context manager with proper cleanup.
* **Key features:**
  - Connection caching by hive
  - Key handle caching by (hive, subkey, access) tuple
  - `close_all()` closes all cached handles (called by `__exit__` and `__call__`)
  - Automatic value type inference in `set_value()`
  - Recursive key creation/deletion
  - Remote computer support
  - SID enumeration and username resolution
  - Save/load subtrees to/from files
  - WOW64 reflection control
  - `delete_key_ex` cleans all cached access masks for the deleted key
* **Location:** src/lib_registry/registry.py

### Exception Hierarchy

* **Purpose:** Typed exceptions for specific registry failure modes.
* **Base:** `RegistryError`
* **Key subclasses:** `RegistryKeyNotFoundError`, `RegistryKeyCreateError`,
  `RegistryKeyDeleteError`, `RegistryValueNotFoundError`,
  `RegistryValueWriteError` (chains root cause via `from exc`),
  `RegistryHKeyError`, `RegistryNetworkConnectionError`; from the raw reader
  `RegistryKeyAccessDeniedError`, `RegistryPlatformError` and
  `RegistryNativeError` (carries the `ntstatus`); from the hive file reader
  `RegistryHiveError` and `RegistryHiveDamagedError` (carries the `offset`, and
  is a `RegistryKeyError` too)
* **Location:** src/lib_registry/exceptions.py

### Helper Functions

* `normalize_separators()` - Convert `/` to `\` for cross-platform key paths
* `resolve_key()` - Parse key string/int into a `ResolvedKey(hive_key, sub_key)`
* `get_hkey_int()` - Extract HKEY constant from key name string
* `get_key_as_string()` - Format key as human-readable string
* `get_value_type_as_string()` - Format registry type as string
* `strip_backslashes()` - Strip leading/trailing backslashes
* `get_first_part_of_the_key()` - Extract first path component
* `remove_hive_from_key_str_if_present()` - Strip hive prefix
* **Location:** src/lib_registry/_helpers.py

### Named Constants

* `WINERROR_FILE_NOT_FOUND`, `WINERROR_ACCESS_DENIED`,
  `WINERROR_INVALID_HANDLE`, `WINERROR_NETWORK_PATH_NOT_FOUND`,
  `WINERROR_NO_MORE_DATA`, `WINERROR_KEY_MARKED_FOR_DELETION`,
  `WINERROR_NETWORK_ADDRESS_INVALID` - replace magic numbers in error handling
  (src/lib_registry/_winreg_setup.py)
* `winerror_of(exc)` - the Windows error code an `OSError` carries, or None; the
  attribute exists only on Windows, so every check reads it through this typed
  accessor (src/lib_registry/_winreg_setup.py)

### Type Alias

* `RegData = None | bytes | int | str | list[str]` - Union of valid registry
  value types.

### Records (records.py)

`NamedTuple` records returned in place of bare tuples; each still unpacks and
compares like the tuple `winreg` returns.

* `ResolvedKey(hive_key, sub_key)` - from `resolve_key()`
* `KeyInfo(number_of_subkeys, number_of_values, last_modified_win_timestamp)` - from `key_info()`
* `TypedValue(data, reg_type)` - from `get_value_ex()`
* `RegValue(name, data, reg_type)` - yielded by `values()`
* `RawValue(name, data, reg_type)` - yielded by `RawKey.values()` and `HiveKey.values()`, data as stored bytes
* `RawSubkey(name, last_modified_win_timestamp)` - yielded by `RawKey.subkeys()` and `HiveKey.subkeys()`

### Exported Constants

* All `HKEY_*` hive constants (7 hives with short aliases)
* All `REG_*` type constants (12 types)
* All `KEY_*` access constants (12 constants including WOW64)
* `l_hive_names` - `frozenset` for O(1) hive name lookups
* Lookup tables, read-only `MappingProxyType` views: `main_key_hashed_by_name`,
  `hive_names_hashed_by_int`, `reg_type_names_hashed_by_int`

### CLI Commands

All commands are defined in `src/lib_registry/cli.py` and delegate to
`Registry` methods. Forward slashes are accepted in all key paths.

| Command                       | Purpose                                                     |
|-------------------------------|-------------------------------------------------------------|
| `info`                        | Print package metadata                                      |
| `get KEY VALUE_NAME`          | Read and print a registry value (`--type` shows REG_* type) |
| `set KEY VALUE_NAME DATA`     | Write a value (REG_SZ by default; `--type` for other types) |
| `delete-value KEY VALUE_NAME` | Delete a value                                              |
| `list KEY`                    | List subkeys and values (`--keys`, `--values` filters)      |
| `exists KEY`                  | Check if key exists (exit code 0/1 for shell scripting)     |
| `create-key KEY`              | Create a key (`--parents` for intermediates)                |
| `delete-key KEY`              | Delete a key (`--recursive` for subtrees)                   |
| `export KEY FILE`             | Save key subtree to JSON file                               |
| `import KEY SUB_KEY FILE`     | Load key subtree from JSON file                             |
| `search KEY`                  | Recursive search by `--name` or `--data` glob patterns      |
| `users`                       | List SIDs with resolved usernames (rich table output)       |
| `sid SID`                     | Resolve a SID to a username                                 |
| `whoami USERNAME`             | Resolve a username to its SID                               |
| `tree KEY`                    | Show the key hierarchy (`--depth`, default 3)               |
| `copy SRC_KEY DST_KEY`        | Copy values, with `--recursive` the whole subtree           |
| `rename KEY OLD NEW`          | Rename a value (copy, then delete the old name)             |
| `diff KEY_A KEY_B`            | Compare two subtrees recursively                            |

Global options: `--json` (JSON output for `info`, `get`, `list`, `search`,
`users`, `sid`, `whoami`, `tree`, `copy`, `rename`, `diff`), `--quiet` (silences
the output of `copy` and `rename`, JSON included), `--computer` (remote registry) and
`--traceback/--no-traceback`.

**CLI `set` behavior:** Without `--type`, data is always stored as `REG_SZ`
(string). Use `--type REG_DWORD` explicitly for integers. With `--type`,
integer parsing accepts decimal, hex (`0xFF`), and octal (`0o77`), with
range validation for REG_DWORD (0..4294967295) and REG_QWORD (0..2**64-1).

### cli.main

* **Purpose:** Entry point for console scripts and module execution.
* **Input:** Optional argv sequence (defaults to sys.argv[1:]).
* **Output:** Integer exit code.
* **Errors:** Shows a full traceback unless `--no-traceback` is the flag click parsed, the last of
  `--traceback`/`--no-traceback` winning; it hands click a `CliContext` that the root callback
  fills. A usage error click raises while parsing (unknown command or option, a bad `--type`
  value for `set`) prints click's message and exits 2.
* **Location:** src/lib_registry/cli.py

### __init__conf__.print_info

* **Purpose:** Render statically-defined project metadata for the CLI
  `info` command.
* **Location:** src/lib_registry/__init__conf__.py

### Package Exports

* `__init__.py` re-exports the full Registry API, exception hierarchy,
  helper functions, `normalize_separators`, constants, and `print_info`
  via explicit `__all__`.

---

## Implementation Details

**Dependencies:**

* External: `winreg`/`fake_winreg`, `rich_click` (and the `rich` it brings)
* Internal: `__init__conf__` static metadata constants

**Key Configuration:**

* No environment variables required for registry operations.
* Traceback preferences controlled via CLI `--traceback` flag.
* On non-Windows, `fake_winreg` loads a minimal test registry at import time.

**Error Handling Strategy:**

* Typed exception hierarchy maps winreg OS errors to semantic exceptions.
* Named `WINERROR_*` constants replace magic numbers for readability.
* `set_value` chains root cause exceptions via `from exc`.
* `from None` suppresses implicit exception chaining in `_reg_connect`.
* Rich tracebacks installed by default; `--no-traceback` suppresses them.
* CLI `users` catches `RegistryError` (not bare `Exception`) for SID resolution.

**Resource Management:**

* `__exit__` calls `close_all()` to close all cached handles and connections.
* `__call__` calls `close_all()` before re-initializing to prevent leaks.
* `delete_key_ex` iterates all cached access masks for the deleted key.
* `delete_key(..., delete_subkeys=True)` lists a key's children before deleting
  them: `RegEnumKey` enumerates by index, so deleting while enumerating would
  skip every other child.
* The CLI's recursive walkers (`list -r`, `search`, `tree`, `diff`, `copy -r`)
  close the handles they open for a key once they leave it
  (`_cli_helpers.released_handles`), so a walk holds one handle per level of
  depth. Every `--json` output of these commands is written while it is read
  (`_cli_helpers.echo_json`): `list` and `tree` describe their document with
  `JsonStream` arrays that read the registry only as they are written, and
  `search` and `diff` stream their results the same way. The output is the same
  text `json.dumps(..., indent=2)` would print, and memory stays bounded by the
  depth and the width of one key, not by the size of the subtree.

---

## Testing Approach

**Manual Testing Steps:**

1. `lib_registry info` - prints package metadata.
2. `lib_registry get "HKLM/SOFTWARE/Microsoft/Windows NT/CurrentVersion" CurrentBuild` - reads a value.
3. `lib_registry exists HKLM/SOFTWARE` - exit code 0 (exists).
4. `lib_registry list HKEY_USERS` - lists subkeys and values.
5. `lib_registry users` - lists SIDs with usernames.
6. `python -m lib_registry info` - matches console script behavior.

**Automated Tests:**

* `tests/test_cli.py` - the CLI commands, including forward-slash paths,
  error cases (missing values, overflow, invalid types) and round-trip
  create/set/get/delete/export/import. Uses `temp_key` and `temp_file` pytest
  fixtures for guaranteed teardown cleanup.
* `tests/test_walks.py` - the recursive walkers and the streaming JSON writer:
  output identical to `json.dumps`, handles released per level, the registry
  read only while the output is written.
* `tests/test_raw.py` - the raw reader over `tests/fake_native.py`, which
  answers in the byte layouts of `ntdll`; `tests/test_raw_windows.py` checks the
  same promises on the real registry, and that a key saved with `reg save` reads
  the same from the file as live.
* `tests/test_hive.py` - the hive file reader over files `tests/hive_builder.py`
  writes byte by byte, most of them damaged on purpose.
* `tests/test_remote.py` - every operation on a `--computer` registry goes
  through the remote connection.
* `tests/test_packaging.py` - the sdist allowlist and the wheel's package data.
* `tests/test_platform_markers.py` - the `os_*` markers skip tests off their
  platform.
* `tests/test_public_api.py` - the names `lib_registry.registry` re-exports
  for code written before the module split.
* Every module, tests included, is type-checked by pyright in strict mode.
* `tests/test_module_entry.py` ensures `python -m` entry mirrors the console
  script.
* `tests/test_metadata.py` validates that `__init__conf__` constants match
  `pyproject.toml` using Pydantic models.
* Doctests in `registry.py` cover all public methods including key CRUD,
  value operations, SID enumeration, save/load, and error paths.

---

## Known Issues & Future Improvements

**Current Limitations:**

* Coverage threshold at 70% due to Windows-only error handling branches.
* `save_key(key, file_name, sub_key="")` and `load_key(key, sub_key, file_name)` order their
  parameters differently on purpose: saving defaults to the key itself, loading always
  needs the target subkey.

**Future Enhancements:**

* None planned.

---

**Review Cycle:** Evaluate when CLI commands or Registry methods change
