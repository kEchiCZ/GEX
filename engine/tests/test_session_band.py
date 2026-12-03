"""Navázání denní obálky striků při startu uprostřed seance (#1849, #1940)."""

import datetime as dt
import logging
from pathlib import Path

import pytest

from gexlens_engine import __main__ as engine_main
from gexlens_engine.config import Settings
from gexlens_engine.ibkr.discovery import ExpiryInfo, select_band
from gexlens_engine.storage.parquet_store import LevelsRow, SnapshotRow, SnapshotWriter

STRIKES = tuple(float(k) for k in range(7000, 8005, 5))
INFO = ExpiryInfo("E3D", "20260716", "CME", "50", STRIKES)
SPOT = 7321.25
# Čtvrtek 16. 7. 2026 15:10 ET (CDT): seance 16. 7. běží od 15. 7. 22:00 UTC
NOW = dt.datetime(2026, 7, 16, 19, 10, tzinfo=dt.UTC)


def _pipeline_minute(settings: Settings, ts: dt.datetime, strikes: list[float]) -> None:
    writer = SnapshotWriter(settings)
    writer.write_minute(
        "ES",
        INFO.expiry,
        ts.date(),
        [
            SnapshotRow(ts, k, right, 1.0, 1.5, 1.2, 10.0, 0.2, 0.5, 0.01, -0.1, 0.3, 100.0, 0.0)
            for k in strikes
            for right in ("C", "P")
        ],
    )
    writer.write_levels(
        "ES", INFO.expiry, ts.date(), [LevelsRow(ts, 7400.0, 7500.0, 7250.0, 7400.0, 61.0)]
    )


async def test_start_uprostred_seance_navaze_obalku_z_partic(tmp_path: Path) -> None:
    """Restart v 15:10 ET po poslední minutě 15:07: obálka 7215–7615 zůstane, nevycentruje se."""
    settings = Settings(data_dir=tmp_path / "data")
    held = [7215.0 + 5 * i for i in range(81)]
    _pipeline_minute(settings, NOW - dt.timedelta(minutes=3), held)
    fallback = select_band(STRIKES, SPOT, settings.strike_range_points)

    band = await engine_main.session_band(settings, "ES", INFO, fallback, NOW)

    assert (band.low, band.high) == (7215.0, 7615.0)
    assert band.strikes == tuple(held)
    assert fallback.strikes[0] == 7125.0  # bez navázání by přibyly striky pod 7215


@pytest.mark.parametrize(
    "written",
    [
        # Včerejší seance (15. 7. 19:07 UTC leží v partici 15. 7., ale před oknem)
        dt.datetime(2026, 7, 15, 19, 7, tzinfo=dt.UTC),
        # Páteční seance před nedělním otevřením
        dt.datetime(2026, 7, 17, 20, 59, tzinfo=dt.UTC),
    ],
    ids=["vcerejsi", "patek"],
)
async def test_obalka_jine_seance_se_nenavaze(tmp_path: Path, written: dt.datetime) -> None:
    """Jiná seance se nenačte; nedělní otevření 17:00 CT začne kolem spotu (#1460)."""
    settings = Settings(data_dir=tmp_path / "data")
    _pipeline_minute(settings, written, [7215.0, 7615.0])
    fallback = select_band(STRIKES, SPOT, settings.strike_range_points)
    now = NOW if written.day == 15 else dt.datetime(2026, 7, 19, 22, 0, tzinfo=dt.UTC)

    assert await engine_main.session_band(settings, "ES", INFO, fallback, now) is fallback


async def test_chyba_cteni_obalky_se_ohlasi_a_start_jede(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Poškozená partice: start s obálkou kolem spotu a chyba v logu, ne pád ani tichá změna."""
    settings = Settings(data_dir=tmp_path / "data")
    fallback = select_band(STRIKES, SPOT, settings.strike_range_points)

    def broken(*_args: object, **_kwargs: object) -> tuple[float, ...]:
        raise OSError("mock: poškozená partice")

    monkeypatch.setattr(engine_main, "read_last_pipeline_strikes", broken)
    with caplog.at_level(logging.ERROR, logger=engine_main.logger.name):
        band = await engine_main.session_band(settings, "ES", INFO, fallback, NOW)

    assert band is fallback
    assert "nejde přečíst" in caplog.text
