"""Typed exception hierarchy for registry operations."""

from collections.abc import Callable
from functools import partial


class RegistryError(Exception):
    """Base exception for all registry operations."""


class RegistryConnectionError(RegistryError):
    """Raised when a registry connection cannot be established."""


class RegistryKeyError(RegistryError):
    """Base exception for registry key operations."""


class RegistryValueError(RegistryError):
    """Base exception for registry value operations."""


class RegistryHKeyError(RegistryError):
    """Raised when an invalid HKEY constant or name is used."""


class RegistryKeyNotFoundError(RegistryKeyError):
    """Raised when a registry key does not exist."""


class RegistryKeyExistsError(RegistryKeyError):
    """Raised when a registry key already exists and exist_ok is False."""


class RegistryKeyCreateError(RegistryKeyError):
    """Raised when a registry key cannot be created."""


class RegistryKeyDeleteError(RegistryKeyError):
    """Raised when a registry key cannot be deleted."""


class RegistryValueNotFoundError(RegistryValueError):
    """Raised when a registry value does not exist."""


class RegistryValueDeleteError(RegistryValueError):
    """Raised when a registry value cannot be deleted."""


class RegistryValueWriteError(RegistryValueError):
    """Raised when a registry value cannot be written."""


class RegistryHandleInvalidError(RegistryError):
    """Raised when a registry handle is invalid."""


class RegistryNetworkConnectionError(RegistryError):
    """Raised when a remote computer cannot be reached."""


class RegistryKeyAccessDeniedError(RegistryKeyError):
    """Raised by the raw reader when the caller may not read a registry key."""


class RegistryPlatformError(RegistryError):
    """Raised when a feature needs the real Windows registry and this is not Windows."""


class RegistryHiveError(RegistryError):
    """Raised when a file is not a registry hive this library can read."""


class RegistryHiveDamagedError(RegistryHiveError, RegistryKeyError):
    """Raised for one record of a hive file that does not hold what it should.

    It is a ``RegistryKeyError`` too, so a walk that notes such an error per key and goes on handles
    a damaged file and the live registry alike.

    Attributes:
        offset: Where in the file the damaged record starts.
    """

    def __init__(self, message: str, *, offset: int) -> None:
        super().__init__(message)
        self.offset = offset

    def __reduce__(self) -> tuple[Callable[..., "RegistryHiveDamagedError"], tuple[object, ...]]:
        """Rebuild with the keyword argument, which the inherited method leaves out."""
        return partial(type(self), offset=self.offset), self.args


class RegistryNativeError(RegistryKeyError):
    """Raised by the raw reader for a Windows status no other exception describes.

    Attributes:
        ntstatus: The NTSTATUS code Windows returned, as an unsigned 32-bit number.
    """

    def __init__(self, message: str, *, ntstatus: int) -> None:
        super().__init__(message)
        self.ntstatus = ntstatus

    def __reduce__(self) -> tuple[Callable[..., "RegistryNativeError"], tuple[object, ...]]:
        """Rebuild with the keyword argument, which the inherited method leaves out."""
        return partial(type(self), ntstatus=self.ntstatus), self.args
