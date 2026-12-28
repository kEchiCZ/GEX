"""Parquet SnapshotWriter (SPEC 5.1): denní partice snapshotů a ticků s atomickým zápisem.

Partice: `snapshots/{symbol}/{expiry}/{YYYY-MM-DD}.parquet` (řádek = ts_min × strike × right)
Každý zápis přepíše celou denní partici
přes temp soubor + os.replace — po kill -9 nikdy nezůstane částečný soubor;
maximálně zůstane osiřelý `.tmp`, který se při dalším zápisu uklidí.
"""

import datetime as dt
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from gexlens_engine.config import Settings

logger = logging.getLogger(__name__)

#: Klíč řádku snapshot partice — právě jeden řádek na minutu × strike × right.
#: Partici smí plnit dva zapisovači (IBKR řetěz v runtime a extended tasty
#: větev, #616 4a) a v minutě předání se trefí oba do téže minuty; bez upsertu
#: zůstaly dva řádky téhož striku a pivot heatmapy v API padal (#1047).
SNAPSHOT_KEY: tuple[str, ...] = ("ts_min", "strike", "right")

#: Klíč partice: jeden sloupec (bary, features — `ts`) nebo n-tice sloupců (snapshoty).
PartitionKey = str | tuple[str, ...]


def key_getter(key: PartitionKey) -> Callable[[dict[str, object]], Any]:
    """Funkce klíče řádku pro upsert a řazení partice."""
    if isinstance(key, str):
        return lambda row: row[key]
    return lambda row: tuple(row[name] for name in key)


def dedupe_last(
    rows: Sequence[dict[str, object]], key: PartitionKey
) -> tuple[list[dict[str, object]], int]:
    """Řádky bez duplicit klíče — při shodě vítězí POSLEDNÍ výskyt.

    Poslední = pozdější zápis, u snapshotů řádek IBKR řetězu (s volume), který
    v minutě předání přepsal řádek extended větve (#1047). Vrací i počet
    zahozených řádků, ať jde duplicita zalogovat — tiché zahození by skrylo,
    že se dva zapisovači zase perou o týž řádek.
    """
    key_of = key_getter(key)
    by_key: dict[Any, dict[str, object]] = {}
    for row in rows:
        by_key[key_of(row)] = row
    return list(by_key.values()), len(rows) - len(by_key)


#: Kodek partic enginu (dodatek ADR-0029, #1338 C1): zstd úrovně 1 spolu
#: s BYTE_STREAM_SPLIT float sloupců zapisuje rychleji než dřívější snappy
#: a partice jsou o ~25 % menší (měření #1855). Vyšší úroveň zápis zpomalí víc,
#: než ušetří.
PARTITION_COMPRESSION = "zstd"
PARTITION_COMPRESSION_LEVEL = 1


def partition_write_options(schema: pa.Schema) -> dict[str, Any]:
    """Volby `pq.write_table` pro partici daného schématu (dodatek ADR-0029, #1338 C1).

    BYTE_STREAM_SPLIT bez slovníku dostanou všechny float sloupce, protože v pyarrow
    má slovník před BSS přednost. U seznamu čísel (profil, pole, žebřík, forward)
    je float sloupcem Parquetu prvek seznamu s cestou `<jméno>.list.element`.
    Pyarrow porovnává jména v obou volbách s touto cestou listu, ne se jménem
    sloupce. Slovník mají ostatní sloupce nejvyšší úrovně. Seznam řetězců
    (`dropped_expiries`) zůstává bez slovníku i BSS jako ve změřené variantě.
    Pravidlo je změřená varianta `zstd1-bssall` (`scripts/measure_parquet_compression.py`)
    rozšířená o prvky seznamů (Rozhodnuto 4. 12. v #1094). Výběr je podle
    schématu, ne podle dat, takže zápis nic nepočítá. Starší snappy partice ve
    stejném adresáři se čtou beze změny čtenářů.
    """
    floats: list[str] = []
    others: list[str] = []
    for field in schema:
        if pa.types.is_floating(field.type):
            floats.append(field.name)
        elif pa.types.is_list(field.type):
            if pa.types.is_floating(field.type.value_type):
                floats.append(f"{field.name}.list.element")
        else:
            others.append(field.name)
    return {
        "compression": PARTITION_COMPRESSION,
        "compression_level": PARTITION_COMPRESSION_LEVEL,
        "use_dictionary": others,
        "use_byte_stream_split": floats,
    }


# Schéma dle SPEC 5.1 — názvy sloupců záměrně přesně kopírují SPEC
SNAPSHOT_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("strike", pa.float64()),
        ("right", pa.string()),
        ("bid", pa.float64()),
        ("ask", pa.float64()),
        ("last", pa.float64()),
        ("volume", pa.float64()),
        ("iv", pa.float64()),
        ("delta", pa.float64()),
        ("gamma", pa.float64()),
        ("theta", pa.float64()),
        ("vega", pa.float64()),
        ("oi", pa.float64()),
        ("stale_age", pa.float64()),
    ]
)

# Minutový feature log (#796): vstupní vektor setup detektoru per minuta —
# hotová trénovací matice pro samoučící smyčku (#794), nezávislá na věrnosti
# rekonstrukce v scripts/backtest_setups.py. Labels dává tabulka setups.
FEATURES_SCHEMA = pa.schema(
    [
        ("ts", pa.timestamp("us", tz="UTC")),
        ("expiry", pa.string()),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("flip", pa.float64()),
        ("call_wall", pa.float64()),
        ("put_wall", pa.float64()),
        ("max_pain", pa.float64()),
        ("cum_delta", pa.float64()),
        ("call_flow", pa.float64()),
        ("put_flow", pa.float64()),
        ("opt_vol", pa.float64()),
        ("minutes_to_expiry", pa.float64()),
        ("call_wall_dom", pa.float64()),
        ("put_wall_dom", pa.float64()),
        ("gex_regime", pa.string()),
        ("gamma_edge_up", pa.float64()),
        ("gamma_edge_dn", pa.float64()),
        ("atr", pa.float64()),
        ("band_sharpness", pa.float64()),
        ("band_sharpness_pct", pa.float64()),
        ("band_depth", pa.float64()),
        # Verze definice pásmových metrik (#952). Trénovací matice #794
        # nesmí míchat hodnoty z různých definic hloubky.
        ("band_metrics_version", pa.int64()),
        # Stav „tenká mapa" (#1245): NULL = nevyhodnoceno (kolektor vypnutý
        # nebo bez historie prahů), jinak zda aspoň 2 ze 3 podmínek platily
        ("thin_map", pa.bool_()),
    ]
)

# Surové opční trady z dxFeed TimeAndSale (#795): učicí data pro #794/#615.
# `aggressor` je nechaný přesně, jak ho dxFeed poslal (BUY/SELL/UNDEFINED) —
# klasifikaci dělá až konzument (#615), recorder nic neinterpretuje.
TASTY_TRADES_SCHEMA = pa.schema(
    [
        ("ts", pa.timestamp("us", tz="UTC")),
        ("streamer_symbol", pa.string()),
        ("price", pa.float64()),
        ("size", pa.float64()),
        ("aggressor", pa.string()),
        ("spread_leg", pa.bool_()),
        ("eth", pa.bool_()),
    ]
)

# Stínové CumΔ z dxFeed TimeAndSale (#615 fáze 3, shadow) — minutová řada
# per zóna vlastnictví; živé CumΔ se nemění, tohle je měření před přepnutím.
# Sloupce *_outright / spread_* zrušeny 3. 9. 2026: příznak spreadLeg CME
# nenese (ADR-0027 doplněk), starší partice je mají a čtou se dál.
DX_FLOW_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("flow_ring", pa.float64()),
        ("cum_ring", pa.float64()),
        ("flow_hot", pa.float64()),
        ("cum_hot", pa.float64()),
        ("trades", pa.int64()),
        ("unknown_side", pa.int64()),
        ("volume", pa.float64()),
        ("dropped_no_context", pa.int64()),
    ]
)

# 1min bary podkladu (pro cenový overlay, spot v OTM/ITM módech a replay)
BARS_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("open", pa.float64()),
        ("high", pa.float64()),
        ("low", pa.float64()),
        ("close", pa.float64()),
        ("volume", pa.float64()),
        # Původ minuty (#617). NULL = živá cesta IBKR (tak vypadají všechny
        # partice před #617), "ibkr" = totéž zapsané výslovně, "tasty_candle" =
        # REKONSTRUOVÁNO z dxFeed Candle po pozdním startu. Doplněná minuta
        # není totéž co změřená a nesmí se tak tvářit — proto sloupec, ne
        # tichý zápis. Staré soubory se čtou dál: pyarrow doplní NULL.
        ("source", pa.string()),
    ]
)

# Minutové kotace kontraktů plánu opce QQQ (ADR-0062 K2 A, F1b #1747): vzorek stavu kotace
# v závěru minuty `ts_min`. `quote_age_s` = stáří kotace k závěru minuty (záporné = kotace
# přišla až po něm, vzorek se zpozdil; NULL = kotace v tomto běhu nepřišla). Chybějící nebo
# zastaralá kotace = řádek bez cen se stářím, ne forward-fill. IV a delta jsou jen z dxFeed
# Greeks, dopočet z mid si udělá čtenář (měřené > odhadnuté).
OPTION_QUOTES_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("expiry", pa.string()),
        ("strike", pa.float64()),
        ("right", pa.string()),
        ("bid", pa.float64()),
        ("ask", pa.float64()),
        ("mid", pa.float64()),
        ("iv", pa.float64()),
        ("delta", pa.float64()),
        ("quote_age_s", pa.float64()),
    ]
)
#: Jeden řádek na minutu × kontrakt; opakovaný zápis minuty (restart) přepíše, neduplikuje
OPTION_QUOTES_KEY: tuple[str, ...] = ("ts_min", "expiry", "strike", "right")

