"""CVD podkladu — kumulativní objemová delta futures (#829).

Doplněk k `cumdelta.py`: ten měří **opční** delta tok (kolik delty se protočilo
přes opce), tohle měří tok v **podkladu** (agresivní nákupy − prodeje futures
kontraktů). Dvě různé věci, které spolu nemusí korelovat — a právě jejich
rozchod je informace, kterou ani jedna řada sama nedá.

Zdroj je dxFeed `TimeAndSale` na streamer symbolu front futures, který engine
už odebírá kvůli fallbacku spotu (#614). Event nese `aggressorSide` přímo od
burzy, takže odpadá Lee–Ready odhad — na rozdíl od opční větve tu nic
neklasifikujeme, jen sčítáme. Surové printy se NEUKLÁDAJÍ (podklad jich má
miliony za den, viz `trades_recorder`); drží se jen minutový agregát.

Kotva je táž jako u CumΔ: open Globex seance (#638), aby obě řady seděly na
tutéž osu obchodního dne a daly se číst proti sobě. Tisk se do kumulativu
přičte až uzávěrkou minuty (#1603, vzor stínu `tasty/cumdelta_dx`): roll
seance tak tisky po openu nezahodí a po restartu se kumulativ naváže z flow
partice (`restore_cum`).

Minuta je změřená, jen když spojení DXLink od minulé uzávěrky nespadlo (#2077):
uzávěrka porovná `DxLinkStream.subscribed_at` s hodnotou z minulé uzávěrky.
Jinak (reconnect, spojení bez subskripce, první uzávěrka po registraci nebo
rollu kontraktu) má minuta přírůstek i kumulativ NULL, její tisky se zahodí
a další měřená minuta pokračuje od poslední měřené úrovně — konvence mezery
CumΔ (ADR-0057 bod 3). Minuta bez obchodů při spojení bez výpadku je 0.
"""

import datetime as dt
import logging
from collections.abc import Callable
from dataclasses import dataclass

from gexlens_engine.compute.marketclock import CLOSE_HOUR, OPEN_HOUR
from gexlens_engine.compute.settle import session_bounds

logger = logging.getLogger(__name__)

#: Hodnoty `aggressorSide` z dxFeed → znaménko toku
_AGGRESSOR_SIGN = {"BUY": 1.0, "SELL": -1.0}

#: Denní pauza Globexu (16:00–17:00 CT): uzávěrka minuty po jejím začátku už
#: nenese tisky staré seance
_DAILY_PAUSE = dt.timedelta(hours=OPEN_HOUR - CLOSE_HOUR)


@dataclass(frozen=True)
class CvdRow:
    """Minutový bod řady CVD podkladu."""

    ts_min: dt.datetime
    #: Čistý objem minuty (buy − sell, v kontraktech); None = mezera (#2077)
    cvd_delta: float | None
    #: Kumulativ od open seance; None = mezera, další měřená minuta navazuje
    cvd: float | None
    #: Podíl printů s vyplněným agresorem (0–1); nízká hodnota = řada je slepá
    aggressor_share: float | None


