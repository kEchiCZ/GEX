"""Čtení partice, kterou jiný kontejner právě vyměňuje (#1528, #1562).

Engine (a news-engine u SentIndexu) zveřejňuje partice přes `.tmp` + `os.replace`
(`parquet_store`). Pro čtenáře z jiného kontejneru (API, news-engine) to na bind
mountu Docker Desktopu atomické není: ve chvíli výměny čtení selže, přestože soubor
před výměnou i po ní existuje. Změřené podoby v logu news-enginu 10. 10.–4. 11. 2026
a API 14. 10. 2026: `FileNotFoundError` (errno 2), errno 61 „No data available“,
„Page was smaller“ a „Couldn't deserialize thrift“. Každé selhání se v dalším cyklu
doměřilo, výměna souboru je tedy krátká.

`read_replaced` proto čtení omezeně zopakuje. Po vyčerpání pokusů výjimka projde
dál: chyba čtení není den bez dat. Chybějící partici (den bez dat) rozlišuje volající
přes `exists()` před čtením, sem chybějící soubor nepatří.
"""

from __future__ import annotations

import errno
import logging
import time
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

#: Pauzy před opakováním: tři pokusy, nejvýš 0,7 s čekání navíc. Čte se mimo
#: smyčku událostí (vlákno API endpointu, `asyncio.to_thread` v news-enginu).
RETRY_DELAYS_S: tuple[float, ...] = (0.2, 0.5)

#: Texty chyb pyarrow při čtení rozpracované výměny (errno u nich nemusí být nastavené)
TORN_READ_MARKERS: tuple[str, ...] = (
    "No data available",
    "Page was smaller",
    "Couldn't deserialize thrift",
)


def is_torn_read(exc: OSError) -> bool:
    """Chyba odpovídá čtení souboru uprostřed `os.replace` z jiného kontejneru."""
    if isinstance(exc, FileNotFoundError) or exc.errno == errno.ENODATA:
        return True
    text = str(exc)
    return any(marker in text for marker in TORN_READ_MARKERS)


def read_replaced[T](path: Path, read: Callable[[Path], T]) -> T:
    """`read(path)` s opakováním po chybě rozpracované výměny; jiná chyba projde hned."""
    for attempt, delay in enumerate(RETRY_DELAYS_S, start=1):
        try:
            return read(path)
        except OSError as exc:
            if not is_torn_read(exc):
                raise
            logger.warning(
                "Čtení partice %s selhalo při výměně souboru (%s) — pokus %d/%d za %.1f s",
                path,
                exc,
                attempt + 1,
                len(RETRY_DELAYS_S) + 1,
                delay,
            )
            time.sleep(delay)
    return read(path)
