"""Měření doby startovního doplnění barů z logů enginu (#2055) na syntetických logech."""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "measure_startup_backfill_2055.py"
START_LINE = "gexlens_engine.diagnostics Zaseknutý proces jde rozebrat: `docker kill -s USR1 <k>`"


@pytest.fixture(scope="module")
def mod() -> Any:
    spec = importlib.util.spec_from_file_location("measure_startup_backfill_2055", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def utc(day: int, hour: int, minute: int, second: int = 0) -> dt.datetime:
    return dt.datetime(2026, 12, day, hour, minute, second, tzinfo=dt.UTC)


def test_starty_se_poznaji_podle_radku_startu_ne_podle_prvniho_radku(
    mod: Any, tmp_path: Path
) -> None:
    # Jeden soubor nese dva starty téhož kontejneru; značky jsou ve dvou tvarech
    (tmp_path / "engine-a.log").write_text(
        "\n".join(
            [
                "SyntaxWarning bez časové značky",
                f"2026-12-03 12:49:10,776 {START_LINE}",
                "2026-12-03 12:50:07,674 gexlens.engine Backfill ES: 13 dní, 14105 barů",
                "2026-12-03 12:50:33,556 gexlens.engine Backfill NQ: 13 dní, 14105 barů",
                "2026-12-03 21:01:35,933 gexlens.engine Backfill ES: 13 dní, 14597 barů",
                f"2026-12-07T22:17:16.100Z {START_LINE}",
                "2026-12-07T22:17:20 gexlens.engine IBKR se za 30 s nepřipojil — engine startuje",
                "2026-12-07T22:18:34 gexlens.engine Backfill barů ES selhal — svíčky ze streamu",
                "2026-12-07T22:18:35 gexlens.engine Backfill NQ: 13 dní, 14600 barů",
            ]
        ),
        encoding="utf-8",
    )
    # Uložený výpis začíná uprostřed běhu a je v jiném kódování: startem není
    (tmp_path / "engine-b.log").write_bytes(
        "2026-12-09 05:42:32,964 httpx HTTP Request: POST\n"
        "2026-12-09 21:03:24,011 gexlens.engine Backfill ES: 13 dní, 14598 barů\n".encode("cp1250")
    )
    # Týž start uložený podruhé se nepočítá dvakrát
    (tmp_path / "engine-c.log").write_text(
        f"2026-12-03 12:49:10,776 {START_LINE}\n"
        "2026-12-03 12:50:07,674 gexlens.engine Backfill ES: 13 dní, 14105 barů\n",
        encoding="utf-8",
    )

    starts, mid_run = mod.read_starts(sorted(tmp_path.glob("engine-*.log")))
    assert [start.ts for start in starts] == [utc(3, 12, 49, 10), utc(7, 22, 17, 16)]
    first, second = starts
    assert (first.seconds("ES"), first.seconds("NQ")) == (57, 83)
    assert not first.failed and not first.without_ibkr
    assert (second.seconds("ES"), second.seconds("NQ")) == (None, 79)
    assert second.failed == {"ES"} and second.without_ibkr
    assert mid_run == [("engine-b.log", utc(9, 5, 42, 32))]
    assert mod.in_globex_pause(second.ts) and not mod.in_globex_pause(first.ts)
