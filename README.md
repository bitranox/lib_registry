# lib_registry

<!-- Badges -->
[![CI](https://github.com/bitranox/lib_registry/actions/workflows/default_cicd_public.yml/badge.svg)](https://github.com/bitranox/lib_registry/actions/workflows/default_cicd_public.yml)
[![CodeQL](https://github.com/bitranox/lib_registry/actions/workflows/codeql.yml/badge.svg)](https://github.com/bitranox/lib_registry/actions/workflows/codeql.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Open in Codespaces](https://img.shields.io/badge/Codespaces-Open-blue?logo=github&logoColor=white&style=flat-square)](https://codespaces.new/bitranox/lib_registry?quickstart=1)
[![PyPI](https://img.shields.io/pypi/v/lib_registry.svg)](https://pypi.org/project/lib_registry/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/lib_registry.svg)](https://pypi.org/project/lib_registry/)
[![Code Style: Ruff](https://img.shields.io/badge/Code%20Style-Ruff-46A3FF?logo=ruff&labelColor=000)](https://docs.astral.sh/ruff/)
[![codecov](https://codecov.io/gh/bitranox/lib_registry/graph/badge.svg?token=UFBaUDIgRk)](https://codecov.io/gh/bitranox/lib_registry)
[![Maintainability](https://qlty.sh/badges/041ba2c1-37d6-40bb-85a0-ec5a8a0aca0c/maintainability.svg)](https://qlty.sh/gh/bitranox/projects/lib_registry)
[![security: bandit](https://img.shields.io/badge/security-bandit-yellow.svg)](https://github.com/PyCQA/bandit)


A more pythonic way to access the Windows registry as winreg.

Wraps Python's `winreg` module with a high-level `Registry` class providing
connection caching, automatic type detection, recursive key operations, and
a context manager. On non-Windows platforms, `fake_winreg` provides a
simulated registry so tests and code run everywhere.

## Features

- Pythonic `Registry` class with context manager support
- Automatic registry value type detection (str, int, bytes, list)
- Connection and key handle caching for performance
- Recursive key creation (`parents=True`) and deletion (`delete_subkeys=True`)
- Remote computer registry access
- SID enumeration and username resolution
- Save/load registry subtrees to/from files
- Raw reader for the exact stored bytes, types and names (Windows)
- Reader for registry hive files, on every system, also for damaged ones
- WOW64 32/64-bit registry view support
- Registry reflection control
- Cross-platform via `fake_winreg` on Linux/macOS
- CLI entry point with rich-click styling

## Install

```bash
pip install lib_registry
```

Or with [uv](https://docs.astral.sh/uv/) (recommended):

```bash
uv pip install lib_registry
```

For all installation methods (pipx, uvx, poetry, etc.), see [INSTALL.md](INSTALL.md).

### Python 3.10+ Baseline

- Targets **Python 3.10 and newer**
- Runtime dependencies: `rich-click` for CLI output, and `fake_winreg` on non-Windows platforms
- CI covers CPython 3.10 through 3.15

### Why we recommend uv: supply-chain protection

This repository commits a `uv.lock`. It pins every package the project needs, transitive
dependencies included, to an exact version and to the hashes of that version's files. The
`exclude-newer` setting under `[tool.uv]` in `pyproject.toml` adds a cooldown: uv leaves any
release younger than that out of the lock. CI installs from the lock, so a hijacked release that
gets pulled again within the cooldown never reaches our builds, and a file whose hash does not
match is refused.

That protection stays in this repository. The installable package declares only lower bounds
(`>=`) for its dependencies, so a plain `pip install` takes the newest release of every transitive
dependency at the moment you run it. If one of them was hijacked an hour earlier, you get the
hijacked version. `pipx install` and `uv tool install` without options do the same.

To install the command line tool with a cooldown of your own (uv then skips any release younger
than 7 days, transitive ones included), or to run the exact tree our CI tests:

```bash
uv tool install --exclude-newer "7 days" lib_registry
git clone https://github.com/bitranox/lib_registry.git && cd lib_registry && uv sync --locked && uv run lib_registry --help
```

If you depend on lib_registry in your own project, give that project the same cooldown (7 days here, as
an example) and commit the `uv.lock` that `uv add lib_registry` writes:

```toml
[tool.uv]
exclude-newer = "7 days"
```

## Usage

### As a library

```python
import lib_registry

# Create a registry accessor
registry = lib_registry.Registry()

# Check if a key exists
registry.key_exist("HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion")

# Read a value
build = registry.get_value(
    "HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion",
    "CurrentBuild",
)

# Create a key and write values
registry.create_key("HKCU\\Software\\MyApp", parents=True)
registry.set_value("HKCU\\Software\\MyApp", "Setting", "value")
registry.set_value("HKCU\\Software\\MyApp", "Count", 42)

# Iterate subkeys and values
for subkey in registry.subkeys("HKEY_USERS"):
    print(subkey)

for name, data, reg_type in registry.values("HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion"):
    print(f"{name} = {data}")

# Save and load registry subtrees
registry.save_key("HKCU\\Software\\MyApp", "/tmp/myapp_backup.json")
registry.load_key(lib_registry.winreg.HKEY_CURRENT_USER, "Software\\MyAppCopy", "/tmp/myapp_backup.json")

# Clean up
registry.delete_key("HKCU\\Software\\MyApp", delete_subkeys=True)

# SID / user operations (no try/except needed: .DEFAULT is handled)
for sid in registry.sids():
    print(f"{sid} -> {registry.username_from_sid(sid)}")

# Reverse lookup: find SID by username
sid = registry.sid_from_username("alice")

# Use as context manager (handles closed automatically)
with lib_registry.Registry("HKLM") as reg:
    info = reg.key_info("HKLM\\SOFTWARE")
```

### Path separators

Both backslashes and forward slashes are accepted in registry paths:

```python
# These are equivalent:
registry.key_exist("HKLM\\SOFTWARE\\Microsoft")
registry.key_exist("HKLM/SOFTWARE/Microsoft")
```

### CLI Reference

All commands accept registry paths with either backslashes (`\`) or forward
slashes (`/`). Hive names are case-insensitive (`HKLM`, `hklm`,
`HKEY_LOCAL_MACHINE` all work). Run any command with `-h` for built-in help.

#### Global options

```
lib_registry [OPTIONS] COMMAND [ARGS]...
```

| Option                       | Default | Description                          |
|------------------------------|---------|--------------------------------------|
| `--version`                  |         | Print version and exit               |
| `--traceback/--no-traceback` | on      | Show full Python traceback on errors |
| `-q, --quiet`                | off     | Suppress non-error output            |
| `--json`                     | off     | Emit JSON output (for scripting)     |
| `--computer HOST`            |         | Connect to remote computer registry  |
| `-h, --help`                 |         | Show help and exit                   |

`--json` changes the output of `info`, `get`, `list`, `search`, `users`, `sid`, `whoami`,
`tree`, `copy`, `rename` and `diff`. Commands that print nothing on success (`set`,
`delete-value`, `exists`, `create-key`, `delete-key`, `export`, `import`) stay silent with it.

`--quiet` silences only the output of `copy` and `rename`, their JSON object included. Every
other command prints its output as usual.

Also available as `python -m lib_registry`.

---

#### `info` -- package metadata

```bash
lib_registry info
```

Print resolved package metadata (name, version, homepage, author). With `--json`, one object
with the fields `name`, `title`, `version`, `homepage`, `author`, `author_email` and
`shell_command`.

---

#### `get` -- read a value

```bash
lib_registry get [OPTIONS] KEY VALUE_NAME
```

| Argument/Option | Required | Description                                    |
|-----------------|----------|------------------------------------------------|
| `KEY`           | yes      | Registry key path (e.g. `HKLM/SOFTWARE/...`)   |
| `VALUE_NAME`    | no       | Name of the value to read (omit for default)   |
| `--type`        | no       | Also display the REG_* type alongside the data |
| `--default`     | no       | Read the unnamed default value                 |

**Examples:**

```bash
lib_registry get "HKLM/SOFTWARE/Microsoft/Windows NT/CurrentVersion" CurrentBuild
# Output: 19045

lib_registry get --type "HKLM/SOFTWARE/Microsoft/Windows NT/CurrentVersion" CurrentBuild
# Output: REG_SZ: 19045
```

---

#### `set` -- write a value

```bash
lib_registry set [OPTIONS] KEY VALUE_NAME DATA
```

| Argument/Option | Required | Description                                                                                                                                                                                                                              |
|-----------------|----------|------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `KEY`           | yes      | Registry key path                                                                                                                                                                                                                        |
| `VALUE_NAME`    | yes      | Name of the value to write                                                                                                                                                                                                               |
| `DATA`          | yes      | Value data as string (converted based on `--type`)                                                                                                                                                                                       |
| `--type TYPE`   | no       | Registry type. One of: `REG_SZ`, `REG_DWORD`, `REG_QWORD`, `REG_BINARY`, `REG_MULTI_SZ`, `REG_EXPAND_SZ`, `REG_NONE`, etc. Without `--type`, data is always stored as `REG_SZ` (string). Use `--type REG_DWORD` explicitly for integers. |
| `--default`     | no       | Write the unnamed default value (VALUE_NAME ignored)                                                                                                                                                                                     |

**Type conversion rules:**

| `--type`       | DATA is parsed as          | Example                           |
|----------------|----------------------------|-----------------------------------|
| *(omitted)*    | always string (REG_SZ)     | `42` -> REG_SZ, `hello` -> REG_SZ |
| `REG_SZ`       | string                     | `"hello world"`                   |
| `REG_DWORD`    | integer, 0 to 4294967295   | `42`, `0xFF`                      |
| `REG_QWORD`    | integer, 0 to 2**64-1      | `9999999999`                      |
| `REG_BINARY`   | UTF-8 encoded bytes        | `"raw data"`                      |
| `REG_MULTI_SZ` | `\0`-delimited string list | `"line1\0line2\0line3"`           |
| `REG_NONE`     | None (empty)               | *(DATA ignored)*                  |

**Examples:**

```bash
lib_registry set HKCU/Software/MyApp Setting "hello world"
lib_registry set HKCU/Software/MyApp Count 42 --type REG_DWORD
lib_registry set HKCU/Software/MyApp Paths "C:\bin\0D:\tools" --type REG_MULTI_SZ
```

Integers are read as decimal, or as hexadecimal with a `0x` prefix. A value outside the type's
range is refused with exit code 2 before anything is written. Silent on success (exit code 0).

---

#### `delete-value` -- remove a value

```bash
lib_registry delete-value KEY VALUE_NAME
```

| Argument/Option | Required | Description                            |
|-----------------|----------|----------------------------------------|
| `KEY`           | yes      | Registry key path                      |
| `VALUE_NAME`    | yes      | Name of the value to delete            |
| `--force`       | no       | Suppress error if value does not exist |

Silent on success.

---

#### `list` -- list subkeys and values

```bash
lib_registry list [OPTIONS] KEY
```

| Argument/Option   | Required | Description          |
|-------------------|----------|----------------------|
| `KEY`             | yes      | Registry key path    |
| `--keys`          | no       | Show subkeys only    |
| `--values`        | no       | Show values only     |
| `--recursive, -r` | no       | Recurse into subkeys |

Without flags, shows both subkeys and values. Output format:

```
[KEY] SubkeyName
[REG_SZ] ValueName = data
[REG_DWORD] Count = 42
```

**Examples:**

```bash
lib_registry list HKEY_USERS
lib_registry list --keys HKEY_USERS
lib_registry list --values "HKLM/SOFTWARE/Microsoft/Windows NT/CurrentVersion"
```

---

#### `exists` -- check key existence

```bash
lib_registry exists KEY
```

| Argument | Required | Description       |
|----------|----------|-------------------|
| `KEY`    | yes      | Registry key path |

Produces no output. Exit code **0** if the key exists, **1** if it does not.
Designed for shell scripting:

```bash
if lib_registry exists HKCU/Software/MyApp; then
    echo "Key exists"
fi
```

---

#### `create-key` -- create a registry key

```bash
lib_registry create-key [OPTIONS] KEY
```

| Argument/Option | Required | Description                                |
|-----------------|----------|--------------------------------------------|
| `KEY`           | yes      | Registry key path to create                |
| `--parents`     | no       | Create intermediate parent keys if missing |

Silent on success. Without `--parents`, fails if the parent key does not exist.

**Examples:**

```bash
lib_registry create-key HKCU/Software/MyApp
lib_registry create-key HKCU/Software/MyApp/Deep/Nested/Key --parents
```

---

#### `delete-key` -- delete a registry key

```bash
lib_registry delete-key [OPTIONS] KEY
```

| Argument/Option | Required | Description                                          |
|-----------------|----------|------------------------------------------------------|
| `KEY`           | yes      | Registry key path to delete                          |
| `--recursive`   | no       | Also delete all subkeys and their values recursively |
| `--force`       | no       | Suppress error if key does not exist                 |

Silent on success. Without `--recursive`, fails if the key has subkeys.

**Examples:**

```bash
lib_registry delete-key HKCU/Software/MyApp
lib_registry delete-key HKCU/Software/MyApp --recursive
```

---

#### `export` -- save a key subtree to file

```bash
lib_registry export KEY FILE
```

| Argument | Required | Description                    |
|----------|----------|--------------------------------|
| `KEY`    | yes      | Registry key path to export    |
| `FILE`   | yes      | Output file path (JSON format) |

Saves the key and all its subkeys/values to a JSON file. Use `import`
to restore.

```bash
lib_registry export HKCU/Software/MyApp backup.json
```

---

#### `import` -- load a key subtree from file

```bash
lib_registry import KEY SUB_KEY FILE
```

| Argument  | Required | Description                                     |
|-----------|----------|-------------------------------------------------|
| `KEY`     | yes      | Hive or parent key (e.g. `HKCU`)                |
| `SUB_KEY` | yes      | Subkey path under KEY where data will be loaded |
| `FILE`    | yes      | Input file path (JSON, as produced by `export`) |

```bash
lib_registry import HKCU Software/MyAppCopy backup.json
```

---

#### `search` -- find values by pattern

```bash
lib_registry search [OPTIONS] KEY
```

| Argument/Option  | Required | Description                                             |
|------------------|----------|---------------------------------------------------------|
| `KEY`            | yes      | Registry key path to search under (recursive)           |
| `--name PATTERN` | no       | Glob pattern to match value names (e.g. `"Install*"`)   |
| `--data PATTERN` | no       | Glob pattern to match value data (e.g. `"*Microsoft*"`) |

Recursively walks all subkeys under KEY and prints matching values.
At least one of `--name` or `--data` should be specified.

**Output format:**

```
HKLM/SOFTWARE/Microsoft/Windows NT/CurrentVersion  [REG_SZ] CurrentBuild = 19045
```

The key is printed as you gave it, and a subkey's name is appended with a backslash
(`HKLM/SOFTWARE\Python`). With `--json`, a list of objects with `key`, `name`, `data` and
`type`.

**Examples:**

```bash
lib_registry search "HKLM/SOFTWARE/Microsoft/Windows NT/CurrentVersion" --name "Current*"
lib_registry search HKLM/SOFTWARE --data "*Python*"
```

---

#### `users` -- list Windows users from registry

```bash
lib_registry users
```

No arguments. Enumerates SIDs from the ProfileList and resolves usernames.
Output is a formatted table:

```
      Registry Users
+-----------------------+----------+
| SID                   | Username |
+-----------------------+----------+
| S-1-5-21-...-1000     | alice    |
| S-1-5-18              | SYSTEM   |
+-----------------------+----------+
```

---

#### `sid` -- resolve a SID to a username

```bash
lib_registry sid SID
```

| Argument | Required | Description                    |
|----------|----------|--------------------------------|
| `SID`    | yes      | Security Identifier to resolve |

Prints the username for the given SID. Handles `.DEFAULT` gracefully.

```bash
lib_registry sid S-1-5-21-1234567890-1234567890-1234567890-1001
# Output: alice

lib_registry sid .DEFAULT
# Output: Default

lib_registry --json sid .DEFAULT
# Output: {"sid": ".DEFAULT", "username": "Default"}
```

---

#### `whoami` -- resolve a username to its SID

```bash
lib_registry whoami USERNAME
```

| Argument   | Required | Description                 |
|------------|----------|-----------------------------|
| `USERNAME` | yes      | Windows username to look up |

Reverse lookup: finds the SID for the given username (case-insensitive).

```bash
lib_registry whoami alice
# Output: S-1-5-21-1234567890-1234567890-1234567890-1001

lib_registry --json whoami alice
# Output: {"username": "alice", "sid": "S-1-5-21-..."}
```

---

#### `tree` -- visual key hierarchy

```bash
lib_registry tree [OPTIONS] KEY
```

| Argument/Option | Required | Description                           |
|-----------------|----------|---------------------------------------|
| `KEY`           | yes      | Registry key path                     |
| `--depth N`     | no       | Maximum depth to display (default: 3) |

Displays a Rich tree view of the key hierarchy. With `--json`, outputs a
nested dict.

```bash
lib_registry tree HKEY_USERS --depth 2
lib_registry --json tree HKLM/SOFTWARE --depth 1
```

---

#### `copy` -- copy a key

```bash
lib_registry copy [OPTIONS] SRC_KEY DST_KEY
```

| Argument/Option | Required | Description                              |
|-----------------|----------|------------------------------------------|
| `SRC_KEY`       | yes      | Source key path                          |
| `DST_KEY`       | yes      | Destination key path (created if needed) |
| `--recursive`   | no       | Also copy all subkeys recursively        |

Copies all values from SRC_KEY to DST_KEY. With `--recursive`, copies the
entire subtree. Prints `Copied SRC_KEY -> DST_KEY`. With `--json`, one object:

```json
{
  "source": "HKCU/Software/MyApp",
  "destination": "HKCU/Software/MyAppBackup",
  "recursive": true,
  "values_copied": 12,
  "keys_copied": 3
}
```

`values_copied` counts every value written, in DST_KEY and below it; `keys_copied` counts the
subkeys created below DST_KEY (0 without `--recursive`). `source` and `destination` are the
paths as given.

```bash
lib_registry copy HKCU/Software/MyApp HKCU/Software/MyAppBackup --recursive
```

---

#### `rename` -- rename a value

```bash
lib_registry rename KEY OLD_NAME NEW_NAME
```

| Argument   | Required | Description        |
|------------|----------|--------------------|
| `KEY`      | yes      | Registry key path  |
| `OLD_NAME` | yes      | Current value name |
| `NEW_NAME` | yes      | New value name     |

Renames a registry value by copying its data and type to the new name, then
deleting the old name. These are two separate writes, so it is not atomic. A value
already named NEW_NAME is overwritten. Prints `Renamed OLD_NAME -> NEW_NAME`. With `--json`,
one object: `{"key": ..., "old_name": ..., "new_name": ..., "type": "REG_SZ"}`, where `type` is
the registry type the value kept.

```bash
lib_registry rename HKCU/Software/MyApp OldSetting NewSetting
```

---

#### `diff` -- compare two keys

```bash
lib_registry diff KEY_A KEY_B
```

| Argument | Required | Description                |
|----------|----------|----------------------------|
| `KEY_A`  | yes      | First key path to compare  |
| `KEY_B`  | yes      | Second key path to compare |

Recursively compares values and subkeys between two registry key subtrees.
Shows values only in A, only in B, and values that differ.

```bash
lib_registry diff HKCU/Software/MyApp HKCU/Software/MyAppBackup
lib_registry --json diff HKCU/Software/V1 HKCU/Software/V2
```

Output format: `-` marks what only KEY_A has, `+` what only KEY_B has, `~` a value in both
with different data or type. Value lines name the key and the value.
```
  ~ HKCU\Software\MyApp / Setting
    A: old_value
    B: new_value
  - HKCU\Software\MyApp / OldSetting  (only in HKCU\Software\MyApp)
  + HKCU\Software\MyAppBackup / NewSetting  (only in HKCU\Software\MyAppBackup)
  - [KEY] HKCU\Software\MyApp\Plugins  (only in HKCU\Software\MyApp)
```

With no differences it prints `No differences found.`

With `--json`, the output is a list of objects. Each has a `kind` (`value_differs`, `only_in_a`,
`only_in_b`, `subkey_only_in_a` or `subkey_only_in_b`) and a `path`. Value entries also carry
the value `name`, plus `value` for `only_in_*` or `value_a` and `value_b` for `value_differs`.

---

## API Reference

### Constructor

```python
Registry(key=None, computer_name=None)
```

Create a registry accessor. Optionally connect to a hive immediately.
Supports context manager (`with Registry('HKLM') as reg:`).

```python
# Local registry
reg = Registry()

# Connect to hive at creation
reg = Registry("HKLM")

# Remote computer
reg = Registry("HKLM", computer_name="server01")

# Context manager: handles closed automatically
with Registry("HKCU") as reg:
    build = reg.get_value("HKCU\\Software\\Microsoft", "Version")
```

---

### Key Operations

#### `create_key(key, sub_key='', exist_ok=True, parents=False) -> HKEYType`

Create a registry key and return a handle.

```python
reg.create_key("HKCU/Software/MyApp")  # existing key OK
reg.create_key("HKCU/Software/MyApp", exist_ok=False)  # raises if exists
reg.create_key("HKCU/Software/A/B/C", parents=True)  # create intermediates
```

#### `create_key_ex(key, sub_key='', access=KEY_WRITE) -> HKEYType`

Create with explicit access mask (for WOW64 scenarios).

```python
from lib_registry import KEY_WOW64_64KEY

reg.create_key_ex("HKCU/Software/MyApp", access=KEY_WOW64_64KEY)
```

#### `delete_key(key, sub_key='', missing_ok=False, delete_subkeys=False)`

Delete a key. Fails if key has children unless `delete_subkeys=True`.

```python
reg.delete_key("HKCU/Software/MyApp")  # leaf key only
reg.delete_key("HKCU/Software/MyApp", delete_subkeys=True)  # recursive
reg.delete_key("HKCU/Software/Missing", missing_ok=True)  # no error if absent
```

#### `delete_key_ex(key, sub_key='', access=KEY_WOW64_64KEY)`

Delete with WOW64 view control.

#### `key_exist(key, sub_key='') -> bool`

```python
if reg.key_exist("HKLM/SOFTWARE/Python"):
    print("Python is installed")
```

#### `key_info(key, sub_key='') -> KeyInfo`

Returns a `KeyInfo(number_of_subkeys, number_of_values, last_modified_win_timestamp)`, a
`NamedTuple`: read the fields by name or unpack it like a tuple.

```python
info = reg.key_info("HKLM/SOFTWARE")
print(info.number_of_subkeys)
subkeys, values, ts = reg.key_info("HKLM/SOFTWARE")
```

#### `number_of_subkeys(key, sub_key='') -> int`

#### `number_of_values(key, sub_key='') -> int`

#### `has_subkeys(key, sub_key='') -> bool`

#### `last_access_timestamp(key, sub_key='') -> float`

Unix epoch timestamp (seconds since 1970-01-01).

#### `last_access_timestamp_windows(key, sub_key='') -> int`

Windows timestamp (100ns intervals since 1601-01-01).

---

### Subkey & Value Iteration

#### `subkeys(key, sub_key='') -> Iterator[str]`

```python
for name in reg.subkeys("HKEY_USERS"):
    print(name)
```

#### `values(key, sub_key='') -> Iterator[RegValue]`

Yields `RegValue(name, data, reg_type)` records, a `NamedTuple` that unpacks like a tuple.

```python
for name, data, reg_type in reg.values("HKLM/SOFTWARE/Microsoft/Windows NT/CurrentVersion"):
    print(f"{name} ({reg_type}) = {data}")
```

---

### Value Operations

#### `get_value(key, value_name) -> RegData`

Read a value's data. Pass `None` or `''` as `value_name` for the unnamed default value.

```python
build = reg.get_value("HKLM/SOFTWARE/Microsoft/Windows NT/CurrentVersion", "CurrentBuild")
```

#### `get_value_ex(key, value_name) -> TypedValue`

Read data and registry type as a `TypedValue(data, reg_type)`, a `NamedTuple` that unpacks like a
tuple.

```python
data, reg_type = reg.get_value_ex("HKLM/SOFTWARE/Microsoft/Windows NT/CurrentVersion", "CurrentBuild")
# reg_type is e.g. winreg.REG_SZ (1)
```

#### `set_value(key, value_name, value, value_type=None)`

Write a value. Type is auto-detected from the Python type if `value_type` is `None`.

| Python type | Auto-detected REG_TYPE |
|-------------|------------------------|
| `str`       | `REG_SZ`               |
| `int`       | `REG_DWORD`            |
| `bytes`     | `REG_BINARY`           |
| `list[str]` | `REG_MULTI_SZ`         |
| `None`      | `REG_NONE`             |

```python
reg.set_value("HKCU/Software/MyApp", "Name", "Alice")  # REG_SZ
reg.set_value("HKCU/Software/MyApp", "Count", 42)  # REG_DWORD
reg.set_value("HKCU/Software/MyApp", "Data", b"\x00\x01")  # REG_BINARY
reg.set_value("HKCU/Software/MyApp", "Paths", ["C:\\", "D:\\"])  # REG_MULTI_SZ
reg.set_value("HKCU/Software/MyApp", "Env", "%PATH%", winreg.REG_EXPAND_SZ)  # explicit type
```

#### `delete_value(key, value_name)`

```python
reg.delete_value("HKCU/Software/MyApp", "Name")
```

---

### Raw Reading (Windows)

`Registry` decodes a value by its declared type, as `winreg` does. For comparing, recording or
examining a registry that loses data: a `REG_DWORD` stored with fewer than four bytes comes back with
random extra bytes, text behind an inner NUL is dropped, and a value name is cut at a NUL. The raw
reader returns the stored bytes, the stored type and the full names.

```python
from lib_registry import open_raw_key

with open_raw_key("HKLM/SOFTWARE") as key:
    print(key.info())  # KeyInfo(number_of_subkeys, number_of_values, last_modified_win_timestamp)
    for value in key.values():
        print(value.name, value.reg_type, value.data.hex())
    for subkey in key.subkeys():
        with key.open_subkey(subkey.name) as child:
            print(child.path, child.info())
```

| Name                                         | What it does                                                             |
|----------------------------------------------|--------------------------------------------------------------------------|
| `open_raw_key(key, sub_key="", *, access=...)` | opens a key; the default access reads the 64-bit view                    |
| `RawKey.info()`                              | `KeyInfo` with the counts and the last write time                        |
| `RawKey.values()`                            | yields `RawValue(name, data, reg_type)`, one at a time                   |
| `RawKey.subkeys()`                           | yields `RawSubkey(name, last_modified_win_timestamp)`                    |
| `RawKey.open_subkey(name)`                   | opens a subkey by its exact name; `/` is an ordinary character here      |
| `RawKey.close()`                             | closes the key; a `with` block does it for you                           |

- It reads only, and only the local machine. On other systems `open_raw_key` raises
  `RegistryPlatformError`, because `fake_winreg` keeps decoded data and has no raw bytes.
- `HKEY_CLASSES_ROOT` is refused: it is a merged view without a key of its own. Read
  `HKLM\SOFTWARE\Classes` and `HKCU\Software\Classes`.
- `open_subkey` opens a registry link itself, not the key it points at, so a walk cannot loop.
- A walk can catch `RegistryKeyError` per key, note it and go on. It covers a key you may not read
  (`RegistryKeyAccessDeniedError`), one deleted meanwhile (`RegistryKeyNotFoundError`), and the few
  performance keys below `Perflib` that Windows generates and does not store (`RegistryNativeError`).
- The 32-bit view flag `KEY_WOW64_32KEY` is refused: read the `WOW6432Node` key instead.

---

### Reading Hive Files (every system)

Windows keeps the registry in hive files: `SOFTWARE` and `SYSTEM` below `Windows\System32\config`,
`NTUSER.DAT` in each user's folder, and whatever `reg save` writes. `open_hive` reads such a file with the
exact stored bytes, types and names, on Linux and macOS too, from a backup or the disk of a machine that is
switched off. It never writes.

```python
from lib_registry import open_hive

with open_hive("/opt/backup/SOFTWARE") as hive:
    print(hive.needs_recovery)
    with hive.root.open_subkey("Microsoft\\Windows NT\\CurrentVersion") as key:
        for value in key.values():
            print(value.name, value.reg_type, value.data.hex())
```

`hive.root` and every key below it are `HiveKey` objects with the methods and records of `RawKey`:
`info()`, `subkeys()`, `values()`, `open_subkey(name)` and `close()`. So the same walk reads the live
registry and a file. `HiveKey.path` starts below the root of the hive, because the file does not say where
Windows mounts it.

**Damaged files.** Nothing in the file is trusted; every offset, size and count is checked. By default the
first damaged record raises `RegistryHiveDamagedError`, whose `offset` is the place in the file. Pass
`on_damage` to have each one reported and to go on with the rest:

```python
damage = []
with open_hive("/opt/backup/NTUSER.DAT", on_damage=damage.append) as hive:
    names = [value.name for value in hive.root.values()]
for error in damage:
    print(error)
```

`open_subkey` always raises. `RegistryHiveDamagedError` is a `RegistryKeyError` as well, so a walk that
catches that per key handles both readers.

- **Changes not yet in the file:** Windows writes changes to transaction logs first (`.LOG1` and `.LOG2`
  beside the hive). `needs_recovery` is `True` when the last write to the hive did not finish. The reader
  does not read the logs, so the newest changes are then missing.
- Windows refuses to open a hive it is using, with a `PermissionError`. Save a copy as an administrator with
  `reg save HKLM\SOFTWARE C:\temp\SOFTWARE`.
- Hives of Windows NT 4.0 and later are read (format 1.3 to 1.6). Anything else raises `RegistryHiveError`.
- The performance keys Windows generates are refused with `RegistryNativeError`, as in the live registry.
- A file can be made so that its records overlap and a few kilobytes describe terabytes. A listing that reads
  more than the file holds, and a walk that reads several times that, therefore ends with an error (or a
  report to `on_damage`). The same goes for keys nested deeper than the 512 levels Windows allows.
- Values and keys marked as deleted in the differencing hives of Windows containers are listed like others.
- Open each subkey while you list it, as above. Opening names collected before searches the list each time.
- Use one open hive from one thread at a time. Memory stays at a few megabytes plus a small share of the file
  size (about 50 MB for a whole Python process reading 117 MB).

The reader follows the format description by Maxim Suhanov, <https://github.com/msuhanov/regf>.

---

### File Operations

#### `save_key(key, file_name, sub_key='')`

Save a key subtree to a file (JSON with `fake_winreg`, binary hive on Windows).

```python
reg.save_key("HKCU/Software/MyApp", "/tmp/backup.json")
```

#### `load_key(key, sub_key, file_name)`

Load a subtree from file into a registry location.

```python
reg.load_key(winreg.HKEY_CURRENT_USER, "Software/MyAppCopy", "/tmp/backup.json")
```

#### `flush_key(key, sub_key='')`

Force pending writes to disk (rarely needed).

---

### Handle Management

#### `close_key(key, sub_key='')`

Explicitly close a cached key handle.

#### `close_all()`

Close all cached key handles and hive connections. Called automatically by `__exit__`.

---

### SID / User Operations

#### `sids() -> Iterator[str]`

Iterate SIDs from the ProfileList.

```python
for sid in reg.sids():
    print(sid)  # e.g. 'S-1-5-21-...-1001'
```

#### `username_from_sid(sid) -> str`

Resolve a SID to a username. Returns `"Default"` for `.DEFAULT`.

```python
reg.username_from_sid("S-1-5-21-...-1001")  # 'alice'
reg.username_from_sid(".DEFAULT")  # 'Default'
```

#### `sid_from_username(username) -> str`

Reverse lookup (case-insensitive).

```python
reg.sid_from_username("alice")  # 'S-1-5-21-...-1001'
reg.sid_from_username("Default")  # '.DEFAULT'
```

---

### Reflection Control (64-bit Windows)

#### `disable_reflection_key(key, sub_key='')`

#### `enable_reflection_key(key, sub_key='')`

#### `query_reflection_key(key, sub_key='') -> bool`

Returns `True` if reflection is disabled.

---

### Utility

#### `expand_environment_strings(string) -> str` *(static method)*

Expand `%VAR%` references.

```python
Registry.expand_environment_strings("%SystemRoot%\\System32")
# 'C:\Windows\System32' on Windows. Elsewhere %VAR% is filled from os.environ,
# and a variable that is not set (SystemRoot on Linux) is left as it is.
```

---

### Helper Functions (module-level)

```python
from lib_registry import resolve_key, get_key_as_string, normalize_separators

resolve_key("HKLM/SOFTWARE/Microsoft")  # ResolvedKey(hive_key=winreg.HKEY_LOCAL_MACHINE, sub_key='SOFTWARE\\Microsoft')
get_key_as_string(winreg.HKEY_LOCAL_MACHINE)  # 'HKEY_LOCAL_MACHINE'
normalize_separators("HKLM/SOFTWARE/test")  # 'HKLM\\SOFTWARE\\test'
```

`resolve_key` accepts either separator. The lower-level helpers below split on backslashes only,
so pass them a path through `normalize_separators` first:

```python
from lib_registry import (
    get_first_part_of_the_key,
    get_hkey_int,
    get_value_type_as_string,
    remove_hive_from_key_str_if_present,
    strip_backslashes,
)

get_first_part_of_the_key("HKLM\\SOFTWARE")  # 'HKLM'
get_hkey_int("HKLM\\SOFTWARE")  # winreg.HKEY_LOCAL_MACHINE; raises RegistryHKeyError for an unknown hive
remove_hive_from_key_str_if_present("HKLM\\SOFTWARE\\x")  # 'SOFTWARE\\x' (unchanged without a hive)
strip_backslashes("\\SOFTWARE\\x\\")  # 'SOFTWARE\\x'
get_value_type_as_string(winreg.REG_DWORD)  # 'REG_DWORD'
```

Also exported:

| Name                           | What it is                                                             |
|--------------------------------|------------------------------------------------------------------------|
| `is_platform_windows`          | `bool`, True on Windows (where the real `winreg` is used)              |
| `l_hive_names`                 | `frozenset` of the upper-case hive names and short forms (`HKLM`, ...) |
| `main_key_hashed_by_name`      | read-only mapping, lower-case hive name or short form to HKEY constant |
| `hive_names_hashed_by_int`     | read-only mapping, HKEY constant to its full name (`HKEY_USERS`)       |
| `reg_type_names_hashed_by_int` | read-only mapping, `REG_*` type constant to its name (`REG_SZ`)        |
| `print_info()`                 | prints the package metadata block the CLI `info` command shows         |

The three mappings are `types.MappingProxyType`: assigning to them raises.

---

### Type Alias

```python
RegData = None | bytes | int | str | list[str]
```

All registry values are one of these types.

---

### Exception Hierarchy

```
RegistryError
  RegistryConnectionError
  RegistryKeyError
    RegistryKeyNotFoundError
    RegistryKeyExistsError
    RegistryKeyCreateError
    RegistryKeyDeleteError
    RegistryKeyAccessDeniedError
    RegistryNativeError
  RegistryValueError
    RegistryValueNotFoundError
    RegistryValueDeleteError
    RegistryValueWriteError
  RegistryHKeyError
  RegistryNetworkConnectionError
  RegistryHandleInvalidError
  RegistryPlatformError
```

```python
from lib_registry import Registry, RegistryKeyNotFoundError

reg = Registry()
try:
    reg.get_value("HKCU/Software/NoSuchApp", "key")
except RegistryKeyNotFoundError:
    print("Key not found")
```

---

### Access Constants

Re-exported from `winreg` for convenience:

```python
from lib_registry import (
    KEY_READ,
    KEY_WRITE,
    KEY_ALL_ACCESS,
    KEY_WOW64_32KEY,
    KEY_WOW64_64KEY,
    KEY_QUERY_VALUE,
    KEY_SET_VALUE,
    KEY_CREATE_SUB_KEY,
    KEY_ENUMERATE_SUB_KEYS,
    KEY_NOTIFY,
    KEY_CREATE_LINK,
    KEY_EXECUTE,
)
```


## Further Documentation

- [Install Guide](INSTALL.md)
- [Development Handbook](DEVELOPMENT.md)
- [Contributor Guide](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)
- [Module Reference](docs/systemdesign/module_reference.md)
- [License](LICENSE)
