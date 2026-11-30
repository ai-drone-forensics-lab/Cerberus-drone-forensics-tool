"""The shared contract common.observations.v1 (issues #171 and #172).

contracts/common/observations_v1.py is the validator the producers check their envelopes with, and
docs/contracts/common-observations-v1.md is its text. The engine reads envelopes with the same validator, so a
producer and the engine cannot disagree on what holds. The module is loaded from the repository by its path, as the
migrations are, so the engine needs no entry for the repository on sys.path.
"""

import importlib.util
from pathlib import Path

PATH = Path(__file__).resolve().parents[4] / "contracts/common/observations_v1.py"


def _load():
    spec = importlib.util.spec_from_file_location("cerberus_common_observations_v1", PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


v1 = _load()
VERSION, KEY = v1.VERSION, v1.KEY
