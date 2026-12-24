import asyncio
import os
import socket

import anthropic
import pytest
from anthropic import AsyncAnthropic
from conftest import NetworkBlocked


def test_a_public_address_is_refused_inside_the_process() -> None:
    with socket.socket() as connection, pytest.raises(NetworkBlocked):
        connection.connect(("93.184.215.14", 443))
    with pytest.raises(NetworkBlocked):
        socket.getaddrinfo("api.anthropic.com", 443)


def test_the_sdk_cannot_reach_the_api() -> None:
    async def call() -> None:
        async with AsyncAnthropic(api_key="test-key-not-real", max_retries=0) as client:
            await client.messages.create(
                model="claude-haiku-5-5",
                max_tokens=1,
                messages=[{"role": "user", "content": "Hello"}],
            )

    with pytest.raises(anthropic.APIConnectionError) as error:
        asyncio.run(call())

    cause: BaseException | None = error.value
    while cause is not None and not isinstance(cause, NetworkBlocked):
        cause = cause.__cause__ or cause.__context__
    assert cause is not None


def test_no_anthropic_variables() -> None:
    assert [name for name in os.environ if name.startswith("ANTHROPIC_")] == []