#: Hodnota `source` u minut doplněných backfillem (#617) — UI je podle ní odliší
BAR_SOURCE_RECONSTRUCTED = "tasty_candle"
#: Živá cesta; NULL v starších particích znamená totéž
BAR_SOURCE_LIVE = "ibkr"
#: Doplněno z IBKR historical (`UnderlyingBackfiller`, #1055): platná cena téhož
#: zdroje jako živá cesta, ale minuta NEBYLA změřena za běhu — engine v tu
#: dobu neběžel nebo stream stál. Do #1055 se zapisovala jako `ibkr` a 2,5 dne
#: vypnutého PC vypadalo jako „bary tekly, řetěz stál" (#1054).
BAR_SOURCE_HISTORICAL = "ibkr_hist"
#: Bar minuty z tisků dxFeed `TimeAndSale` front future za výpadku real-time
#: barů IBKR (#1772, ADR-0025 dodatek 23. 11. 2026): změřený živě, ale jiným
#: zdrojem než IBKR — stejný bar dostali v té minutě všichni konzumenti
BAR_SOURCE_TASTY_TRADES = "tasty_trades"
#: Původy z tastytrade (jiný zdroj než IBKR) — přepočty a opravy z IBKR je berou stejně
BAR_SOURCES_TASTY = frozenset({BAR_SOURCE_RECONSTRUCTED, BAR_SOURCE_TASTY_TRADES})


def bar_source_rank(source: object) -> int:
    """Přednost původu baru při střetu téže minuty — vyšší vyhrává.

    Změřená minuta (živá cesta, i NULL ze starých partic) přebije doplněnou;
    IBKR historical přebije obě cesty z tasty (stejný zdroj jako živá data,
    jen dotažený zpětně); živý bar z tisků tasty přebije rekonstrukci ze
    svíček (#1772: změřený za běhu a dostali ho konzumenti); rekonstrukce
    nepřebije nic.
    """
    if source == BAR_SOURCE_RECONSTRUCTED:
        return 0
    if source == BAR_SOURCE_TASTY_TRADES:
        return 1
    if source == BAR_SOURCE_HISTORICAL:
        return 2
    return 3


def bar_partition_day(ts: dt.datetime) -> dt.date:
    """UTC den partice, do které bar s časem `ts` patří (#1002).

    Jediné místo, kde se pravidlo „partice = UTC den baru" vyslovuje; runtime,
    rekonstrukce i čistící skript ho sdílejí.
    """
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=dt.UTC)
    return ts.astimezone(dt.UTC).date()


@dataclass(frozen=True)
class StoredBar:
    """1min bar z partice `derived/{sym}/bars` včetně původu (#617, #1055)."""

    ts: dt.datetime
    open: float
    high: float
    low: float
    close: float
    volume: float
    #: `ibkr` (i NULL ze starých partic = živá cesta), `ibkr_hist`, `tasty_trades`,
    #: `tasty_candle`
    source: str | None


def read_bars(
    derived_dir: Path, symbol: str, since: dt.datetime, until: dt.datetime
) -> list[StoredBar]:
    """Bary symbolu se `since < ts ≤ until` z partic UTC dnů okna, seřazené (#1320).

    Čtenář cesty ceny setupu (živý SetupEngine při díře v dávce i přepočet
    historie): partice = UTC den baru (`bar_partition_day`), okno přes půlnoc
    čte obě. Chybějící partice = žádné bary, ne chyba. Naivní čas je UTC.
    """
    first = bar_partition_day(since)
    last = bar_partition_day(until)
    bars: dict[dt.datetime, StoredBar] = {}
    day = first
    while day <= last:
        path = derived_dir / symbol / "bars" / f"{day.isoformat()}.parquet"
        day += dt.timedelta(days=1)
        if not path.exists():
            continue
        for row in pq.read_table(path, schema=BARS_SCHEMA).to_pylist():
            ts = row["ts_min"]
            if ts is None:
                continue
            ts = ts.replace(tzinfo=dt.UTC) if ts.tzinfo is None else ts.astimezone(dt.UTC)
            if not since < ts <= until:
                continue
            bars[ts] = StoredBar(
                ts=ts,
                open=float(row["open"]),
                high=float(row["high"]),
                low=float(row["low"]),
                close=float(row["close"]),
                volume=float(row["volume"] or 0.0),
                source=row["source"],
            )
    return [bars[ts] for ts in sorted(bars)]


# Řada flowΔ/CumΔ (SPEC 4.5/5.1: derived/)
FLOW_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("flow_delta", pa.float64()),
        ("cum_delta", pa.float64()),
        # CVD podkladu (#829): druhá řada téhož panelu — tok ve futures proti
        # opčnímu delta toku výš. NULL = instrument nemá registrovaný streamer
        # podkladu (běh bez tasty větve) nebo partice vznikla před #829.
        ("futures_cvd_delta", pa.float64()),
        ("futures_cvd", pa.float64()),
        # Zdroj znaménka toku (ADR-0057): "midpoint" / "aggressor"; NULL = partice
        # před #615 fází 3 (= midpoint). Srovnání řad před/po stojí na něm.
        ("source", pa.string()),
        # Pokrytí trade větví za minutu (#1071): do teď jen v živém /status
        # (od startu enginu, restart nuluje) — verdikt #1018 potřebuje řadu.
        # NULL = trade větev neběžela nebo partice před #1071.
        ("printed_volume", pa.float64()),
        ("unknown_volume", pa.float64()),
        ("structured_volume", pa.float64()),
        ("fallback_volume", pa.float64()),
        ("dropped_no_delta", pa.int64()),
    ]
)

# Časová řada levels (SPEC 4.2/5.1: derived/ — replay je nečte znovu z raw dat)
LEVELS_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("flip", pa.float64()),
        ("call_wall", pa.float64()),
        ("put_wall", pa.float64()),
        ("centroid", pa.float64()),
        ("total_gex", pa.float64()),
    ]
)

# Dyn GEX profil (ADR-0009, #203): NetGEX přes cenovou mřížku per minuta —
# historie profilů je zároveň levý (naměřený) díl budoucího 2D pole
GEXPROFILE_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("grid_start", pa.float64()),
        ("grid_step", pa.float64()),
        ("values", pa.list_(pa.float64())),
    ]
)

# Modelované Dyn GEX pole (ADR-0009 fáze 2): budoucí sloupce s klesajícím τ.
# Partice drží JEN poslední stav minuty (replace_and_write) — pole je odvoditelné
# a historii „co model kdy tvrdil" nearchivujeme, jen historie profilů je poctivá.
GEXFIELD_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("grid_start", pa.float64()),
        ("grid_step", pa.float64()),
        ("col_start", pa.timestamp("us", tz="UTC")),
        ("col_step_min", pa.int32()),
        ("col_count", pa.int32()),
        ("values", pa.list_(pa.float64())),  # sloupce za sebou: values[col·grid_len + i]
    ]
)

# Forward GEX (#519): pole per budoucí obchodní den — jeden řádek = den.
# Partice drží jen poslední stav (replace_and_write), přepočet po OI archivu.
GEXFORWARD_SCHEMA = pa.schema(
    [
        ("day", pa.string()),  # ISO datum sloupce
        ("grid_start", pa.float64()),
        ("grid_step", pa.float64()),
        ("values", pa.list_(pa.float64())),
        ("dropped_expiries", pa.list_(pa.string())),
        ("dropped_share", pa.float64()),  # NaN = první den (není vůči čemu)
        ("iv_fallback_share", pa.float64()),
        ("computed_ts", pa.timestamp("us", tz="UTC")),
    ]
)

# Sekundární zdi (ADR-0008, #92) — VLASTNÍ řada, ne sloupce v LEVELS_SCHEMA:
# přidání sloupce by rozbilo čtení existujících denních partic
# (pq.read_table(..., schema=...)), stejné omezení jako u barů v ADR-0005
LEVELS2_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("call_wall_2", pa.float64()),
        ("put_wall_2", pa.float64()),
    ]
)

# Striky bez OI (#465) — vlastní řada, ať se nemění SNAPSHOT_SCHEMA (ADR-0005).
# `oi = 0.0` ve snapshotu dnes znamená OBOJÍ: „IBKR poslal nulu" i „nedodal nic".
# Ve výpočtech na tom nesejde (nulové OI přispívá nulou), ale graf tím tvrdí
# měření tam, kde žádné není. Řada nese striky, které v archivu chyběly.
OI_MISSING_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("strike", pa.float64()),
        ("right", pa.string()),
    ]
)

# Dopočtené Greeks (#547) — vlastní řada po vzoru oimissing (ADR-0005/0008):
# strike, jehož modelGreeks v dané minutě nedodala TWS a engine je dopočítal
# BS modelem z mid ceny (IV inverzí). Sloupec v SNAPSHOT_SCHEMA by rozbil
# čtení starých partic; nepřítomnost řady = všechny Greeks z TWS modelu.
GREEKS_SOURCE_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("strike", pa.float64()),
        ("right", pa.string()),
    ]
)

# Catch-up minuty (#518, ADR-0024) — první minuta po startu enginu uprostřed
# dne. Kumulativní čítače (denní volume per kontrakt) v ní pokrývají celou dobu
# výpadku, takže přírůstkové odvozeniny (Opt Vol, Δ Flow, okenní analýza #483)
# ji nesmí číst jako minutový obchod. Vlastní řada po vzoru oimissing — sloupec
# v SNAPSHOT_SCHEMA by rozbil čtení starých partic (ADR-0005/ADR-0008).
CATCHUP_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
    ]
)

# Čistý klasifikovaný objem per strana (#232, ADR-0011 fáze 2) — KUMULATIV dne
# k dané minutě (buy − sell v kontraktech, znaménko z klasifikace agresora).
# Řada je vstup ranní kalibrace α, zpětné validace směru (znaménko net vs.
# znaménko ΔOI) a navázání kumulativu po restartu a v rollu. Zapisuje se každá
# sledovaná strana, i s netem 0 (#1582): explicitní 0 = naměřená nula, chybějící
# řádek = strana se nesleduje. Vlastní řada, ne sloupec ve SNAPSHOT_SCHEMA
# (ADR-0005/0008).
NETFLOW_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("strike", pa.float64()),
        ("right", pa.string()),
        ("net_volume", pa.float64()),
        # Zdroj znaménka netu (ADR-0057 bod 8, hodnoty jako `flow.source`);
        # NULL = partice před #1460 (= midpoint). Navázání po restartu i čtenáři
        # rozliší řádky podle zdroje, ne podle data.
        ("source", pa.string()),
    ]
)

