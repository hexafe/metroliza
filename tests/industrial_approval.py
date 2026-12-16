"""Write explicit, isolated review evidence for synthetic connector tests."""

from metroliza.industrial.industrial_data_repository import IndustrialDataRepository
from metroliza.industrial.industrial_source_config import save_source_profiles_to_config


def approved_file(tmp_path, *profiles):
    path = tmp_path / "sources.yaml"
    save_source_profiles_to_config(path, profiles)
    return path


def approved_cache_sources(tmp_path, database):
    return approved_file(tmp_path, *IndustrialDataRepository(database).list_source_profiles())
