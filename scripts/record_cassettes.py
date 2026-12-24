"""Re-record the recordable cassettes against the live API. Run with `make record`."""

import asyncio
import sys

import httpx2
from claude_replay import CASSETTE_DIR, RecordingTransport, write_cassette
from scenarios import SCENARIOS, Scenario

from ai_desk.claude import create_client
from ai_desk.config import Settings, get_settings
from ai_desk.triage.agent import run_triage
from ai_desk.triage.directory import FixtureDirectory


async def record(settings: Settings, scenario: Scenario) -> bool:
    transport = RecordingTransport(httpx2.AsyncHTTPTransport())
    client = create_client(settings, http_client=httpx2.AsyncClient(transport=transport))
    if client is None:
        sys.exit("ANTHROPIC_API_KEY is not set")
    async with client:
        outcome = await run_triage(
            client,
            scenario.inquiry,
            model=settings.anthropic_model,
            directory=FixtureDirectory(),
        )
    failed = any(item["response"]["status"] != 200 for item in transport.interactions)
    if outcome.status != "ok" or failed:
        print(f"{scenario.name}: not saved ({outcome.error_code or 'a request was retried'})")
        return False
    write_cassette(CASSETTE_DIR / f"{scenario.name}.json", scenario.name, transport.interactions)
    print(f"{scenario.name}: saved, {outcome.turns} turns, USD {outcome.cost_usd}")
    return True


async def main() -> int:
    settings = get_settings()
    if settings.anthropic_api_key is None:
        sys.exit("ANTHROPIC_API_KEY is not set")
    saved = [await record(settings, scenario) for scenario in SCENARIOS if scenario.recordable]
    return 0 if all(saved) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