# Mezery trade větve řetězu (#1460, ADR-0057 body 3 a 6): minuty cyklu, ve
# kterých řetěz za otevřeného trhu neměřil tisky — netflow se tehdy nepíše.
# Kalibrace α podle nich pozná den s mezerou i u sekundáru, jehož řádek flow se
# zahazuje a jehož netflow chodí jen každý N-tý cyklus. Jen minuty mezery:
# den bez mezery partici nemá.
NETGAP_SCHEMA = pa.schema([("ts_min", pa.timestamp("us", tz="UTC"))])

# Podíl objemu mimo tisk (#1007): přírůstek objemu kontraktu za bar rozložený
# na tisky TimeAndSale (`printed`) a zbytek bez tisku (`structured` — nohy
# spreadů a bloky, CME je jako trade nevysílá). NULL = trade větev pro
# instrument neběžela (tasty odpojené); nula by lhala. Jen řádky s přírůstkem.
PRINTVOL_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("strike", pa.float64()),
        ("right", pa.string()),
        ("volume_delta", pa.float64()),
        ("printed", pa.float64()),
        ("structured", pa.float64()),
    ]
)

# OI odhad z toku (#232): OI_est = max(0, OI_ráno + α·net) — compute/flowoi.py.
# Zapisují se jen strany, kde se odhad LIŠÍ od měřeného OI; frontend při FA
# zdroji přepíše měřenou matici těmito buňkami, zbytek minuty zůstává měřený.
OIEST_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("strike", pa.float64()),
        ("right", pa.string()),
        ("oi_est", pa.float64()),
    ]
)

# GEX žebřík (#244) — proměnný počet příček per minuta → list sloupce
LADDER_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("call_strikes", pa.list_(pa.float64())),
        ("call_shares", pa.list_(pa.float64())),
        ("put_strikes", pa.list_(pa.float64())),
        ("put_shares", pa.list_(pa.float64())),
    ]
)

# Dominance zdí (ADR-0010, #223) — vlastní řada ze stejného důvodu jako levels2
WALLDOM_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("call_wall_dom", pa.float64()),
        ("put_wall_dom", pa.float64()),
        ("call_wall_2_dom", pa.float64()),
        ("put_wall_2_dom", pa.float64()),
    ]
)


# Obálka striků levels (#1940) — vlastní řada ze stejného důvodu jako levels2:
# nejnižší a nejvyšší strike profilu, nad kterým minuta spočítala flip a zdi.
# UI podle ní značí zeď nebo flip u okraje obálky.
LEVELSBAND_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("band_lo", pa.float64()),
        ("band_hi", pa.float64()),
    ]
)


# OI zdi (#851) — vlastní řada, protože LEVELS_SCHEMA se rozšiřovat nesmí
# (ADR-0008 bod 2). Je to jiná veličina než gamma zdi: maximum otevřeného
# zájmu, ne maximum NetGEX profilu.
OIWALLS_SCHEMA = pa.schema(
    [
        ("ts_min", pa.timestamp("us", tz="UTC")),
        ("oi_call_wall", pa.float64()),
        ("oi_put_wall", pa.float64()),
        ("oi_call_share", pa.float64()),
        ("oi_put_share", pa.float64()),
    ]
)


@dataclass(frozen=True)
class SnapshotRow:
    """Jedna buňka 1min konsolidace: kontrakt (strike, right) v čase ts_min."""

    ts_min: dt.datetime
    strike: float
    right: str
    bid: float | None
    ask: float | None
    last: float | None
    volume: float | None
    iv: float | None
    delta: float | None
    gamma: float | None
    theta: float | None
    vega: float | None
    oi: float | None
    stale_age: float


@dataclass(frozen=True)
class OptionQuoteRow:
    """Kotace kontraktu plánu opce QQQ v závěru minuty `ts_min` (F1b #1747).

    `expiry` ve tvaru YYYYMMDD jako klíč řetězu tasty. Ceny NULL = mezera (kotace chybí,
    je starší než limit, nebo nedává smysl), `quote_age_s` řekne, jak stará byla v závěru
    minuty (záporné = přišla až po něm).
    """

    ts_min: dt.datetime
    expiry: str
    strike: float
    right: str
    bid: float | None
    ask: float | None
    mid: float | None
    iv: float | None
    delta: float | None
    quote_age_s: float | None


def option_quotes_path(derived_dir: Path, symbol: str, day: dt.date) -> Path:
    """Partice kotací kontraktů plánu opce (F1b #1747): den = seance plánu, ne UTC den."""
    return derived_dir / symbol / "option_quotes" / f"{day.isoformat()}.parquet"


def read_option_quotes(derived_dir: Path, symbol: str, day: dt.date) -> list[OptionQuoteRow]:
    """Minutové kotace kontraktů plánu seance `day` (F1b #1747), seřazené podle minuty.

    Čtenář vyhodnocení plánu (F3 #1748). Chybějící partice = žádné kotace, ne chyba;
    řádek bez cen zůstane bez cen (mezera, ne forward-fill). Naivní čas je UTC.
    """
    path = option_quotes_path(derived_dir, symbol, day)
    if not path.exists():
        return []
    rows: list[OptionQuoteRow] = []
    for row in pq.read_table(path, schema=OPTION_QUOTES_SCHEMA).to_pylist():
        ts = row["ts_min"]
        if ts is None:
            continue
        ts = ts.replace(tzinfo=dt.UTC) if ts.tzinfo is None else ts.astimezone(dt.UTC)
        rows.append(OptionQuoteRow(**{**row, "ts_min": ts}))
    rows.sort(key=lambda row: (row.ts_min, row.expiry, row.strike, row.right))
    return rows


class BarLike(Protocol):
    """Strukturální podoba ibkr.underlying.Bar (storage nezávisí na ibkr vrstvě)."""

    @property
    def ts(self) -> dt.datetime: ...

    @property
    def open(self) -> float: ...

    @property
    def high(self) -> float: ...

    @property
    def low(self) -> float: ...

    @property
    def close(self) -> float: ...

    @property
    def volume(self) -> float: ...


class FlowRowLike(Protocol):
    """Strukturální podoba compute.cumdelta.FlowRow (storage nezávisí na compute)."""

    @property
    def ts_min(self) -> dt.datetime: ...

    @property
    def flow_delta(self) -> float | None: ...

    @property
    def cum_delta(self) -> float | None: ...

    @property
    def futures_cvd_delta(self) -> float | None: ...

    @property
    def futures_cvd(self) -> float | None: ...

    @property
    def source(self) -> str | None: ...

    @property
    def printed_volume(self) -> float | None: ...

    @property
    def unknown_volume(self) -> float | None: ...

    @property
    def structured_volume(self) -> float | None: ...

    @property
    def fallback_volume(self) -> float | None: ...

    @property
    def dropped_no_delta(self) -> int | None: ...


@dataclass(frozen=True)
class LevelsRow:
    """Levels jedné minuty pro časovou řadu v derived/ (SPEC 4.2)."""

    ts_min: dt.datetime
    flip: float | None
    call_wall: float | None
    put_wall: float | None
    centroid: float | None
    total_gex: float


@dataclass(frozen=True)
class LevelsBandRow:
    """Obálka striků levels jedné minuty (#1940)."""

    ts_min: dt.datetime
    band_lo: float | None
    band_hi: float | None


@dataclass(frozen=True)
class Levels2Row:
    """Sekundární zdi jedné minuty (ADR-0008, #92) — None = druhá zeď není."""

    ts_min: dt.datetime
    call_wall_2: float | None
    put_wall_2: float | None


@dataclass(frozen=True)
class OiMissingRow:
    """Strike, pro který v dané minutě NEBYLO OI k dispozici (#465).

    Nezaměňovat s OI = 0: tady jde o kontrakt, který archiv vůbec nepokrývá
    (přibyl posunem pásma) nebo jehož OI IBKR nedodal.
    """

    ts_min: dt.datetime
    strike: float
    right: str


@dataclass(frozen=True)
class GreeksSourceRow:
    """Strike s Greeks dopočtenými enginem v dané minutě (#547).

    TWS model je nedodal, kotace ale tekly — hodnoty ve snapshotu jsou vlastní
    BS dopočet z mid ceny, ne měřený model. Frontend je může odlišit.
    """

    ts_min: dt.datetime
    strike: float
    right: str


@dataclass(frozen=True)
class CatchUpRow:
    """Minuta prvního sweepu po startu enginu uprostřed dne (#518, ADR-0024).

    Její kumulativy dohánějí celou dobu výpadku — kdo počítá minutové
    přírůstky, musí ji brát jako první měřenou minutu dne, ne jako obchod.
    """

    ts_min: dt.datetime


@dataclass(frozen=True)
class PrintVolRow:
    """Rozklad přírůstku objemu kontraktu za bar (#1007) — řádek řady printvol."""

    ts_min: dt.datetime
    strike: float
    right: str
    volume_delta: float
    printed: float | None
    structured: float | None


@dataclass(frozen=True)
class NetGapRow:
    """Minuta cyklu řetězu s mezerou trade větve (ADR-0057 bod 3, #1460)."""

    ts_min: dt.datetime


@dataclass(frozen=True)
class NetFlowRow:
    """Kumulativní čistý klasifikovaný objem strany k minutě (#232, ADR-0011).

    `source` je povinný (#1460): zapomenutý zdroj by se při čtení tiše vydával
    za midpoint (NULL).
    """

    ts_min: dt.datetime
    strike: float
    right: str
    net_volume: float
    source: str


@dataclass(frozen=True)
class OiEstRow:
    """OI odhad strany k minutě (#232) — jen strany lišící se od měřeného OI."""

    ts_min: dt.datetime
    strike: float
    right: str
    oi_est: float


