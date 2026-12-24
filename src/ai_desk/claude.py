import httpx2
from anthropic import AsyncAnthropic

from ai_desk.config import Settings

TIMEOUT_SECONDS = 30.0
# One turn is one request: a retry would be spend that no usage block reports.
MAX_RETRIES = 0


def create_client(
    settings: Settings, *, http_client: httpx2.AsyncClient | None = None
) -> AsyncAnthropic | None:
    """A client for the configured key, or None when there is no key."""
    if settings.anthropic_api_key is None:
        return None
    return AsyncAnthropic(
        # Passed explicitly so that no other credential source is consulted.
        api_key=settings.anthropic_api_key.get_secret_value(),
        timeout=TIMEOUT_SECONDS,
        max_retries=MAX_RETRIES,
        http_client=http_client,
    )
