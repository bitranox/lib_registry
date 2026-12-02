"""CLI adapter wiring registry helpers into a rich-click interface.

Expose a stable command-line surface using rich-click for consistent,
beautiful terminal output. The CLI delegates to the registry module while
maintaining clean separation of concerns.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass

import rich_click as click
from rich.console import Console
from rich.style import Style
from rich.table import Table
from rich.traceback import Traceback
from rich.traceback import install as install_rich_traceback
from rich.tree import Tree

from . import __init__conf__
from ._cli_helpers import (
    TYPE_NAMES,
    CopyCount,
    JsonStream,
    build_tree,
    copy_recursive,
    copy_values,
    diff_keys,
    diff_to_human,
    echo_json,
    echo_search_hit,
    list_document,
    list_human,
    parse_value_and_type,
    search_recursive,
    tree_document,
    value_to_json,
)
from ._helpers import get_key_as_string, get_value_type_as_string
from .exceptions import (
    RegistryError,
    RegistryValueDeleteError,
    RegistryValueNotFoundError,
)
from .records import RegValue
from .registry import Registry
from .typed_click import argument, option, version_option

__all__ = [
    "CLICK_CONTEXT_SETTINGS",
    "CliContext",
    "cli",
    "console",
    "main",
]

#: Shared Click context flags for consistent help output.
CLICK_CONTEXT_SETTINGS = {"help_option_names": ["-h", "--help"]}

#: Console for rich output
console = Console()

#: Style for error messages when traceback is suppressed
_ERROR_STYLE = Style(color="red", bold=True)


@dataclass
class CliContext:
    """Typed context object for Click's ``ctx.obj``.

    :func:`main` hands one to click; the root callback fills it from the parsed global options, so
    :func:`main` reads the ``--traceback`` flag as click parsed it (the last one given wins). Until
    that callback runs ``traceback`` holds its default, so an error raised before it shows one.

    Attributes:
        traceback: Whether to show full Python traceback on errors.
        quiet: Suppress non-error output.
        json_output: Emit JSON instead of human-readable output.
        computer: Remote computer name for registry connections.

    """

    traceback: bool = True
    quiet: bool = False
    json_output: bool = False
    computer: str | None = None


def _exit_code_from(exc: SystemExit) -> int:
    """Extract integer exit code from SystemExit.

    Examples:
        >>> _exit_code_from(SystemExit(0))
        0
        >>> _exit_code_from(SystemExit(42))
        42
        >>> _exit_code_from(SystemExit("error"))
        1
        >>> _exit_code_from(SystemExit(None))
        0

    """
    if isinstance(exc.code, int):
        return exc.code
    return 1 if exc.code else 0


def _make_registry(ctx: click.Context) -> Registry:
    """Create a Registry using the global --computer option if set."""
    cli_ctx = ctx.ensure_object(CliContext)
    if cli_ctx.computer:
        return Registry(computer_name=cli_ctx.computer)
    return Registry()


def _is_json(ctx: click.Context) -> bool:
    return ctx.ensure_object(CliContext).json_output


def _is_quiet(ctx: click.Context) -> bool:
    return ctx.ensure_object(CliContext).quiet


# ---------------------------------------------------------------------------
# Root command group
# ---------------------------------------------------------------------------


@click.group(
    help=__init__conf__.title,
    context_settings=CLICK_CONTEXT_SETTINGS,
    invoke_without_command=True,
)
@version_option(
    version=__init__conf__.version,
    prog_name=__init__conf__.shell_command,
    message=f"{__init__conf__.shell_command} version {__init__conf__.version}",
)
@option("--traceback/--no-traceback", is_flag=True, default=True, help="Show full Python traceback on errors (default: enabled)")
@option("-q", "--quiet", is_flag=True, default=False, help="Suppress non-error output")
@option("--json", "json_output", is_flag=True, default=False, help="Emit JSON output (for scripting)")
@option("--computer", default=None, help="Connect to remote computer registry")
@click.pass_context
def cli(ctx: click.Context, *, traceback: bool, quiet: bool, json_output: bool, computer: str | None) -> None:
    """Root command storing global flags.

    Examples:
        >>> from click.testing import CliRunner
        >>> runner = CliRunner()
        >>> result = runner.invoke(cli, ["info"])
        >>> result.exit_code
        0

    """
    cli_ctx = ctx.ensure_object(CliContext)
    cli_ctx.traceback = traceback
    if traceback:
        install_rich_traceback(show_locals=True)
    cli_ctx.quiet = quiet
    cli_ctx.json_output = json_output
    cli_ctx.computer = computer

    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@cli.command("info", context_settings=CLICK_CONTEXT_SETTINGS)
@click.pass_context
def cli_info(ctx: click.Context) -> None:
    """Print resolved metadata so users can inspect installation details."""
    if _is_json(ctx):
        echo_json(
            {
                "name": __init__conf__.name,
                "title": __init__conf__.title,
                "version": __init__conf__.version,
                "homepage": __init__conf__.homepage,
                "author": __init__conf__.author,
                "author_email": __init__conf__.author_email,
                "shell_command": __init__conf__.shell_command,
            }
        )
        return
    __init__conf__.print_info()


@cli.command("get", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@argument("value_name", default="")
@option("--type", "show_type", is_flag=True, help="Also display the registry type")
@option("--default", "use_default", is_flag=True, help="Read the unnamed default value")
@click.pass_context
def cli_get(ctx: click.Context, *, key: str, value_name: str, show_type: bool, use_default: bool) -> None:
    """Read a registry value and print it to stdout."""
    registry = _make_registry(ctx)
    if use_default:
        value_name = ""
    if _is_json(ctx):
        typed = registry.get_value_ex(key, value_name)
        click.echo(json.dumps(value_to_json(RegValue(value_name, typed.data, typed.reg_type))))
    elif show_type:
        typed = registry.get_value_ex(key, value_name)
        click.echo(f"{get_value_type_as_string(typed.reg_type)}: {typed.data}")
    else:
        click.echo(registry.get_value(key, value_name))


@cli.command("set", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@argument("value_name")
@argument("data")
@option("--type", "value_type", type=click.Choice(TYPE_NAMES, case_sensitive=False), default=None, help="Registry type (REG_SZ if omitted)")
@option("--default", "use_default", is_flag=True, help="Write the unnamed default value (VALUE_NAME ignored)")
@click.pass_context
def cli_set(ctx: click.Context, *, key: str, value_name: str, data: str, value_type: str | None, use_default: bool) -> None:
    """Write a registry value. Stored as REG_SZ unless --type is given."""
    registry = _make_registry(ctx)
    if use_default:
        value_name = ""
    parsed = parse_value_and_type(data, value_type)
    registry.set_value(key, value_name, parsed.data, parsed.reg_type)


@cli.command("delete-value", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@argument("value_name")
@option("--force", is_flag=True, help="Suppress error if value does not exist")
@click.pass_context
def cli_delete_value(ctx: click.Context, *, key: str, value_name: str, force: bool) -> None:
    """Delete a registry value."""
    registry = _make_registry(ctx)
    try:
        registry.delete_value(key, value_name)
    except (RegistryValueNotFoundError, RegistryValueDeleteError):
        if not force:
            raise


@cli.command("list", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@option("--keys", "show_keys", is_flag=True, help="Show subkeys only")
@option("--values", "show_values", is_flag=True, help="Show values only")
@option("--recursive", "-r", is_flag=True, help="Recurse into subkeys")
@click.pass_context
def cli_list(ctx: click.Context, *, key: str, show_keys: bool, show_values: bool, recursive: bool) -> None:
    """List subkeys and values of a registry key."""
    registry = _make_registry(ctx)
    show_all = not show_keys and not show_values
    if _is_json(ctx):
        echo_json(list_document(registry, key, show_keys=show_all or show_keys, show_values=show_all or show_values, recursive=recursive))
    else:
        list_human(registry, key, show_keys=show_all or show_keys, show_values=show_all or show_values, recursive=recursive, indent=0)


@cli.command("exists", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@click.pass_context
def cli_exists(ctx: click.Context, key: str) -> None:
    """Check if a registry key exists. Exit code 0 if yes, 1 if no."""
    registry = _make_registry(ctx)
    if not registry.key_exist(key):
        raise SystemExit(1)


@cli.command("create-key", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@option("--parents", is_flag=True, help="Create intermediate parent keys")
@click.pass_context
def cli_create_key(ctx: click.Context, *, key: str, parents: bool) -> None:
    """Create a registry key."""
    _make_registry(ctx).create_key(key, parents=parents)


@cli.command("delete-key", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@option("--recursive", is_flag=True, help="Delete subkeys recursively")
@option("--force", is_flag=True, help="Suppress error if key does not exist")
@click.pass_context
def cli_delete_key(ctx: click.Context, *, key: str, recursive: bool, force: bool) -> None:
    """Delete a registry key."""
    _make_registry(ctx).delete_key(key, delete_subkeys=recursive, missing_ok=force)


@cli.command("export", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@argument("file", type=click.Path())
@click.pass_context
def cli_export(ctx: click.Context, key: str, file: str) -> None:
    """Export a registry key subtree to a file."""
    _make_registry(ctx).save_key(key, file)


@cli.command("import", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@argument("sub_key")
@argument("file", type=click.Path(exists=True))
@click.pass_context
def cli_import(ctx: click.Context, key: str, sub_key: str, file: str) -> None:
    """Import a registry subtree from a file into KEY\\SUB_KEY."""
    _make_registry(ctx).load_key(key, sub_key, file)


@cli.command("search", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@option("--name", "name_pattern", default=None, help="Filter values by name (glob pattern)")
@option("--data", "data_pattern", default=None, help="Filter values by data content (glob pattern)")
@click.pass_context
def cli_search(ctx: click.Context, key: str, name_pattern: str | None, data_pattern: str | None) -> None:
    """Search for values matching a pattern under a registry key."""
    registry = _make_registry(ctx)
    hits = search_recursive(registry, key, name_pattern, data_pattern)
    if _is_json(ctx):
        echo_json(JsonStream(hit.to_json() for hit in hits))
    else:
        for hit in hits:
            echo_search_hit(hit)


@cli.command("users", context_settings=CLICK_CONTEXT_SETTINGS)
@click.pass_context
def cli_users(ctx: click.Context) -> None:
    """List Windows user SIDs with resolved usernames."""
    registry = _make_registry(ctx)
    entries = [(sid, _resolve_username(registry, sid)) for sid in registry.sids()]
    if _is_json(ctx):
        click.echo(json.dumps([{"sid": s, "username": u} for s, u in entries], indent=2))
    else:
        table = Table(title="Registry Users")
        table.add_column("SID", style="cyan")
        table.add_column("Username", style="green")
        for sid, username in entries:
            table.add_row(sid, username)
        console.print(table)


@cli.command("sid", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("sid_value")
@click.pass_context
def cli_sid(ctx: click.Context, sid_value: str) -> None:
    """Resolve a SID to a username."""
    registry = _make_registry(ctx)
    username = registry.username_from_sid(sid_value)
    if _is_json(ctx):
        click.echo(json.dumps({"sid": sid_value, "username": username}))
    else:
        click.echo(username)


@cli.command("whoami", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("username")
@click.pass_context
def cli_whoami(ctx: click.Context, username: str) -> None:
    """Resolve a username to its SID (reverse lookup)."""
    registry = _make_registry(ctx)
    sid = registry.sid_from_username(username)
    if _is_json(ctx):
        click.echo(json.dumps({"username": username, "sid": sid}))
    else:
        click.echo(sid)


@cli.command("tree", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@option("--depth", default=3, type=int, help="Maximum depth to display (default: 3)")
@click.pass_context
def cli_tree(ctx: click.Context, key: str, depth: int) -> None:
    """Display a visual tree of registry keys."""
    registry = _make_registry(ctx)
    if _is_json(ctx):
        echo_json(tree_document(registry, key, depth))
    else:
        label = get_key_as_string(key)
        tree = Tree(f"[bold]{label}[/bold]")
        build_tree(registry, key, tree, depth)
        console.print(tree)


@cli.command("copy", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("src_key")
@argument("dst_key")
@option("--recursive", is_flag=True, help="Copy subkeys recursively")
@click.pass_context
def cli_copy(ctx: click.Context, *, src_key: str, dst_key: str, recursive: bool) -> None:
    """Copy values (and optionally subkeys) from SRC_KEY to DST_KEY."""
    registry = _make_registry(ctx)
    registry.create_key(dst_key, parents=True)
    values_copied = copy_values(registry, src_key, dst_key)
    below = copy_recursive(registry, src_key, dst_key) if recursive else CopyCount(values=0, keys=0)
    if _is_quiet(ctx):
        return
    if _is_json(ctx):
        echo_json(
            {
                "source": src_key,
                "destination": dst_key,
                "recursive": recursive,
                "values_copied": values_copied + below.values,
                "keys_copied": below.keys,
            }
        )
        return
    click.echo(f"Copied {src_key} -> {dst_key}")


@cli.command("rename", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key")
@argument("old_name")
@argument("new_name")
@click.pass_context
def cli_rename(ctx: click.Context, key: str, old_name: str, new_name: str) -> None:
    """Rename a registry value (copy + delete)."""
    registry = _make_registry(ctx)
    typed = registry.get_value_ex(key, old_name)
    registry.set_value(key, new_name, typed.data, typed.reg_type)
    registry.delete_value(key, old_name)
    if _is_quiet(ctx):
        return
    if _is_json(ctx):
        echo_json({"key": key, "old_name": old_name, "new_name": new_name, "type": get_value_type_as_string(typed.reg_type)})
        return
    click.echo(f"Renamed {old_name} -> {new_name}")


@cli.command("diff", context_settings=CLICK_CONTEXT_SETTINGS)
@argument("key_a")
@argument("key_b")
@click.pass_context
def cli_diff(ctx: click.Context, key_a: str, key_b: str) -> None:
    """Compare two registry key subtrees and show differences."""
    registry = _make_registry(ctx)
    diffs = diff_keys(registry, key_a, key_b)
    if _is_json(ctx):
        echo_json(JsonStream(diff.to_json() for diff in diffs))
        return
    found = False
    for diff in diffs:
        found = True
        for line in diff_to_human(diff, key_a=key_a, key_b=key_b):
            click.echo(line)
    if not found:
        click.echo("No differences found.")


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _resolve_username(registry: Registry, sid: str) -> str:
    """Resolve username from SID, returning '(unknown)' on failure."""
    try:
        return registry.username_from_sid(sid)
    except RegistryError:
        return "(unknown)"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    """Execute the CLI and return the exit code.

    Examples:
        >>> main(["info"])  # doctest: +ELLIPSIS
        Info for lib_registry:
        ...
        0

    """
    # click's own parse decides --traceback/--no-traceback (last one wins) and records it in the
    # context object; a raw scan of argv would also read an option's value, or the interpreter's
    # own arguments for main([]).
    context = CliContext()
    try:
        cli(args=argv, standalone_mode=False, prog_name=__init__conf__.shell_command, obj=context)
        return 0
    except SystemExit as exc:
        return _exit_code_from(exc)
    except click.ClickException as exc:
        # A usage error click raises while parsing, before the root callback records the flag.
        exc.show()
        return exc.exit_code
    except Exception as exc:
        _print_error(exc, show_traceback=context.traceback)
        return 1


def _print_error(exc: Exception, *, show_traceback: bool) -> None:
    """Print error to console with or without full traceback."""
    if show_traceback:
        tb = Traceback.from_exception(type(exc), exc, exc.__traceback__, show_locals=True, width=120)
        console.print(tb)
    else:
        console.print(f"Error: {type(exc).__name__}: {exc}", style=_ERROR_STYLE)
