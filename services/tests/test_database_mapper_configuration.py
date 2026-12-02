"""ORM mapper configuration (issue #2416).

Worker threads construct settings rows on first request. Mapper
configuration must succeed eagerly at daemon startup and never
depend on which thread triggers it first.
"""

from __future__ import annotations

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import configure_mappers


def test_all_database_mappers_configure() -> None:
    """Every registered model mapper configures without errors."""
    from airunner_services.database import models

    configure_mappers()
    mapped = [
        getattr(models, name)
        for name in models.__all__
        if hasattr(getattr(models, name), "__mapper__")
    ]
    assert any(cls.__name__ == "GeneratorSettings" for cls in mapped)
    for cls in mapped:
        assert sa_inspect(cls).configured
    from airunner_services.database.models.ai_models import AIModels

    relationship = sa_inspect(AIModels).relationships["generator_settings"]
    assert relationship.mapper.class_.__name__ == "GeneratorSettings"
