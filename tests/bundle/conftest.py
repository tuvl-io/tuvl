from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _restore_datasource_registries() -> Iterator[None]:
    """A started bundle loads its datasources into process-wide registries and the engine's close does
    not undo that; put them back so tests that follow still see the primary datasource they expect."""
    from tuvl.core.datasources import loader, postgres

    registry = dict(loader.DATASOURCE_REGISTRY)
    primary = loader.PRIMARY_DS, postgres._PRIMARY_DS
    yield
    loader.DATASOURCE_REGISTRY.clear()
    loader.DATASOURCE_REGISTRY.update(registry)
    loader.PRIMARY_DS, postgres._PRIMARY_DS = primary
