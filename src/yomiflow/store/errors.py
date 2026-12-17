"""Typed store errors so callers can tell a lock refusal from a broken DB."""


class StoreError(Exception):
    """Base class for store failures."""


class MigrationError(StoreError):
    """A migration file is missing, misnumbered, or failed to apply."""


class NotFoundError(StoreError):
    """A requested row does not exist."""


class AlreadyImportedError(StoreError):
    """The same source file is already a volume of the series.

    Carries the volume id so `run` can resume that volume instead of parsing the message.
    """

    def __init__(self, message: str, volume_id: int) -> None:
        super().__init__(message)
        self.volume_id = volume_id


class VolumeTakenError(StoreError):
    """The series already has an active volume with this number."""


class HumanLockedError(StoreError):
    """A machine write targeted a translation the user edited by hand."""

    def __init__(self, segment_id: int) -> None:
        super().__init__(f"segment {segment_id} is human_locked")
        self.segment_id = segment_id
