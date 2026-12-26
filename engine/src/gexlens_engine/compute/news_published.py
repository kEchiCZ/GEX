"""Čas zveřejnění zprávy známý? (#2093, ADR-0065) — jediný zdroj pravdy.

Čistá funkce nad zdrojem a surovým payloadem `(source, raw)`, stejný vstup
jako tier obsahu (`news_tier.content_tier`). Pravidlo se neukládá, je
odvoditelné z uložených dat; SQL protějšek pro čtení je
`storage.sentiment.publication_time_known_sql` a jeho shodu hlídá test
ekvivalence.

Alpaca do 21. 10. 2026 12:43 UTC doručovala zprávy Benzinga s časem
zveřejnění v `created_at`. Od té chvíle posílá tiskové zprávy (fiscal.ai,
globenewswire…) v půlhodinových dávkách a `created_at` je čas doručení,
ne zveřejnění — zpoždění bývá hodiny. Zprávu Benzinga pozná odkaz
`raw.benzinga_url` na benzinga.com (do 21. 10. ho mělo 115 161 z 115 185
zpráv, od 21. 10. ani jedna z 82 853). Ostatní zdroje mají čas zveřejnění
známý.

Zpráva s neznámým časem se neukládá (sběr Alpaca) a historie se vyřazuje
ze všeho, co z času zprávy měří reakci trhu: statistiky, váhy, drift, ngram,
kontaminace, SentIndex a značky v grafu.
"""

import re
from collections.abc import Mapping

#: Zdroj, jehož čas zveřejnění závisí na payloadu (`collectors/alpaca.SOURCE_NAME`)
ALPACA_SOURCE = "alpaca"
#: Odkaz zprávy Benzinga; stejný vzor používá SQL protějšek (PostgreSQL `~`,
#: SQLite REGEXP přes Python `re.search`)
BENZINGA_URL_PATTERN = r"^https?://(www\.)?benzinga\.com/"
_BENZINGA_URL = re.compile(BENZINGA_URL_PATTERN)


def publication_time_known(source: str, raw: Mapping[str, object] | None) -> bool:
    """True, když `ts_event` zprávy je čas zveřejnění (viz docstring modulu)."""
    if source != ALPACA_SOURCE:
        return True
    url = (raw or {}).get("benzinga_url")
    return isinstance(url, str) and _BENZINGA_URL.search(url) is not None
