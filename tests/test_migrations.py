from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"


@pytest.mark.integration
def test_alembic_upgrade_head_is_clean(database_url: str) -> None:
    command.upgrade(Config(ALEMBIC_INI), "head")
