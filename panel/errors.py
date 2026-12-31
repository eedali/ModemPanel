"""Errors that are safe to show to the user as they are."""

from __future__ import annotations


class PanelError(Exception):
    """An error with a readable (already translated) message and an HTTP status."""

    def __init__(self, message: str, status: int = 400, *, relogin: bool = False) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.relogin = relogin  # the session is gone; the panel has to show the login form
