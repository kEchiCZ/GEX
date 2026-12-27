"""Hlídač neplatného grantu tastytrade (#2103, rozhodnutí vlastníka 27. 12. 2026: 2 A).

Neplatný grant (`400 invalid_grant` z `/oauth/token`, stav `TastySession.grant_error`)
se sám nespraví: engine nezíská nový token a tasty větev stojí, dokud vlastník
nevydá nový grant a nerestartuje engine. 24.–25. 12. 2026 tak tasty na PC stálo
40 h a o příčině nepřišlo žádné upozornění.

Hlásí se při vzniku a pak nejvýš jednou denně, dokud stav trvá — **i při zavřeném
trhu**. Výjimka z brány „očekávají se data?“ (AGENTS.md, vedle hlídky RSS #1451):
hlídač reaguje na výslovné odmítnutí grantu, ne na ticho, a grant je potřeba
vyměnit dřív, než trh otevře. Přechodné chyby (5xx, síť) stav nevytvoří, takže
výjimku nemají. Stav „ohlášeno“ je v paměti: po restartu enginu se trvající
neplatný grant ohlásí znovu první obnovou tokenu.
"""

import datetime as dt

from gexlens_engine.tasty.session import INVALID_GRANT, GrantError

#: Připomínka trvajícího stavu: nejvýš jednou denně (rozhodnutí 2 A, #2103)
REMIND_AFTER = dt.timedelta(days=1)


def grant_alert_message(error: GrantError, now: dt.datetime, *, cumdelta_prints: bool) -> str:
    """Text alertu `tasty_grant_invalid`; dopad na CumΔ jen pod tisky (v6, ADR-0057)."""
    hours = int((now - error.since).total_seconds() // 3600)
    lasting = f" už {hours} h" if hours >= 1 else ""
    impact = "záloha za IBKR a křížová kontrola"
    if cumdelta_prints:
        impact += " i CumΔ z tisků"
    return (
        f"Grant tastytrade je neplatný{lasting} ({INVALID_GRANT}: {error.description}) — "
        f"engine nezíská nový token, stream tastytrade skončí nejpozději s vypršením "
        f"quote tokenu a s ním {impact}; vydej nový grant a restartuj engine "
        f"(ADMIN-MANUAL „Vydání a odvolání grantu (#620)“)"
    )


class GrantWatch:
    """Alert při vzniku neplatného grantu a pak nejvýš jednou za `remind_after`."""

    def __init__(self, *, cumdelta_prints: bool, remind_after: dt.timedelta = REMIND_AFTER):
        self._cumdelta_prints = cumdelta_prints
        self._remind_after = remind_after
        self._alerted_at: dt.datetime | None = None

    def check(self, now: dt.datetime, error: GrantError | None) -> str | None:
        """Text alertu, když je čas hlásit, jinak None; volá se z minutové smyčky.

        Rozvrh trhu se záměrně nečte (výjimka z brány, viz docstring modulu).
        Platná obnova tokenu (`error` None) stav nuluje, další neplatnost je nový vznik.
        """
        if error is None:
            self._alerted_at = None
            return None
        if self._alerted_at is not None and now - self._alerted_at < self._remind_after:
            return None
        self._alerted_at = now
        return grant_alert_message(error, now, cumdelta_prints=self._cumdelta_prints)
