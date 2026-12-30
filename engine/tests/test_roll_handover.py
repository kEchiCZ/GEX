"""Roll v settle bez mezery v kalibrovaném řetězu D+1 (#1460, varianta C, ADR-0057 bod 6).

Celý den nad skutečnými objekty: vzorky `TradeBranchMonitor` každou minutu,
tisky přes trasy (`route_trade`) s bránou orchestrátoru (`_tasty_event`: symbol
bez pipeline jen s čekajícím předáním, `pending_handovers`), cykly runtime
sekundáru a po rollu aktivního runtime, který převezme tracker sekundáru
(`EngineRuntime.take_over`), přestavba tras plánem až po vzorku téže iterace
(`on_pipeline_created` jen probudí plán). Tisky mezi posledním cyklem sekundáru
a novou pipeline jsou v netu trackeru řetězu D+1 k řezu; restart v rollu je
mezera (NULL v řádku flow). Plán subskripcí model nemá — řetěz čekajícího
předání v něm drží `pending_handovers` (test v test_trade_branch.py). Mechaniku
v6 volí explicitní zdroj trackeru (`SOURCE_AGGRESSOR`). Kalibrace FA pod v6 net
nečte (ρ z objemu ze snímků, ADR-0061, `test_facalibration.py`) a netflow se
pod v6 nepíše (#1667); test hlídá předání netu v trackeru a CumΔ.
"""

import datetime as dt
from dataclasses import dataclass
from pathlib import Path

import pandas as pd
import pytest
from sqlalchemy import create_engine

from gexlens_engine.compute.cumdelta import SOURCE_AGGRESSOR, CumDeltaTracker
from gexlens_engine.compute.marketclock import daily_close_utc
from gexlens_engine.compute.settle import session_bounds, settle_ts, trading_session_date
from gexlens_engine.config import Settings
from gexlens_engine.ibkr.discovery import OptionContractSpec
from gexlens_engine.ibkr.mock import MockQuoteStreamer
from gexlens_engine.ibkr.scheduler import SubscriptionScheduler
from gexlens_engine.runtime import EngineRuntime, PublisherLike
from gexlens_engine.storage.oi_archive import OIEodRepository
from gexlens_engine.storage.parquet_store import SnapshotWriter
from gexlens_engine.tasty.trade_branch import (
    TradeBranchMonitor,
    build_routes,
    pending_handovers,
    route_trade,
)

MIN = dt.timedelta(minutes=1)
STRIKES = [7500.0 + 10 * i for i in range(5)]
SPOT = 7520.0


class NullPublisher(PublisherLike):
    async def status(self, **fields: object) -> None:
        return None

    async def publish(self, channel: str, data: dict[str, object]) -> None:
        return None


@dataclass
class Pipe:
    runtime: EngineRuntime
    next_runtime: EngineRuntime | None


@dataclass(frozen=True)
class RollDay:
    session: dt.date  # den D, jehož settle roluje
    expiry_d1: str  # sekundár celou seanci D = kalibrovaný řetěz (#1580)
    expiry_d2: str


def streamer_of(spec: OptionContractSpec) -> str:
    return f"./E{spec.expiry}{spec.right}{spec.strike:.0f}:XCME"


def _specs(expiry: str) -> list[OptionContractSpec]:
    return [
        OptionContractSpec("ES", "FOP", expiry, strike, right, "CME", "E3D", "50")
        for strike in STRIKES
        for right in ("C", "P")
    ]


def _runtime(
    settings: Settings, repo: OIEodRepository, expiry: str, *, secondary: bool
) -> EngineRuntime:
    return EngineRuntime(
        settings=settings,
        scheduler=SubscriptionScheduler(MockQuoteStreamer(), settings),
        writer=SnapshotWriter(settings),
        oi_repository=repo,
        publisher=NullPublisher(),
        symbol="ES",
        expiry=expiry,
        multiplier=50.0,
        contracts=_specs(expiry),
        cum_delta=CumDeltaTracker(multiplier=50.0, source=SOURCE_AGGRESSOR),
        push_status=False,
        secondary=secondary,
    )