@dataclass(frozen=True)
class LadderRow:
    """GEX žebřík jedné minuty (#244) — top-N významných striků per strana."""

    ts_min: dt.datetime
    call_strikes: list[float]
    call_shares: list[float]
    put_strikes: list[float]
    put_shares: list[float]


@dataclass(frozen=True)
class WallDomRow:
    """Dominance zdí jedné minuty (ADR-0010, #223) — None = zeď v profilu není."""

    ts_min: dt.datetime
    call_wall_dom: float | None
    put_wall_dom: float | None
    call_wall_2_dom: float | None
    put_wall_2_dom: float | None


@dataclass(frozen=True)
class OiWallsRow:
    """OI zdi jedné minuty (#851) — None = na dané straně není žádné OI.

    Podíl (`*_share`) říká, jak koncentrovaná zeď je: nízká hodnota znamená,
    že je to jen nejvyšší z mnoha srovnatelných striků a nemá cenu ji číst
    jako úroveň.
    """

    ts_min: dt.datetime
    oi_call_wall: float | None
    oi_put_wall: float | None
    oi_call_share: float | None
    oi_put_share: float | None


@dataclass(frozen=True)
class GexProfileRow:
    """Dyn GEX profil jedné minuty (ADR-0009): NetGEX $/bod na cenové mřížce."""

    ts_min: dt.datetime
    grid_start: float
    grid_step: float
    values: list[float]


@dataclass(frozen=True)
class GexFieldRow:
    """Modelované Dyn GEX pole (ADR-0009 fáze 2) — jen poslední stav minuty.

    `values` jsou sloupce za sebou: values[col · grid_len + i]."""

    ts_min: dt.datetime
    grid_start: float
    grid_step: float
    col_start: dt.datetime
    col_step_min: int
    col_count: int
    values: list[float]


@dataclass(frozen=True)
class TastyTradeRow:
    """Jeden surový TimeAndSale print z dxFeed (#795) — pole 1:1 se schématem."""

    ts: dt.datetime
    streamer_symbol: str
    price: float
    size: float | None
    aggressor: str | None
    spread_leg: bool | None
    eth: bool | None


@dataclass(frozen=True)
class FeatureRow:
    """Jedna minuta feature logu (#796) — pole 1:1 se FEATURES_SCHEMA."""

    ts: dt.datetime
    expiry: str
    open: float
    high: float
    low: float
    close: float
    flip: float | None
    call_wall: float | None
    put_wall: float | None
    max_pain: float | None
    cum_delta: float | None  # None = mezera měření CumΔ (ADR-0057 bod 3)
    call_flow: float
    put_flow: float
    opt_vol: float
    minutes_to_expiry: float | None
    call_wall_dom: float | None
    put_wall_dom: float | None
    gex_regime: str | None
    gamma_edge_up: float | None
    gamma_edge_dn: float | None
    atr: float | None
    band_sharpness: float | None
    band_sharpness_pct: float | None
    band_depth: float | None
    band_metrics_version: int | None
    thin_map: bool | None = None


#: Kolik dní partic se drží v paměti (#1247). Dnešek a včerejšek: seance
#: sahá přes půlnoc UTC (22:00 předchozího dne) a catch-up po restartu
#: dopisuje do včerejší partice. Starší dny žijí jen na disku — každý
#: `append_and_write` propisuje celou tabulku do souboru, takže se nic
#: neztrácí; při pozdním zápisu se partice načte zpátky (`_ensure_loaded`).
BUFFER_KEEP_DAYS = 1
#: Druhá pojistka: strop paměti všech bufferů. Nad ním se evikuje od
#: nejdéle nepoužívaného — chrání před dnem s neobvykle velkým řetězem.
BUFFER_MAX_BYTES = 400 * 1024 * 1024
#: Jak často nejvýš běží stráž i bez vzniku nové partice. Buffery rostou i
#: mezi vznikem partic — v noci 23. 9. 2026 nevznikla 6,5 h žádná nová a paměť
#: mezitím driftovala 416 → 536 MB (RSS +240 MB), než ji srovnal první ranní
#: vznik partice. Kontrola je levná (součet `nbytes` přes desítky bufferů).
BUFFER_EVICT_EVERY_S = 60.0
#: Od kolika sekund jde načtení partice do paměti do logu (#1782): po evikci
#: nad stropem se partice načítá znovu a dřív to log neukazoval vůbec.
RELOAD_LOG_S = 1.0


