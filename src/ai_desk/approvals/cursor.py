"""Where a page of the queue ended, as a string the caller passes back without reading it."""

import base64
from datetime import datetime
from uuid import UUID

MAX_CURSOR_LENGTH = 200


def encode_cursor(created_at: datetime, item_id: UUID) -> str:
    return base64.urlsafe_b64encode(f"{created_at.isoformat()}|{item_id}".encode()).decode()


def decode_cursor(cursor: str) -> tuple[datetime, UUID]:
    """Raises `ValueError` for anything `encode_cursor` did not make."""
    moment, _, item_id = base64.urlsafe_b64decode(cursor.encode()).decode().partition("|")
    created_at = datetime.fromisoformat(moment)
    if created_at.tzinfo is None:
        raise ValueError("a cursor's time has a zone")
    return created_at, UUID(item_id)