async def _simulate(
    tmp_path: Path,
    day: RollDay,
    *,
    handover: bool = True,
    secondary_at_roll: bool = False,
) -> tuple[Settings, EngineRuntime]:
    """Den D od pauzy před seancí do řezu 16:00 CT; tisky 100 kontraktů BUY na call stranu.

    Vrací nastavení a aktivní runtime řetězu D+1 po řezu.

    Tisky: 50 hodinu po openu, 20 minutu před settle, 10 mezi zastavením staré
    a založením nové pipeline, 10 před prvním vzorkem nové pipeline a 10 pět
    minut po settle. Sekundár naposledy cykluje 2 min před settle (NQ 19. 10.),
    nebo s `secondary_at_roll` přímo v iteraci rollu (ES 19. 10.: 19:57, 20:00).
    """
    settings = Settings(data_dir=tmp_path)
    db = create_engine(f"sqlite+pysqlite:///{tmp_path / 'db.sqlite'}")
    repo = OIEodRepository(db)
    repo.ensure_schema()

    session_open = session_bounds(day.session)[0]
    start = session_open - 30 * MIN  # pauza nebo víkend: hranice prvního okna známá
    roll = settle_ts(day.session)
    cutoff = daily_close_utc(day.session)
    old_pipe = Pipe(
        runtime=_runtime(settings, repo, day.session.strftime("%Y%m%d"), secondary=False),
        next_runtime=_runtime(settings, repo, day.expiry_d1, secondary=True),
    )
    secondary = old_pipe.next_runtime
    assert secondary is not None
    routes = {"ES": build_routes(old_pipe, streamer_of)}
    pipe: Pipe | None = old_pipe
    monitor = TradeBranchMonitor()
    clock = [start]

    def sample(now: dt.datetime) -> None:
        clock[0] = now
        assert pipe is not None
        monitor.sample(
            now,
            {"ES": pipe},
            routes,
            connected=True,
            reconnects=0,
            last_event_among=lambda _streamers: clock[0],
        )

    handovers: dict[str, EngineRuntime] = {}

    def prints(now: dt.datetime, size: float) -> None:
        pipes = {} if pipe is None else {"ES": pipe}
        if not pipes and "ES" not in pending_handovers(pipes, handovers):
            return  # orchestrátor tisk symbolu bez pipeline a bez předání nedoručí
        for strike in STRIKES:
            spec = OptionContractSpec("ES", "FOP", day.expiry_d1, strike, "C", "CME", "E3D", "50")
            target = route_trade(routes["ES"], pipe, streamer_of(spec))
            assert target is not None
            tracker, routed = target
            tracker.add_dx_trade(routed, size, "BUY", 0.5, session_date=trading_session_date(now))

    schedule = {session_open + 60 * MIN: 50.0, roll - MIN: 20.0, roll + 5 * MIN: 10.0}
    if secondary_at_roll:
        secondary_cycles = {session_open + 90 * MIN, roll - 3 * MIN, roll}
    else:
        secondary_cycles = {session_open + 90 * MIN, roll - 2 * MIN}
    active: EngineRuntime | None = None
    active_cycles = {roll + MIN, roll + 2 * MIN, cutoff - MIN, cutoff}
    now = start
    while now <= cutoff:
        if now in schedule:
            prints(now, schedule[now])
        if now == roll + MIN:
            # Další iterace orchestrátoru: nová pipeline nad D+1 (#1460, varianta C)
            active = _runtime(settings, repo, day.expiry_d1, secondary=False)
            waiting = handovers.get("ES")
            if waiting is not None:
                active.take_over(waiting)
            prints(now, 10.0)  # během zakládání: drží ho čekající předání
            pipe = Pipe(active, _runtime(settings, repo, day.expiry_d2, secondary=True))
            handovers.pop("ES", None)
        sample(now)  # převzatému trackeru patří sekundární část starých tras
        if now in secondary_cycles:
            await secondary.run_cycle(now, SPOT, [])
        if active is not None and now in active_cycles:
            await active.run_cycle(now, SPOT, [])
        if now == roll + MIN:
            assert pipe is not None
            routes = {"ES": build_routes(pipe, streamer_of)}  # plán po probuzení
        if now == roll:
            # Konec cyklu rollu: stará pipeline se zastaví, trasy zůstávají
            pipe = None
            if handover:
                handovers["ES"] = secondary
            prints(now, 10.0)
        now += MIN

    assert active is not None
    return settings, active


