"""Pytest plugin that divides the collected tests between CI jobs.

CI_TEST_PART=1/2 keeps the first, third, fifth, ... test. 2/2 keeps the others.
"""
import os


def pytest_collection_modifyitems(items):
    part, parts = map(int, os.environ["CI_TEST_PART"].split("/"))
    if not 1 <= part <= parts:
        raise ValueError(f"CI_TEST_PART is not a part: {part}/{parts}")
    items[:] = items[part - 1::parts]
