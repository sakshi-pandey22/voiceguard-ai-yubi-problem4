import pytest

from src.core.config import default_settings
from src.core.engine import AuditEngine


@pytest.fixture(scope="session")
def settings():
    return default_settings()


@pytest.fixture(scope="session")
def engine(settings):
    return AuditEngine(settings)
