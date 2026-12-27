"""API credentials, kept in the Windows Credential Manager.

Secrets never go into the settings file, the database or a log. Outside Windows (development)
the system keyring is used. Without a secure store, saving fails instead of falling back to a
plain file. ``SOURCEFINDER_<NAME>`` environment variables are read if nothing is stored.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

log = logging.getLogger(__name__)

SERVICE = "SourceFinder"

EBAY_CLIENT_ID = "ebay_client_id"
EBAY_CLIENT_SECRET = "ebay_client_secret"
KEEPA_API_KEY = "keepa_api_key"
SERPAPI_API_KEY = "serpapi_api_key"
NAMES = (EBAY_CLIENT_ID, EBAY_CLIENT_SECRET, KEEPA_API_KEY, SERPAPI_API_KEY)


class CredentialError(Exception):
    """The credential could not be saved or deleted. The message is shown to the user."""


def _system_backend() -> Any | None:
    """The system's secure store, or None if there is none."""
    try:
        if sys.platform == "win32":
            # Named directly: a packaged app has no entry points for keyring to search.
            from keyring.backends.Windows import WinVaultKeyring

            return WinVaultKeyring()
        import keyring

        backend = keyring.get_keyring()
        # Below 1 are the "fail" backend and those that write plain files.
        return backend if backend.priority >= 1 else None
    except Exception as exc:
        log.warning("No secure credential store: %s", type(exc).__name__)
        return None


class CredentialStore:
    def __init__(self, backend: Any | None = None) -> None:
        """``backend`` is a keyring backend; by default the system's own store."""
        self._backend = backend if backend is not None else _system_backend()

    def get(self, name: str) -> str | None:
        _check(name)
        value = None
        if self._backend is not None:
            try:
                value = self._backend.get_password(SERVICE, name)
            except Exception as exc:
                log.warning("Could not read credential %s: %s", name, type(exc).__name__)
        return value or os.environ.get(f"SOURCEFINDER_{name.upper()}") or None

    def has(self, name: str) -> bool:
        return self.get(name) is not None

    def set(self, name: str, value: str) -> None:
        _check(name)
        value = value.strip()
        if not value:
            raise CredentialError("The value is empty")
        if self._backend is None:
            raise CredentialError("This computer has no secure credential store")
        try:
            self._backend.set_password(SERVICE, name, value)
        except Exception as exc:
            # The original error may quote the value, so only its type is passed on.
            reason = type(exc).__name__
            raise CredentialError(f"The credential could not be saved ({reason})") from None

    def delete(self, name: str) -> None:
        """Remove a stored value. Deleting one that does not exist is fine."""
        _check(name)
        if self._backend is None:
            return
        try:
            if self._backend.get_password(SERVICE, name) is not None:
                self._backend.delete_password(SERVICE, name)
        except Exception as exc:
            reason = type(exc).__name__
            raise CredentialError(f"The credential could not be deleted ({reason})") from None


def _check(name: str) -> None:
    if name not in NAMES:
        raise ValueError(f"Unknown credential: {name!r}")
