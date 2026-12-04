from pathlib import Path

import python_accounting
from python_accounting.config import config

VENDOR = Path(__file__).resolve().parents[1] / "vendor" / "python-accounting"


def test_library_is_loaded_from_the_fork():
    assert Path(next(iter(python_accounting.__path__))).resolve().is_relative_to(VENDOR)


def test_library_configuration_is_read():
    assert config.hashing["algorithm"] == "sha256"
    assert "RECEIVABLE" in config.accounts["types"]
