"""Cache posledního úspěšného IBKR discovery per symbol (#1153, varianta A).

Založení pipeline stálo stoprocentně na IBKR sec-def farmě: front futures
(`reqContractDetails`), opční řetěz (`reqSecDefOptParams`) a úvodní spot
z IBKR tickeru. Když IBKR vypadne dřív, než se pipeline založí (souběh
s mobilem = Error 1100, restart enginu během výpadku), tasty větev má spot,
řetěz, OI i svíčky, ale nemá co obsloužit — 14. 9. 2026 tak NQ stál celé
odpoledne bez grafu, zatímco ES (založený minutu před výpadkem) jel z tasty.

Řešení: poslední úspěšné discovery se uloží do JSON v `derived/` a při
selhání IBKR se z něj pipeline založí („degradovaný start"). IBKR převezme
po zotavení stejnými fallbacky jako u běžící pipeline (#614). Cache je
**jen pro start** — nic z ní se nemíchá do dat (ADR-0025 pravidlo 2) a
degradace je viditelná (alert + log, pravidlo 5).

Co cache zvládne a co ne: expirace jsou z IBKR známé týdny dopředu, takže
i pár dní starý záznam obsahuje dnešní 0DTE; strikes se od discovery
mohou lišit — pásmo se roztahuje za běhu (ADR-0002) a chybějící vzdálené
striky doplní další úspěšné discovery. Bez jediného úspěšného discovery
v historii (čistá instalace) fallback není.

Když cache nejde použít (roll date front kontraktu, záznam starší než
`MAX_AGE_DAYS`), sestaví se definice z tastytrade (`tasty_discovery`, #1986,
ADR-0025 dodatek 14. 12. 2026): podklad podle téhož roll pravidla a řetěz
jeho opcí. Podklad z tasty nemá IBKR `conId` — kvalifikuje se až po návratu IBKR.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import asdict, dataclass
from pathlib import Path

from gexlens_engine.compute.expiry_calendar import front_contract_eligible
from gexlens_engine.ibkr.discovery import ExpiryInfo
from gexlens_engine.instruments import expiry_expired
from gexlens_engine.tasty.symbols import TastyDefinitions
from gexlens_engine.ticker import pinned_contract

logger = logging.getLogger(__name__)

#: Starší záznam se nepoužije: striky i tradingClass mohly za tu dobu odjet
MAX_AGE_DAYS = 14
CACHE_FILENAME = "discovery_cache.json"
#: Zdroj definic degradovaného startu: poslední IBKR discovery, nebo tastytrade (#1986)
SOURCE_CACHE = "cache"
SOURCE_TASTY = "tasty"


@dataclass(frozen=True)
class FrontFuture:
    """Front futures kontrakt tak, jak ho vrátilo IBKR discovery."""

    symbol: str
    con_id: int
    exchange: str
    multiplier: str
    last_trade_date: str  # YYYYMMDD
    local_symbol: str
    trading_class: str


@dataclass(frozen=True)
class CachedDiscovery:
    symbol: str
    stored_at: dt.datetime
    front: FrontFuture
    expiries: tuple[ExpiryInfo, ...]
    source: str = SOURCE_CACHE

    @property
    def source_label(self) -> str:
        """Zdroj pro log a alert degradovaného startu."""
        return "definic tastytrade" if self.source == SOURCE_TASTY else "cache"

    def unexpired(self, now: dt.datetime) -> tuple[ExpiryInfo, ...]:
        """Expirace se settle v budoucnu (řazení discovery = podle expirace):
        dnešní po settle už ne (#1331), standardní kvartální třída po SOQ
        (#1189), týdenní série na kvartální datum až odpoledne (#1366)."""
        return tuple(
            info
            for info in self.expiries
            if not expiry_expired(info.expiry, now, info.trading_class, self.symbol)
        )


class DiscoveryCache:
    """JSON soubor {symbol: záznam}; zápis celý (soubory jsou malé, symbolů pár)."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def _read_all(self) -> dict[str, object]:
        if not self._path.exists():
            return {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Discovery cache %s nejde načíst (%s) — ignoruje se", self._path, exc)
            return {}
        return data if isinstance(data, dict) else {}

    def store(self, front: FrontFuture, expiries: list[ExpiryInfo]) -> None:
        """Přepíše záznam symbolu; selhání zápisu se jen zaloguje (start nesmí spadnout)."""
        data = self._read_all()
        data[front.symbol] = {
            "stored_at": dt.datetime.now(dt.UTC).isoformat(),
            "front": asdict(front),
            "expiries": [
                {
                    "trading_class": info.trading_class,
                    "expiry": info.expiry,
                    "exchange": info.exchange,
                    "multiplier": info.multiplier,
                    "strikes": list(info.strikes),
                }
                for info in expiries
            ],
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._path)
        except OSError as exc:
            logger.warning("Discovery cache %s nejde zapsat: %s", self._path, exc)

    def load(
        self,
        symbol: str,
        *,
        now: dt.datetime,
        front_roll_days: int = 0,
    ) -> CachedDiscovery | None:
        """Záznam symbolu, pokud není starší než MAX_AGE_DAYS, má platnou expiraci
        a front kontrakt je ještě nad roll oknem (#1189)."""
        raw = self._read_all().get(symbol)
        if not isinstance(raw, dict):
            return None
        try:
            stored_at = dt.datetime.fromisoformat(str(raw["stored_at"]))
            front_raw = raw["front"]
            front = FrontFuture(
                symbol=str(front_raw["symbol"]),
                con_id=int(front_raw["con_id"]),
                exchange=str(front_raw["exchange"]),
                multiplier=str(front_raw["multiplier"]),
                last_trade_date=str(front_raw["last_trade_date"]),
                local_symbol=str(front_raw["local_symbol"]),
                trading_class=str(front_raw["trading_class"]),
            )
            expiries = tuple(
                ExpiryInfo(
                    trading_class=str(item["trading_class"]),
                    expiry=str(item["expiry"]),
                    exchange=str(item["exchange"]),
                    multiplier=str(item["multiplier"]),
                    strikes=tuple(float(value) for value in item["strikes"]),
                )
                for item in raw["expiries"]
            )
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning(
                "Discovery cache %s: záznam %s je poškozený (%s)", self._path, symbol, exc
            )
            return None
        if stored_at.tzinfo is None:
            stored_at = stored_at.replace(tzinfo=dt.UTC)
        if (dt.datetime.now(dt.UTC) - stored_at).days > MAX_AGE_DAYS:
            return None
        cached = CachedDiscovery(symbol=symbol, stored_at=stored_at, front=front, expiries=expiries)
        if not cached.unexpired(now):
            return None
        # Front kontrakt po expiraci nebo po roll date je k ničemu — spot i tok
        # by šly z mrtvého/dobíhajícího kontraktu (#1189)
        try:
            last_trade = dt.datetime.strptime(front.last_trade_date, "%Y%m%d").date()
        except ValueError:
            return None
        # Pinovaný kontrakt (#1191) roll pravidlo nemá — platí do expirace
        roll_days = 0 if pinned_contract(symbol) else front_roll_days
        if not front_contract_eligible(last_trade, now.date(), roll_days):
            return None
        return cached


def _multiplier_text(value: float) -> str:
    """Multiplikátor ve tvaru IBKR (`50`, ne `50.0`)."""
    return f"{value:g}"


def tasty_discovery(
    symbol: str,
    definitions: TastyDefinitions,
    *,
    now: dt.datetime,
    front_roll_days: int = 0,
    front_local_symbol: str | None = None,
) -> CachedDiscovery | None:
    """Definice degradovaného startu z tastytrade, když cache nejde použít (#1986).

    Podklad: kontrakt s `localSymbol` od IBKR (`front_local_symbol`: IBKR podklad
    našlo, jen řetěz ne), pinovaný kontrakt (#1191), jinak nejbližší kontrakt
    nad roll oknem (`front_contract_eligible`, ADR-0039 bod 1) — žádný návrat
    k dobíhajícímu kontraktu, ceny by šly z kontraktu, který nikdo neobchoduje.
    Řetěz: expirace s `underlying-symbol` = podklad, stejně jako
    `reqSecDefOptParams` nad `conId` podkladu (v roll týdnu tedy bez týdenních
    opcí na dobíhající kontrakt). `con_id` 0 = IBKR ho nezná, doplní ho
    kvalifikace po návratu IBKR.
    """
    if front_local_symbol:
        candidates = [f for f in definitions.futures if f.exchange_symbol == front_local_symbol]
    else:
        pinned = pinned_contract(symbol)
        # Pinovaný kontrakt (#1191) roll pravidlo nemá — platí do expirace
        roll_days = 0 if pinned else front_roll_days
        candidates = [
            f
            for f in definitions.futures
            if (pinned is None or f.exchange_symbol == pinned)
            and front_contract_eligible(f.last_trade_date, now.date(), roll_days)
        ]
    if not candidates:
        return None
    future = min(candidates, key=lambda f: f.last_trade_date)
    multiplier = _multiplier_text(future.multiplier)
    expiries = tuple(
        sorted(
            (
                ExpiryInfo(
                    trading_class=expiration.trading_class,
                    expiry=expiration.expiry,
                    exchange=future.exchange,
                    multiplier=multiplier,
                    strikes=expiration.strikes,
                )
                for expiration in definitions.expirations
                if expiration.underlying == future.symbol
            ),
            key=lambda info: (info.expiry, info.trading_class),
        )
    )
    cached = CachedDiscovery(
        symbol=symbol,
        stored_at=definitions.fetched_at,
        front=FrontFuture(
            symbol=symbol,
            con_id=0,
            exchange=future.exchange,
            multiplier=multiplier,
            last_trade_date=future.last_trade_date.strftime("%Y%m%d"),
            local_symbol=future.exchange_symbol,
            trading_class=future.product_code,
        ),
        expiries=expiries,
        source=SOURCE_TASTY,
    )
    return cached if cached.unexpired(now) else None
