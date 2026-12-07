"""Errors with a user-friendly message (shown in the UI). Details go to the logs only."""


class IngestionError(Exception):
    """Base class. `user_message` is safe to show to the user."""

    def __init__(self, user_message: str) -> None:
        super().__init__(user_message)
        self.user_message = user_message


class UnsupportedFileError(IngestionError):
    """Not one of the allowed types, or the content does not match the extension."""


class ParseError(IngestionError):
    """The file has the right type but could not be read."""


class ChunkingError(IngestionError):
    """Text was extracted, but splitting it into chunks failed."""


class EncryptedDocumentError(ParseError):
    """Password-protected or distribution-protected (배포용) document."""