class FuturesCvdTracker:
    """Denní agregátor CVD podkladu přes dxFeed TimeAndSale.

    Sleduje jen registrované streamer symboly (front futures per instrument),
    ostatní eventy ignoruje — týmž callbackem tečou i všechny opční printy.
    """

    def __init__(self) -> None:
        #: streamer symbol → instrument (např. "/ESU6:XCME" → "ES")
        self._streamers: dict[str, str] = {}
        self._cum: dict[str, float] = {}
        self._minute: dict[str, float] = {}
        self._trades: dict[str, int] = {}
        self._with_aggressor: dict[str, int] = {}
        #: Štítek poslední uzavřené minuty instrumentu (roll podle něj pozná
        #: rozdělanou minutu s tisky staré seance)
        self._last_close: dict[str, dt.datetime] = {}
        self._session_date: dt.date | None = None
        #: Dokončení plné subskripce DXLink po posledním (re)connectu
        #: (`DxLinkStream.subscribed_at`); napojí ho tasty větev, bez ní se nic
        #: neregistruje a minuta by měřená nebyla
        self.stream_subscribed_at: Callable[[], dt.datetime | None] = _no_stream
        #: `stream_subscribed_at` při minulé uzávěrce instrumentu (#2077); chybí =
        #: úsek minuty nezačal na spojení (start, roll kontraktu, výpadek)
        self._subscribed_at_close: dict[str, dt.datetime] = {}

    def register(self, symbol: str, streamer: str) -> None:
        """Naváže streamer front futures na instrument; opakované volání je no-op.

        Streamer se mění s rolováním kontraktu — starý se odregistruje, aby po
        rollu nepřitékal tok expirujícího kontraktu do nové řady.
        """
        if self._streamers.get(streamer) == symbol:
            return
        # Úsek rozdělané minuty začal před registrací (start) nebo nese tisky
        # starého kontraktu a nový se přihlašuje až teď (roll) → mezera (#2077)
        self._subscribed_at_close.pop(symbol, None)
        for existing, owner in list(self._streamers.items()):
            if owner == symbol and existing != streamer:
                del self._streamers[existing]
                logger.info("CVD podkladu %s: roll streameru %s → %s", symbol, existing, streamer)
        self._streamers[streamer] = symbol

    def on_event(self, event_type: str, values: list[object]) -> None:
        """EventCallback DxLinkStreamu — pořadí polí dle `tasty.stream.EVENT_FIELDS`."""
        if event_type != "TimeAndSale" or not values:
            return
        symbol = self._streamers.get(str(values[0]))
        if symbol is None:
            return  # opční print nebo neregistrovaný symbol
        self._trades[symbol] = self._trades.get(symbol, 0) + 1
        size = _number(values[3]) if len(values) > 3 else None
        aggressor = values[4] if len(values) > 4 else None
        sign = _AGGRESSOR_SIGN.get(aggressor.upper()) if isinstance(aggressor, str) else None
        if sign is None or size is None:
            return  # print bez agresora se do toku nepočítá (ale je v `trades`)
        self._with_aggressor[symbol] = self._with_aggressor.get(symbol, 0) + 1
        # Jen do minuty — do kumulativu až `close_minute` (#1603)
        self._minute[symbol] = self._minute.get(symbol, 0.0) + sign * size

    def close_minute(self, symbol: str, ts_min: dt.datetime) -> CvdRow:
        """Uzavře minutu: vrátí bod řady a vynuluje minutu.

        Měřenou minutu (spojení od minulé uzávěrky bez výpadku) přičte do
        kumulativu; minuta s výpadkem je mezera (#2077) a její tisky se zahodí.
        """
        trades = self._trades.get(symbol, 0)
        share = (self._with_aggressor.get(symbol, 0) / trades) if trades else None
        subscribed_at = self.stream_subscribed_at()
        measured = (
            subscribed_at is not None and self._subscribed_at_close.get(symbol) == subscribed_at
        )
        if subscribed_at is None:
            self._subscribed_at_close.pop(symbol, None)
        else:
            self._subscribed_at_close[symbol] = subscribed_at
        if measured:
            minute = self._minute.get(symbol, 0.0)
            self._cum[symbol] = self._cum.get(symbol, 0.0) + minute
            row = CvdRow(
                ts_min=ts_min, cvd_delta=minute, cvd=self._cum[symbol], aggressor_share=share
            )
        else:
            row = CvdRow(ts_min=ts_min, cvd_delta=None, cvd=None, aggressor_share=share)
        self._clear_minute(symbol)
        self._last_close[symbol] = ts_min
        return row

    def _clear_minute(self, symbol: str) -> None:
        self._minute[symbol] = 0.0
        self._trades[symbol] = 0
        self._with_aggressor[symbol] = 0

    def roll_session(self, session_date: dt.date) -> bool:
        """Reset kumulativu na hranici Globex seance (#638) — stejná kotva jako CumΔ.

        Maže jen kumulativy (#1603): rozdělaná minuta nese tisky od openu, které
        přišly před prvním cyklem nové seance (callback streamu běží mimo
        minutový cyklus), a ty patří do první minuty nové seance. Výjimka je
        instrument, který od začátku pauzy minutu neuzavřel (front future
        registrovaný bez běžící pipeline: watchlist nad stropem, cooldown) —
        jeho rozdělaná minuta nese tok staré seance a zahodí se. Volají ho
        primáry všech instrumentů; reset provede první v pořadí a platí pro
        všechny. První volání po startu jen zafixuje seanci BEZ resetu — úroveň
        běžící seance naváže `restore_cum`.
        """
        if self._session_date == session_date:
            return False
        first = self._session_date is None
        self._session_date = session_date
        if first:
            return False
        self._cum.clear()
        cutoff = session_bounds(session_date)[0] - _DAILY_PAUSE
        for symbol in list(self._minute):
            last = self._last_close.get(symbol)
            if last is None or last < cutoff:
                self._clear_minute(symbol)
        return True

    def has_level(self, symbol: str) -> bool:
        """Má instrument v běžící seanci úroveň (uzavřená minuta nebo navázání)?"""
        return symbol in self._cum

    def restore_cum(self, symbol: str, base: float) -> bool:
        """Naváže kumulativ z flow partice po restartu uprostřed seance (#638, #1603).

        Jen instrument, který v seanci ještě úroveň nemá — pipeline založená
        znovu uprostřed seance (roll expirace v settle, návrat do watchlistu)
        sdílí tracker a základ by jinak přičetla podruhé. Vrací, zda navázal.
        """
        if symbol in self._cum:
            return False
        self._cum[symbol] = base
        return True

    def is_tracking(self, symbol: str) -> bool:
        """Má instrument registrovaný streamer? Bez něj je řada jen prázdná."""
        return symbol in self._streamers.values()

    def status_fields(self) -> dict[str, object]:
        """Diagnostika do /status: co který instrument sleduje a kolik toho vidí.

        Bez tohohle nejde odlišit tři různé stavy, které v parquet vypadají
        stejně (CVD = 0): streamer není registrovaný, registrovaný je ale
        printy nechodí, nebo chodí bez `aggressorSide`.
        """
        per_symbol: dict[str, object] = {}
        for streamer, symbol in self._streamers.items():
            trades = self._trades.get(symbol, 0)
            per_symbol[symbol] = {
                "streamer": streamer,
                "trades_minute": trades,
                "with_aggressor_minute": self._with_aggressor.get(symbol, 0),
                # Živá úroveň: uzavřené minuty + rozdělaná (do kumulativu jde
                # až `close_minute`, #1603)
                "cum": round(self._cum.get(symbol, 0.0) + self._minute.get(symbol, 0.0), 1),
            }
        return {"futures_cvd": per_symbol}


def _no_stream() -> dt.datetime | None:
    """Výchozí stav bez tasty větve: spojení DXLink není."""
    return None


def _number(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return None if number != number else number  # NaN → None