def _key_part(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """Sloupec klíče partice jako string; čas přes int64 (#1782, viz `_key_column`)."""
    if pa.types.is_timestamp(column.type):
        column = pc.cast(column, pa.int64())
    return pc.cast(column, pa.string())


def partition_day(path: Path) -> dt.date | None:
    """Den partice z názvu souboru (`2026-09-22.parquet`); None u jiných jmen."""
    try:
        return dt.date.fromisoformat(path.stem)
    except ValueError:
        return None


class _PartitionBuffer:
    """Buffer jedné denní partice: drží celý den jako Arrow tabulku a atomicky přepisuje soubor.

    Do #1105 držel den jako seznam Python dictů (`to_pylist()` při načtení +
    `extend` každou minutu) — tracemalloc 17. 9. 2026 ukázal +580 MB / 12 mil.
    bloků za 31 min právě tady (snapshoty × striky × sloupce × série × symboly
    jako Python objekty), tedy ten růst RSS 1 → 3,4 GB za den. Arrow tabulka
    téhož dne je řádově desítky MB: sloupcové buffery, žádné objekty per hodnota.
    Python dicty existují jen přechodně — příchozí minuta a řádky, které
    `keep_existing` porovnává.
    """

    #: Po kolika minutových `concat_tables` se chunky slijí (jinak roste seznam chunků)
    COMBINE_EVERY = 32
    _KEY_SEP = "\x1f"

    def __init__(self, path: Path, schema: pa.Schema) -> None:
        self._path = path
        self._schema = schema
        #: Volby zápisu podle schématu, spočítané jednou (#1338 C1)
        self._write_options = partition_write_options(schema)
        self._table: pa.Table = schema.empty_table()
        #: Den partice a pořadí posledního použití — vstup evikce (#1247)
        self.day: dt.date | None = partition_day(path)
        self.touched: int = 0
        self._loaded = False
        self._appends = 0
        #: Klíčový string sloupec tabulky (pro `key`) — udržuje se přírůstkově,
        #: přepočet celého dne každou minutu by rostl s délkou dne
        self._keys: tuple[PartitionKey, pa.Array] | None = None
        #: Zápis jedné partice ze dvou vláken naráz (ad-hoc pohled QQQ a snímek
        #: řetězu pro plán #1740, předání IBKR × extended #1047): bez zámku by si
        #: přepsala tabulku a sdílený .tmp soubor (týž pid) a partice by se rozbila
        self._write_lock = threading.Lock()

    @property
    def rows(self) -> int:
        return int(self._table.num_rows)

    @property
    def nbytes(self) -> int:
        """Paměť tabulky — vstup stropu velikosti (#1247)."""
        return int(self._table.nbytes)

    def _key_column(self, table: pa.Table, key: PartitionKey) -> pa.Array:
        """Řádkový klíč jako string — přesná shoda n-tice, ne kartézský součin
        per-sloupcových `is_in`.

        Časový sloupec jde do klíče jako int64 (#1782): převod času s časovou
        zónou na text stál u partice s 590 tis. řádky ~2 s CPU, int64 0,2 s.
        Klíč je interní, porovnává se jen s klíčem téže partice z téže funkce.
        Pořadí klíčů drží i jako text: čísla časů jednoho sloupce mají stejný
        počet číslic (`needs_sort` v `_append_and_write`).
        """
        names = [key] if isinstance(key, str) else list(key)
        parts = [_key_part(table.column(name)) for name in names]
        if len(parts) == 1:
            return parts[0].combine_chunks() if isinstance(parts[0], pa.ChunkedArray) else parts[0]
        joined = pc.binary_join_element_wise(*parts, self._KEY_SEP)
        return joined.combine_chunks() if isinstance(joined, pa.ChunkedArray) else joined

    def _to_table(self, rows: Sequence[dict[str, object]]) -> pa.Table:
        return pa.Table.from_pylist(list(rows), schema=self._schema)

    def append_and_write(
        self,
        rows: Sequence[dict[str, object]],
        key: PartitionKey | None = None,
        *,
        keep_existing: Callable[[dict[str, object], dict[str, object]], bool] | None = None,
    ) -> Path:
        """Přidá řádky a přepíše partici pod zámkem partice (viz `_append_and_write`)."""
        with self._write_lock:
            return self._append_and_write(rows, key, keep_existing=keep_existing)

    def _append_and_write(
        self,
        rows: Sequence[dict[str, object]],
        key: PartitionKey | None,
        *,
        keep_existing: Callable[[dict[str, object], dict[str, object]], bool] | None,
    ) -> Path:
        """Přidá řádky a přepíše partici; s `key` nahradí řádky téhož klíče (upsert).

        Upsert potřebují bary podkladu: provizorní bar rozdělané minuty se příštím
        cyklem nahrazuje finálním a slepý append by nechal dva řádky téže minuty
        (ADR-0005). Složený klíč drží snapshoty řetězu (`SNAPSHOT_KEY`, #1047):
        do partice zapisují dva zapisovači a v minutě předání pozdější vítězí.

        `keep_existing(existing, incoming)` = True nechá stávající řádek a
        příchozí zahodí (#1055: doplněná minuta nepřepíše změřenou). Bez něj
        pozdější zápis vítězí vždy.
        """
        self._ensure_loaded(key)
        incoming_rows = list(rows)
        if key is not None and incoming_rows:
            key_of = key_getter(key)
            incoming = self._to_table(incoming_rows)
            incoming_keys = self._key_column(incoming, key)
            existing_keys = self._existing_keys(key)
            if self._table.num_rows:
                clash_mask = pc.is_in(existing_keys, value_set=pa.array(incoming_keys.to_pylist()))
                if keep_existing is not None and pc.any(clash_mask).as_py():
                    # Jen řádky se shodným klíčem jdou do Pythonu — pár dictů, ne celý den
                    clashing = {
                        key_of(row): row for row in self._table.filter(clash_mask).to_pylist()
                    }
                    kept_incoming = [
                        row
                        for row in incoming_rows
                        if (current := clashing.get(key_of(row))) is None
                        or not keep_existing(current, row)
                    ]
                    if not kept_incoming:
                        # Všechny příchozí minuty už partice nese a mají
                        # přednost (#1343: doplněný bar /NQ 05:30 po restartu)
                        # — partice se nemění. Prázdný seznam by dal
                        # `value_set` typu null a `is_in` nad string klíči by
                        # spadl na ArrowTypeError.
                        return self._path
                    if len(kept_incoming) != len(incoming_rows):
                        incoming_rows = kept_incoming
                        incoming = self._to_table(incoming_rows)
                        incoming_keys = self._key_column(incoming, key)
                        clash_mask = pc.is_in(
                            existing_keys, value_set=pa.array(incoming_keys.to_pylist())
                        )
                keep = pc.invert(clash_mask)
                self._table = self._table.filter(keep)
                existing_keys = existing_keys.filter(keep)
            names = [key] if isinstance(key, str) else list(key)
            order = [(name, "ascending") for name in names]
            incoming = incoming.sort_by(order)
            incoming_keys = self._key_column(incoming, key)
            # Běžná minuta jde ZA konec dne → jen připojit; celý den se třídí
            # jen když přišel starší klíč (upsert dřívější minuty, doplnění díry)
            needs_sort = bool(len(existing_keys)) and str(incoming_keys[0].as_py()) < str(
                existing_keys[-1].as_py()
            )
            self._table = pa.concat_tables([self._table, incoming])
            if needs_sort:
                self._table = self._table.sort_by(order)
                self._keys = None
            else:
                self._keys = (key, pa.concat_arrays([existing_keys, incoming_keys]))
        elif incoming_rows:
            self._table = pa.concat_tables([self._table, self._to_table(incoming_rows)])
            self._keys = None
        self._appends += 1
        if self._appends % self.COMBINE_EVERY == 0:
            self._table = self._table.combine_chunks()
            if self._keys is not None:
                self._keys = (self._keys[0], pa.concat_arrays([self._keys[1]]))
        return self._write()

    def _existing_keys(self, key: PartitionKey) -> pa.Array:
        if self._keys is not None and self._keys[0] == key:
            return self._keys[1]
        keys = (
            self._key_column(self._table, key)
            if self._table.num_rows
            else pa.array([], type=pa.string())
        )
        self._keys = (key, keys)
        return keys

    def remove_and_write(
        self, key: str, values: Sequence[object], *, drop: Callable[[dict[str, object]], bool]
    ) -> int:
        """Odebere řádky s klíčem z `values`, pro které platí `drop(row)` (#1876).

        Do Pythonu jdou jen řádky vyjmenovaných klíčů. Vrací počet odebraných
        řádků; bez shody se soubor nepřepisuje.
        """
        with self._write_lock:
            self._ensure_loaded(key)
            if not self._table.num_rows or not values:
                return 0
            column = self._table.column(key)
            candidates = pc.is_in(column, value_set=pa.array(list(values), type=column.type))
            doomed = [row[key] for row in self._table.filter(candidates).to_pylist() if drop(row)]
            if not doomed:
                return 0
            keep = pc.invert(pc.is_in(column, value_set=pa.array(doomed, type=column.type)))
            self._table = self._table.filter(keep)
            self._keys = None
            self._write()
            return len(doomed)

    def replace_and_write(self, rows: Sequence[dict[str, object]]) -> Path:
        """Nahradí CELÝ obsah partice — řady typu „jen poslední stav" (gexfield).

        Předchozí obsah se nenačítá: po restartu enginu je starý stav bezcenný,
        první cyklus ho přepíše čerstvým polem.
        """
        with self._write_lock:
            self._loaded = True
            self._table = self._to_table(list(rows))
            self._keys = None
            return self._write()

    def _write(self) -> Path:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._cleanup_stale_tmp()
        tmp_path = self._path.with_name(f"{self._path.name}.{os.getpid()}.tmp")
        pq.write_table(self._table, tmp_path, **self._write_options)
        os.replace(tmp_path, self._path)  # atomické zveřejnění — nikdy částečný soubor
        return self._path

    def _ensure_loaded(self, key: PartitionKey | None = None) -> None:
        """Naváže na existující partici: po restartu enginu i po evikci bufferu (#1247).

        S klíčem partici zároveň zbaví duplicit z doby před upsertem (#1047):
        partice napsaná starším enginem se tak opraví prvním zápisem po
        nasazení, bez ručního zásahu do dnešního souboru. Duplicita se hlásí —
        po opravě zápisu by se už objevit neměla. Jestli duplicity jsou, zjistí
        `count_distinct` nad klíčem v Arrow; přes Python dicty jde jen partice,
        která je opravdu nese (#1782). Načtení ≥ `RELOAD_LOG_S` jde do logu.
        """
        if self._loaded:
            return
        self._loaded = True
        if not self._path.exists():
            return
        started = time.perf_counter()
        table = pq.read_table(self._path, schema=self._schema)
        keys: pa.Array | None = None
        if key is not None and table.num_rows:
            # Duplicity se hledají v Arrow (#1782): `to_pylist` celé partice držel
            # GIL 2–9 s a po evikci (#1247) stála smyčka i sweep. Klíč z načtení
            # zůstane v `_keys`, první zápis ho nepočítá podruhé
            keys = self._key_column(table, key)
            if pc.count_distinct(keys, mode="all").as_py() != table.num_rows:
                existing, dropped = dedupe_last(table.to_pylist(), key)
                if dropped:
                    logger.warning(
                        "Partice %s nesla %d duplicitních řádků klíče %s — ponechán poslední zápis",
                        self._path,
                        dropped,
                        key,
                    )
                    table = self._to_table(existing)
                    keys = self._key_column(table, key)
                del existing
        self._table = table
        self._keys = (key, keys) if key is not None and keys is not None else None
        elapsed = time.perf_counter() - started
        if elapsed >= RELOAD_LOG_S:
            logger.info(
                "Partice %s načtena do paměti za %.1f s (%d řádků) (#1782)",
                self._path,
                elapsed,
                table.num_rows,
            )

    def _cleanup_stale_tmp(self) -> None:
        """Uklidí osiřelé .tmp soubory po případném kill -9 předchozího procesu."""
        for stale in self._path.parent.glob(f"{self._path.name}.*.tmp"):
            try:
                stale.unlink()
                logger.warning("Uklizen osiřelý temp soubor po pádu: %s", stale)
            except OSError:
                logger.exception("Nelze uklidit temp soubor %s", stale)


class SnapshotWriter:
    """Zápis 1min snapshotů řetězce a ticků hot zóny do denních Parquet partic."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._buffers: dict[Path, _PartitionBuffer] = {}
        #: Slovník bufferů mění a jako celek čte víc vláken naráz (minutový
        #: cyklus, extended snapshoty, ad-hoc, rekonstrukce barů — každý přes
        #: asyncio.to_thread). Evikce (#1247) slovník iteruje, takže bez zámku
        #: spadla na „dictionary changed size during iteration" (#1261).
        self._lock = threading.Lock()
        #: Evikce starých partic (#1247): nejnovější viděný den, pořadové
        #: číslo použití a prahy (přepisovatelné v testech)
        self._newest_day: dt.date | None = None
        self._touch_tick = 0
        self._last_evict = 0.0
        self.buffer_keep_days = BUFFER_KEEP_DAYS
        self.buffer_max_bytes = BUFFER_MAX_BYTES
        self.buffer_evict_every_s = BUFFER_EVICT_EVERY_S

    def write_minute(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[SnapshotRow]
    ) -> Path:
        """Přidá 1min konsolidaci do partice snapshots/{sym}/{expiry}/{date}.parquet.

        Upsert per `SNAPSHOT_KEY` (#1047): tutéž minutu smí zapsat IBKR řetěz
        i extended tasty větev (předání při připojení IBKR) — pozdější vítězí.
        """
        path = self._settings.snapshots_dir / symbol / expiry / f"{day.isoformat()}.parquet"
        buffer = self._buffer(path, SNAPSHOT_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows], key=SNAPSHOT_KEY)

    def write_features(self, symbol: str, day: dt.date, rows: Sequence[FeatureRow]) -> Path:
        """Přidá minuty feature logu do partice derived/{sym}/features/{date}.parquet (#796).

        Upsert per `ts` (vzor barů): restart enginu uprostřed dne by jinak
        catch-up minutou vyrobil duplicitní řádek téže minuty.
        """
        path = self._settings.derived_dir / symbol / "features" / f"{day.isoformat()}.parquet"
        buffer = self._buffer(path, FEATURES_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows], key="ts")

    def write_tasty_trades(self, symbol: str, day: dt.date, rows: Sequence[TastyTradeRow]) -> Path:
        """Přidá surové TimeAndSale printy do partice trades/{sym}/{date}.parquet (#795).

        Adresář `trades/` retence nezná vůbec (nechodí do něj) — učicí data
        se nemažou (ADR-0029), jen se počítají do měřeného obsazení disku.
        """
        path = self._settings.trades_dir / symbol / f"{day.isoformat()}.parquet"
        buffer = self._buffer(path, TASTY_TRADES_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_levels(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[LevelsRow]
    ) -> Path:
        """Přidá levels minuty do partice derived/{sym}/{expiry}/levels/{date}.parquet.

        Typ řady je adresář (ne prefix v názvu), aby RetentionJob uměl z názvu
        souboru přečíst datum partice.
        """
        path = (
            self._settings.derived_dir / symbol / expiry / "levels" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, LEVELS_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_levels2(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[Levels2Row]
    ) -> Path:
        """Přidá sekundární zdi minuty do partice derived/{sym}/{exp}/levels2 (ADR-0008)."""
        path = (
            self._settings.derived_dir / symbol / expiry / "levels2" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, LEVELS2_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_levelsband(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[LevelsBandRow]
    ) -> Path:
        """Přidá obálku striků minuty do partice derived/{sym}/{exp}/levelsband (#1940)."""
        path = (
            self._settings.derived_dir
            / symbol
            / expiry
            / "levelsband"
            / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, LEVELSBAND_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_oi_missing(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[OiMissingRow]
    ) -> Path | None:
        """Přidá striky bez OI do partice derived/{sym}/{exp}/oimissing (#465).

        Prázdný seznam se nezapisuje — v běžný den řada nevznikne vůbec a její
        existence sama nese informaci, že něco chybělo.
        """
        if not rows:
            return None
        path = (
            self._settings.derived_dir
            / symbol
            / expiry
            / "oimissing"
            / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, OI_MISSING_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_oi_filled(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[OiMissingRow]
    ) -> Path | None:
        """Striky s OI doplněným z tasty Summary (#664) — derived/{sym}/{exp}/oifilled.

        Stejný tvar řádku i princip jako oimissing: řada existuje, jen když
        fill něco doplnil. Bez ní by tasty hodnoty zpětně splynuly s archivem
        IBKR a původ čísla by nešel poznat.
        """
        if not rows:
            return None
        path = (
            self._settings.derived_dir / symbol / expiry / "oifilled" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, OI_MISSING_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_greeks_source(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[GreeksSourceRow]
    ) -> Path | None:
        """Přidá striky s dopočtenými Greeks do derived/{sym}/{exp}/greekssource (#547).

        Prázdný seznam se nezapisuje — dokud TWS model dodává, řada nevznikne
        vůbec (stejný princip jako oimissing).
        """
        if not rows:
            return None
        path = (
            self._settings.derived_dir
            / symbol
            / expiry
            / "greekssource"
            / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, GREEKS_SOURCE_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_catch_up(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[CatchUpRow]
    ) -> Path | None:
        """Přidá catch-up minuty do partice derived/{sym}/{exp}/catchup (#518).

        Stejný princip jako oimissing: prázdný seznam se nezapisuje — v běžný
        den (engine běžel od začátku) řada nevznikne vůbec.
        """
        if not rows:
            return None
        path = (
            self._settings.derived_dir / symbol / expiry / "catchup" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, CATCHUP_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_levelsfa(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[LevelsRow]
    ) -> Path:
        """Přidá flow-adjusted levels minuty do derived/{sym}/{exp}/levelsfa (ADR-0011).

        Stejné schéma jako levels — jiný vstup (OI odhad z klasifikovaného toku).
        """
        path = (
            self._settings.derived_dir / symbol / expiry / "levelsfa" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, LEVELS_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_netflow(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[NetFlowRow]
    ) -> Path | None:
        """Přidá kumulativní net objem minuty do derived/{sym}/{exp}/netflow (#232).

        Prázdný seznam se nezapisuje — dokud nikdo neobchoduje, řada nevzniká
        (stejný princip jako oimissing).
        """
        if not rows:
            return None
        path = (
            self._settings.derived_dir / symbol / expiry / "netflow" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, NETFLOW_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_netgap(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[NetGapRow]
    ) -> Path | None:
        """Přidá minutu mezery trade větve do derived/{sym}/{exp}/netgap (#1460)."""
        if not rows:
            return None
        path = (
            self._settings.derived_dir / symbol / expiry / "netgap" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, NETGAP_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_printvol(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[PrintVolRow]
    ) -> Path | None:
        """Přidá rozklad přírůstků objemu minuty do derived/{sym}/{exp}/printvol (#1007)."""
        if not rows:
            return None
        path = (
            self._settings.derived_dir / symbol / expiry / "printvol" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, PRINTVOL_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_oiest(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[OiEstRow]
    ) -> Path | None:
        """Přidá OI odhady minuty do derived/{sym}/{exp}/oiest (#232).

        Jen strany, kde se odhad liší od měřeného OI; prázdný seznam se
        nezapisuje.
        """
        if not rows:
            return None
        path = self._settings.derived_dir / symbol / expiry / "oiest" / f"{day.isoformat()}.parquet"
        buffer = self._buffer(path, OIEST_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_ladder(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[LadderRow]
    ) -> Path:
        """Přidá GEX žebřík minuty do partice derived/{sym}/{exp}/ladder (#244)."""
        path = (
            self._settings.derived_dir / symbol / expiry / "ladder" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, LADDER_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_walldom(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[WallDomRow]
    ) -> Path:
        """Přidá dominanci zdí minuty do partice derived/{sym}/{exp}/walldom (ADR-0010)."""
        path = (
            self._settings.derived_dir / symbol / expiry / "walldom" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, WALLDOM_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_oiwalls(
        self, symbol: str, expiry: str, day: dt.date, rows: Sequence[OiWallsRow]
    ) -> Path:
        """Přidá OI zdi minuty do partice derived/{sym}/{exp}/oiwalls (#851)."""
        path = (
            self._settings.derived_dir / symbol / expiry / "oiwalls" / f"{day.isoformat()}.parquet"
        )
        buffer = self._buffer(path, OIWALLS_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_gexprofile(
        self,
        symbol: str,
        expiry: str,
        day: dt.date,
        rows: Sequence[GexProfileRow],
        *,
        subdir: str = "gexprofile",
    ) -> Path:
        """Přidá profil plochy do derived/{sym}/{exp}/{subdir} (ADR-0009, #204).

        `subdir`: gexprofile (gamma) / charmprofile / vannaprofile — stejné
        schéma, jiná BS derivace.
        """
        path = self._settings.derived_dir / symbol / expiry / subdir / f"{day.isoformat()}.parquet"
        buffer = self._buffer(path, GEXPROFILE_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows])

    def write_gexforward(
        self, symbol: str, day: dt.date, rows: Sequence[dict[str, object]]
    ) -> Path:
        """Přepíše forward pole v derived/{sym}/gexforward — jen poslední stav (#519)."""
        path = self._settings.derived_dir / symbol / "gexforward" / f"{day.isoformat()}.parquet"
        buffer = self._buffer(path, GEXFORWARD_SCHEMA)
        return buffer.replace_and_write(list(rows))

    def write_gexfield(
        self, symbol: str, expiry: str, day: dt.date, row: GexFieldRow, *, subdir: str = "gexfield"
    ) -> Path:
        """Přepíše modelované pole v derived/{sym}/{exp}/{subdir} — jen poslední stav."""
        path = self._settings.derived_dir / symbol / expiry / subdir / f"{day.isoformat()}.parquet"
        buffer = self._buffer(path, GEXFIELD_SCHEMA)
        return buffer.replace_and_write([asdict(row)])

    def write_bars(
        self, symbol: str, day: dt.date, bars: Sequence[BarLike], *, overwrite: bool = False
    ) -> Path:
        """Zapíše 1min bary podkladu do partice derived/{sym}/bars/{date}.parquet.

        Upsert podle `ts_min`: provizorní bar rozdělané minuty (ADR-0005) se
        příštím cyklem nahradí finálním, ne zdvojí. Původ rozhoduje střet
        (#1055): změřená minuta zůstává, i když backfill z IBKR historical
        přinese tutéž minutu — živý zápis historickou hodnotu nahradí, obráceně ne.
        `overwrite` = bar přepíše řádek své minuty bez ohledu na původ: bar
        z tasty, který cyklus doručil konzumentům, nad provizorním barem IBKR (#1877).
        """
        path = self._settings.derived_dir / symbol / "bars" / f"{day.isoformat()}.parquet"
        buffer = self._buffer(path, BARS_SCHEMA)
        return buffer.append_and_write(
            [
                {
                    "ts_min": bar.ts,
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "volume": bar.volume,
                    # `getattr`, ne pole v protokolu: bary chodí z IBKR i z
                    # backfillu a živá cesta o původu nemusí nic vědět
                    "source": getattr(bar, "source", None) or BAR_SOURCE_LIVE,
                }
                for bar in bars
            ],
            key="ts_min",
            keep_existing=None
            if overwrite
            else lambda existing, incoming: (
                bar_source_rank(existing.get("source")) > bar_source_rank(incoming.get("source"))
            ),
        )

    def bar_minutes(self, symbol: str, day: dt.date) -> set[dt.datetime]:
        """Minuty, které v particii barů UŽ jsou (#617).

        Podklad pro doplnění děr: backfill dostane jen to, co chybí, takže
        se měřená minuta nemá jak přepsat.
        """
        path = self._settings.derived_dir / symbol / "bars" / f"{day.isoformat()}.parquet"
        if not path.exists():
            return set()
        column = pq.read_table(path, columns=["ts_min"]).column("ts_min").to_pylist()
        return {ts.replace(tzinfo=dt.UTC) if ts.tzinfo is None else ts for ts in column if ts}

    def write_bars_by_day(
        self, symbol: str, bars: Sequence[BarLike], *, overwrite: bool = False
    ) -> list[Path]:
        """Zapíše bary do partic podle UTC dne **jejich** `ts`, ne podle dne cyklu (#1002).

        Partice barů = UTC kalendářní den. Půlnoční cyklus 00:00 finalizuje bar
        23:59 dne D — zapsaný pod dnem cyklu skončil v partici D+1 a zdvojil se
        (provizorní verze zůstala v D). Totéž dělala rekonstrukce #617 s celým
        blokem 22:00–23:59 dne D−1 zapsaným pod datem seance. Kdo čte partice
        za sebou (news-engine, sešívání seance v API), dostal objem dvakrát.
        """
        by_day: dict[dt.date, list[BarLike]] = {}
        for bar in bars:
            by_day.setdefault(bar_partition_day(bar.ts), []).append(bar)
        return [
            self.write_bars(symbol, day, group, overwrite=overwrite)
            for day, group in sorted(by_day.items())
        ]

    def drop_live_bars(self, symbol: str, minutes: Sequence[dt.datetime]) -> int:
        """Smaže z partic bary živé cesty vyjmenovaných minut (#1876), vrací jejich počet.

        Je to provizorní bar (ADR-0005) minuty, kterou 5s bary IBKR nepokryly
        celou a tasty ji nedodala: konzumenti dostali mezeru, partice ji má mít
        taky. Díru pak doplní backfill z IBKR historical, který změřenou minutu
        nepřepíše. Řádky doplněného původu (`ibkr_hist`, tasty) zůstávají.
        """
        live = bar_source_rank(None)
        removed = 0
        by_day: dict[dt.date, list[dt.datetime]] = {}
        for ts in minutes:
            by_day.setdefault(bar_partition_day(ts), []).append(ts)
        for day, group in sorted(by_day.items()):
            path = self._settings.derived_dir / symbol / "bars" / f"{day.isoformat()}.parquet"
            if not path.exists():
                continue
            removed += self._buffer(path, BARS_SCHEMA).remove_and_write(
                "ts_min", group, drop=lambda row: bar_source_rank(row.get("source")) == live
            )
        return removed

    def measured_bar_closes(self, symbol: str, day: dt.date) -> dict[dt.datetime, float]:
        """Close měřených minut partice (živá cesta, i NULL ze starých partic) — #1232.

        Reference pro kontrolu doplněných barů: doplněné a rekonstruované
        řádky se vynechávají, aby chybný backfill nebyl sám sobě referencí.
        """
        path = self._settings.derived_dir / symbol / "bars" / f"{day.isoformat()}.parquet"
        if not path.exists():
            return {}
        # Schéma: partice před #1055 sloupec `source` nemají → NULL = živá cesta (#1390)
        table = pq.read_table(path, columns=["ts_min", "close", "source"], schema=BARS_SCHEMA)
        closes: dict[dt.datetime, float] = {}
        for ts, close, source in zip(
            table.column("ts_min").to_pylist(),
            table.column("close").to_pylist(),
            table.column("source").to_pylist(),
            strict=True,
        ):
            if ts is None or close is None or bar_source_rank(source) < bar_source_rank(None):
                continue
            closes[ts.replace(tzinfo=dt.UTC) if ts.tzinfo is None else ts] = float(close)
        return closes

    def bar_minutes_for_days(self, symbol: str, days: Iterable[dt.date]) -> set[dt.datetime]:
        """Sjednocení `bar_minutes` přes všechny partice, do kterých okno zasahuje (#1002).

        Seance začíná 22:00 UTC předchozího dne, takže její minuty leží ve dvou
        particích; kontrola jen proti partici dne seance hlásila večerní blok
        jako chybějící a rekonstrukce ho doplnila podruhé.
        """
        minutes: set[dt.datetime] = set()
        for day in days:
            minutes |= self.bar_minutes(symbol, day)
        return minutes

    def option_quotes_path(self, symbol: str, day: dt.date) -> Path:
        """Partice kotací kontraktů plánu opce (F1b #1747): den = seance plánu."""
        return option_quotes_path(self._settings.derived_dir, symbol, day)

    def write_option_quotes(
        self, symbol: str, day: dt.date, rows: Sequence[OptionQuoteRow]
    ) -> Path:
        """Kotace minuty do derived/{sym}/option_quotes/{date}.parquet (ADR-0062 K2 A, #1747).

        Upsert podle `OPTION_QUOTES_KEY`: restart enginu uprostřed minuty ani opakovaný
        zápis téže minuty řádek nezdvojí. `derived/` je věčný archiv (ADR-0029).
        """
        buffer = self._buffer(self.option_quotes_path(symbol, day), OPTION_QUOTES_SCHEMA)
        return buffer.append_and_write([asdict(row) for row in rows], key=OPTION_QUOTES_KEY)

    def dx_flow_path(self, symbol: str, day: dt.date) -> Path:
        """Partice stínové řady CumΔ (#615): den = obchodní seance, ne UTC den."""
        return self._settings.derived_dir / symbol / "cumdelta_dx" / f"{day.isoformat()}.parquet"

    def write_dx_flow(self, symbol: str, day: dt.date, rows: Sequence[object]) -> Path:
        """Stínové CumΔ minuty (#615) do derived/{sym}/cumdelta_dx/{date}.parquet.

        `derived/` je věčný archiv (ADR-0029): řada je vstup replaye
        a walk-forwardu v6 pro seance před nasazením (ADR-0057 bod 7). Upsert
        podle `ts_min` (#1070): restart uprostřed minuty by jinak zapsal minutu
        dvakrát. Konvence štítku viz `DxFlowRow` (#1586).
        """
        buffer = self._buffer(self.dx_flow_path(symbol, day), DX_FLOW_SCHEMA)
        return buffer.append_and_write(
            [asdict(row) for row in rows],  # type: ignore[call-overload]
            key="ts_min",
        )

    def dx_flow_seed(self, symbol: str, day: dt.date) -> "DxFlowSeed | None":
        """Navázání stínu po restartu (#1070) — viz `read_dx_flow_seed`. Blokující."""
        return read_dx_flow_seed(self.dx_flow_path(symbol, day))

    def write_flow(self, symbol: str, day: dt.date, rows: Sequence[FlowRowLike]) -> Path:
        """Přidá flowΔ/CumΔ minuty do partice derived/{sym}/flow/{date}.parquet."""
        path = self._settings.derived_dir / symbol / "flow" / f"{day.isoformat()}.parquet"
        buffer = self._buffer(path, FLOW_SCHEMA)
        return buffer.append_and_write(
            [
                {
                    "ts_min": row.ts_min,
                    "flow_delta": row.flow_delta,
                    "cum_delta": row.cum_delta,
                    "futures_cvd_delta": row.futures_cvd_delta,
                    "futures_cvd": row.futures_cvd,
                    "source": row.source,
                    "printed_volume": row.printed_volume,
                    "unknown_volume": row.unknown_volume,
                    "structured_volume": row.structured_volume,
                    "fallback_volume": row.fallback_volume,
                    "dropped_no_delta": row.dropped_no_delta,
                }
                for row in rows
            ]
        )

    def _buffer(self, path: Path, schema: pa.Schema) -> _PartitionBuffer:
        with self._lock:
            buffer = self._buffers.get(path)
            fresh = buffer is None
            if buffer is None:
                buffer = _PartitionBuffer(path, schema)
                self._buffers[path] = buffer
            self._touch_tick += 1
            buffer.touched = self._touch_tick
            now = time.monotonic()
            # Nová partice přináší nový den; časová stráž hlídá růst UVNITŘ dne,
            # kdy nové partice nevznikají (#1247). Obojí drží evikci mimo horkou
            # cestu opakovaných zápisů do téže partice.
            if fresh or now - self._last_evict >= self.buffer_evict_every_s:
                self._last_evict = now
                self._evict(keep=path)
            return buffer

    def _evict(self, *, keep: Path) -> None:
        """Zahodí buffery starých dnů a přebytek nad stropem velikosti (#1247).

        Volá se výhradně pod `self._lock` (z `_buffer`) — iteruje slovník bufferů.

        Partice na disku je po každém zápisu kompletní, takže zahození
        bufferu nic neztratí — pozdní zápis do staršího dne si ji načte
        zpátky. Bez toho paměť rostla o celou denní sadu Arrow tabulek za
        každý den běhu (naměřeno 600–750 MB/den, #1247).
        """
        days = [buf.day for buf in self._buffers.values() if buf.day is not None]
        if days:
            newest = max(days)
            self._newest_day = newest if self._newest_day is None else max(self._newest_day, newest)
        dropped = 0
        freed = 0
        if self._newest_day is not None:
            cutoff = self._newest_day - dt.timedelta(days=max(0, self.buffer_keep_days))
            for path, buf in list(self._buffers.items()):
                if path == keep or buf.day is None or buf.day >= cutoff:
                    continue
                freed += buf.nbytes
                dropped += 1
                del self._buffers[path]
        total = sum(buf.nbytes for buf in self._buffers.values())
        while total > self.buffer_max_bytes and len(self._buffers) > 1:
            oldest = min(
                (p for p in self._buffers if p != keep),
                key=lambda p: self._buffers[p].touched,
                default=None,
            )
            if oldest is None:
                break
            buf = self._buffers.pop(oldest)
            total -= buf.nbytes
            freed += buf.nbytes
            dropped += 1
        if dropped:
            logger.info(
                "Uvolněno %d partic z paměti (%.0f MB), zůstává %d (%.0f MB) — "
                "starší dny jen na disku (#1247)",
                dropped,
                freed / 1e6,
                len(self._buffers),
                total / 1e6,
            )

    def buffer_stats(self) -> dict[str, int]:
        """Živé buffery partic pro /status (#1247)."""
        with self._lock:
            return {
                "partitions": len(self._buffers),
                "bytes": sum(buf.nbytes for buf in self._buffers.values()),
            }


def read_netflow_latest(
    path: Path,
    *,
    start: dt.datetime | None = None,
    end: dt.datetime | None = None,
    sources: frozenset[str | None] | None,
) -> dict[tuple[float, str], float]:
    """Poslední kumulativní net per strana z partice netflow (#232).

    Slouží k navázání kumulativu po restartu enginu uprostřed dne — bez toho
    by FA odhad začínal od nuly a zahodil celý dopolední tok. Neexistující
    partice vrací prázdnou mapu. Blokující čtení — volat přes to_thread.

    `start`/`end` (#638): jen řádky v okně [start, end) — kumulativ je od #638
    kotvený na Globex seanci, takže seed nesmí přenést stav PŘEDCHOZÍ seance
    ležící v téže UTC partici (engine spadlý před 17:00 CT).

    `sources` (#1460): jen řádky s hodnotou `source` z množiny (NULL = partice
    před #1460, viz `compute/cumdelta.stored_sources`); None = bez filtru zdroje.
    Řádek s NULL netem se přeskakuje — není to měření, ne nula. Čte se přes
    `schema=`, takže staré partice bez sloupce `source` nespadnou.
    """
    if not path.exists():
        return {}
    table = pq.read_table(path, schema=NETFLOW_SCHEMA)
    latest: dict[tuple[float, str], tuple[dt.datetime, float]] = {}
    columns = [
        table.column(name).to_pylist()
        for name in ("ts_min", "strike", "right", "net_volume", "source")
    ]
    for ts, strike, right, net, source in zip(*columns, strict=True):
        if ts is None or net is None:
            continue
        if (start is not None and ts < start) or (end is not None and ts >= end):
            continue
        if sources is not None and source not in sources:
            continue
        key = (float(strike), str(right))
        current = latest.get(key)
        if current is None or ts >= current[0]:
            latest[key] = (ts, float(net))
    return {key: net for key, (_, net) in latest.items()}


@dataclass(frozen=True)
class DxFlowSeed:
    """Stav stínové řady CumΔ z uložené partice seance (#1070).

    Kumulativy jsou z posledního řádku, denní čítače součet přes všechny řádky
    — přesně to, co by akumulátor držel, kdyby engine neběžel od nuly.
    """

    ts_min: dt.datetime
    cum_ring: float
    cum_hot: float
    trades: int
    unknown_side: int
    volume: float
    dropped_no_context: int


def read_dx_flow_seed(path: Path) -> DxFlowSeed | None:
    """Poslední stav stínové řady z partice `cumdelta_dx` (#1070); None = bez řádků.

    Stín do #1070 začínal po každém restartu enginu od nuly (1–4× denně), takže
    uložené kumulativy nešly hladinově srovnat s živou řadou, která se navazuje
    podle #638. Partice stínu je per obchodní seance, takže okno není třeba —
    všechny řádky patří do téže seance. Blokující čtení — volat přes to_thread.
    """
    if not path.exists():
        return None
    table = pq.read_table(path, schema=DX_FLOW_SCHEMA)
    if table.num_rows == 0:
        return None
    ts_col = table.column("ts_min").to_pylist()
    cum_ring = table.column("cum_ring").to_pylist()
    cum_hot = table.column("cum_hot").to_pylist()
    last_idx: int | None = None
    for idx, ts in enumerate(ts_col):
        if ts is None:
            continue
        if last_idx is None or ts >= ts_col[last_idx]:
            last_idx = idx
    if last_idx is None:
        return None

    def total(name: str) -> float:
        return float(sum(value or 0 for value in table.column(name).to_pylist()))

    return DxFlowSeed(
        ts_min=ts_col[last_idx],
        cum_ring=float(cum_ring[last_idx] or 0.0),
        cum_hot=float(cum_hot[last_idx] or 0.0),
        trades=int(total("trades")),
        unknown_side=int(total("unknown_side")),
        volume=total("volume"),
        dropped_no_context=int(total("dropped_no_context")),
    )


def read_last_cum_delta(
    paths: Sequence[Path],
    *,
    start: dt.datetime,
    end: dt.datetime,
    sources: frozenset[str | None],
) -> float | None:
    """Poslední měřená `cum_delta` zdroje z flow partic v okně seance [start, end) (#638).

    Navázání CumΔ po restartu uprostřed seance — seance může ležet ve dvou
    UTC particích (večer D−1 + D), proto seznam cest. Bez řádku v okně None.
    Blokující čtení — volat přes to_thread.

    `sources` (#1460): jen řádky s hodnotou `source` z množiny (viz
    `compute/cumdelta.stored_sources`). Řádek s NULL CumΔ (mezera trade
    větve, ADR-0057 bod 3) se přeskakuje: kumulativ po mezeře pokračuje
    od poslední měřené úrovně, ne od nuly.
    """
    return _read_last_flow_value(paths, "cum_delta", start=start, end=end, sources=sources)


def read_last_futures_cvd(
    paths: Sequence[Path],
    *,
    start: dt.datetime,
    end: dt.datetime,
) -> float | None:
    """Poslední ne-null `futures_cvd` z flow partic v okně seance [start, end) (#1603).

    Navázání CVD podkladu po restartu uprostřed seance, i v pauze Globexu.
    NULL = minuta bez registrovaného streameru front future, přeskakuje se.
    Zdroj CumΔ (`source`) se nefiltruje — CVD je tok futures z tisků burzy
    a na mechanice CumΔ nezávisí. Blokující čtení — volat přes to_thread.
    """
    return _read_last_flow_value(paths, "futures_cvd", start=start, end=end, sources=None)


def _read_last_flow_value(
    paths: Sequence[Path],
    column: str,
    *,
    start: dt.datetime,
    end: dt.datetime,
    sources: frozenset[str | None] | None,
) -> float | None:
    """Poslední ne-null hodnota sloupce flow partic v okně [start, end); `sources`
    None = bez filtru zdroje."""
    best: tuple[dt.datetime, float] | None = None
    for path in paths:
        if not path.exists():
            continue
        table = pq.read_table(path, schema=FLOW_SCHEMA)
        for ts, value, source in zip(
            table.column("ts_min").to_pylist(),
            table.column(column).to_pylist(),
            table.column("source").to_pylist(),
            strict=True,
        ):
            if ts is None or value is None or ts < start or ts >= end:
                continue
            if sources is not None and source not in sources:
                continue
            if best is None or ts >= best[0]:
                best = (ts, float(value))
    return best[1] if best is not None else None


def read_last_pipeline_strikes(
    derived_dir: Path,
    snapshots_dir: Path,
    symbol: str,
    expiry: str,
    days: Sequence[dt.date],
    *,
    start: dt.datetime,
    end: dt.datetime,
) -> tuple[float, ...]:
    """Striky pásma v poslední minutě, kterou pipeline expirace zapsala v okně seance (#1849).

    Navázání denní obálky po startu uprostřed seance (#1940): obálka jen roste
    (ADR-0002) a žije jen v paměti, nový proces by ji postavil znovu kolem spotu.
    Minutu pipeline pozná řada levels, kterou píše jen runtime IBKR řetězu; snímky
    téže expirace píše i extended větev tasty, a to v celé své šířce, dokud expirace
    nepatří IBKR (start bez TWS, #616). Proto se striky berou jen z minuty s levels.
    Okno [start, end) = seance (`session_bounds`), ať se nenaváže obálka jiné seance.
    Bez takové minuty prázdná n-tice. Blokující čtení — volat přes to_thread.
    """
    last: dt.datetime | None = None
    for day in days:
        path = derived_dir / symbol / expiry / "levels" / f"{day.isoformat()}.parquet"
        if not path.exists():
            continue
        for ts in pq.read_table(path, columns=["ts_min"]).column("ts_min").to_pylist():
            if ts is None or ts < start or ts >= end:
                continue
            if last is None or ts > last:
                last = ts
    if last is None:
        return ()
    path = snapshots_dir / symbol / expiry / f"{last.date().isoformat()}.parquet"
    if not path.exists():
        return ()
    table = pq.read_table(path, columns=["ts_min", "strike"])
    minute = pa.scalar(last, type=table.schema.field("ts_min").type)
    strikes = table.filter(pc.equal(table.column("ts_min"), minute)).column("strike")
    return tuple(sorted({float(k) for k in strikes.to_pylist() if k is not None}))


def read_levels_partition(
    derived_dir: Path, symbol: str, expiry: str, day: dt.date
) -> list[LevelsRow] | None:
    """Řádky `levels` řetězu z partice UTC dne `day` v pořadí zápisu; None = partice není.

    Hodnota, kterou řádek nenese, je None (i `total_gex`). Blokující čtení.
    """
    path = derived_dir / symbol / expiry / "levels" / f"{day.isoformat()}.parquet"
    if not path.exists():
        return None
    table = pq.read_table(path, columns=LEVELS_SCHEMA.names)
    return [LevelsRow(**row) for row in table.to_pylist()]


def read_features_max_pain(
    derived_dir: Path, symbol: str, expiry: str, day: dt.date
) -> list[tuple[dt.datetime, float | None]] | None:
    """Štítek minuty a max pain řádků logu `features` expirace z partice UTC dne `day`,
    v pořadí zápisu; None = partice není. Blokující čtení.
    """
    path = derived_dir / symbol / "features" / f"{day.isoformat()}.parquet"
    if not path.exists():
        return None
    table = pq.read_table(path, columns=["ts", "expiry", "max_pain"])
    mine = table.filter(pc.equal(table.column("expiry"), expiry))
    return [(row["ts"], row["max_pain"]) for row in mine.to_pylist()]


def read_session_features(
    derived_dir: Path, symbol: str, expiry: str, *, start: dt.datetime, end: dt.datetime
) -> list[FeatureRow]:
    """Minuty feature logu expirace v okně seance [start, end), seřazené podle času (#1943).

    Navázání historie detektorů setupů po založení pipeline uprostřed seance:
    feature log je vstupní vektor detektoru minuty (`MinuteInputs` + metriky),
    takže z něj jde historie odvodit bez přepočtu. Čtou se všechny UTC partice
    okna (seance = večer D−1 a D, #1002, #1390); jiná expirace (před rollem
    v settle) se nenačte. Partice starší než některý sloupec se čte se schématem (chybějící
    sloupec = NULL). Chybějící partice = žádné minuty, ne chyba. Blokující
    čtení — volat přes to_thread.
    """
    rows: dict[dt.datetime, FeatureRow] = {}
    day = start.astimezone(dt.UTC).date()
    last = (end.astimezone(dt.UTC) - dt.timedelta(microseconds=1)).date()
    while day <= last:
        path = derived_dir / symbol / "features" / f"{day.isoformat()}.parquet"
        day += dt.timedelta(days=1)
        if not path.exists():
            continue
        table = pq.read_table(path, schema=FEATURES_SCHEMA)
        ts_type = table.schema.field("ts").type
        mask = pc.and_(
            pc.and_(
                pc.greater_equal(table.column("ts"), pa.scalar(start, type=ts_type)),
                pc.less(table.column("ts"), pa.scalar(end, type=ts_type)),
            ),
            pc.equal(table.column("expiry"), expiry),
        )
        for row in table.filter(mask).to_pylist():
            rows[row["ts"]] = FeatureRow(**row)
    return [rows[ts] for ts in sorted(rows)]
