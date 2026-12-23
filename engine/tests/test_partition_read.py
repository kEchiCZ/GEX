"""Opakované čtení partice při výměně souboru jiným kontejnerem (#1528, #1562)."""

import errno
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from gexlens_engine.storage import partition_read
from gexlens_engine.storage.partition_read import read_replaced

PATH = Path("data/derived/ES/bars/2026-12-23.parquet")


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    calls: list[float] = []
    monkeypatch.setattr(time, "sleep", calls.append)
    return calls


def flaky(errors: list[Exception]) -> tuple[Callable[[Path], str], list[Path]]:
    """Čtení, které postupně vyhodí `errors` a pak uspěje."""
    attempts: list[Path] = []

    def read(path: Path) -> str:
        attempts.append(path)
        if errors:
            raise errors.pop(0)
        return "tabulka"

    return read, attempts


# Podoby změřené v logu news-enginu a API (text pyarrow, errno nemusí být nastavené)
TORN_READS = [
    FileNotFoundError(errno.ENOENT, "Failed to open local file"),
    OSError(errno.ENODATA, "No data available"),
    OSError("Could not open Parquet input source: [errno 61] No data available"),
    OSError("Unexpected end of stream: Page was smaller (1109) than expected (1115)"),
    OSError("Couldn't deserialize thrift: TProtocolException: Invalid data"),
]


@pytest.mark.parametrize("exc", TORN_READS)
def test_chyba_vymeny_souboru_se_zopakuje(exc: OSError, sleeps: list[float]) -> None:
    read, attempts = flaky([exc])
    assert read_replaced(PATH, read) == "tabulka"
    assert attempts == [PATH, PATH]
    assert sleeps == [partition_read.RETRY_DELAYS_S[0]]


def test_po_vycerpani_pokusu_projde_posledni_chyba(sleeps: list[float]) -> None:
    attempts_total = len(partition_read.RETRY_DELAYS_S) + 1
    errors: list[Exception] = [
        FileNotFoundError(errno.ENOENT, f"pokus {n}") for n in range(1, attempts_total + 1)
    ]
    read, attempts = flaky(errors)
    with pytest.raises(FileNotFoundError, match=f"pokus {attempts_total}"):
        read_replaced(PATH, read)
    assert len(attempts) == attempts_total
    assert sleeps == list(partition_read.RETRY_DELAYS_S)


@pytest.mark.parametrize(
    "exc",
    [
        PermissionError(errno.EACCES, "Permission denied"),
        OSError("Parquet magic bytes not found in footer"),
        ValueError("schema mismatch"),
    ],
)
def test_jina_chyba_projde_hned_bez_opakovani(exc: Exception, sleeps: list[float]) -> None:
    read, attempts = flaky([exc])
    with pytest.raises(type(exc)):
        read_replaced(PATH, read)
    assert attempts == [PATH]
    assert sleeps == []