def _flow(settings: Settings) -> pd.DataFrame:
    """Řádky flow symbolu (píše jen aktivní runtime, sekundár ne) seřazené podle minuty."""
    paths = sorted((settings.derived_dir / "ES" / "flow").glob("*.parquet"))
    return pd.concat([pd.read_parquet(path) for path in paths]).sort_values("ts_min")


ROLL_DAYS = [
    # Pondělí v létě: settle 20:00 UTC, řez 21:00 UTC (roll 19. 10. 2026, open v neděli)
    RollDay(dt.date(2026, 10, 19), "20261020", "20261021"),
    # Středa v létě: seance od denního openu 17:00 CT v úterý po pauze
    RollDay(dt.date(2026, 10, 21), "20261022", "20261023"),
    # Pátek: D+1 je pondělní expirace
    RollDay(dt.date(2026, 10, 23), "20261026", "20261027"),
    # Seance pondělí: open v neděli 22:00 UTC, netflow v nedělní i pondělní partici
    RollDay(dt.date(2026, 10, 26), "20261027", "20261028"),
    # Zimní čas: settle 21:00 UTC, řez 22:00 UTC
    RollDay(dt.date(2026, 11, 4), "20261105", "20261106"),
    # Zkrácená seance po Thanksgiving: settle 13:00 ET = 18:00 UTC, trh do 12:15 CT
    RollDay(dt.date(2026, 11, 27), "20261130", "20261201"),
]


@pytest.mark.parametrize(
    "secondary_at_roll", [False, True], ids=["sekundar-2min", "sekundar-v-rollu"]
)
@pytest.mark.parametrize(
    "day",
    ROLL_DAYS,
    ids=["pondeli", "streda", "patek", "nedelni-open", "zimni-cas", "zkracena"],
)
async def test_roll_predani_bez_mezery(
    tmp_path: Path, day: RollDay, secondary_at_roll: bool
) -> None:
    settings, active = await _simulate(tmp_path, day, secondary_at_roll=secondary_at_roll)
    tracker = active.cum_delta
    assert tracker is not None
    # Net k řezu nese všechny tisky dne, i ty mezi posledním cyklem sekundáru
    # a novou pipeline; minuta s mezerou by je vrátila
    calls = {spec.strike: net for spec, net in tracker.net_volumes().items() if spec.right == "C"}
    assert calls == {strike: 100.0 for strike in STRIKES}
    flow = _flow(settings)
    assert flow["ts_min"].iloc[0] == settle_ts(day.session) + MIN
    assert flow["flow_delta"].notna().all()  # první minuta aktivního D+1 je měřená
    assert not (settings.derived_dir / "ES" / day.expiry_d1 / "netflow").exists()


async def test_restart_v_rollu_je_mezera(tmp_path: Path) -> None:
    """Bez předání (restart procesu, pipeline nevznikla hned po rollu) je první minuta mezera.

    Tisky mezi zastavením a založením orchestrátor nedoručí (symbol bez pipeline
    i bez čekajícího předání), nový tracker je nezná.
    """
    day = ROLL_DAYS[0]
    settings, _active = await _simulate(tmp_path, day, handover=False)
    flow = _flow(settings)
    assert flow["ts_min"].iloc[0] == settle_ts(day.session) + MIN
    assert flow["flow_delta"].isna().tolist()[0]
