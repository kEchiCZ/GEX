"""Status enginu v roli prohlížení nevyvolá upozornění na výpadek IBKR (#1847).

API vyhodnocuje výpadek nad snímkem statusu (`internal_status` → `observe_connection`).
Stroj v prohlížení spojení nemá a hlídač výpadku na něm neběží (ADR-0063 bod 2), takže
pole, která engine v prohlížení posílá, nesmí při otevřeném trhu zvonit ani jít na Telegram.
"""

import asyncio
import datetime as dt

from gexlens_api.alerts import AlertEngine
from gexlens_api.live import LiveHub
from gexlens_api.status import StatusStore
from gexlens_engine.instance import VIEWER_STATUS

# Středa 2. 12. 2026 15:30 UTC = 9:30 CT, seance běží (CST, UTC−6)
OPEN_WEDNESDAY = dt.datetime(2026, 12, 2, 15, 30, tzinfo=dt.UTC)


def _alerts(queue: asyncio.Queue[dict[str, object]]) -> list[object]:
    return [queue.get_nowait()["data"] for _ in range(queue.qsize())]


async def test_prohlizeni_po_aktivnim_behu_nezvoni() -> None:
    hub = LiveHub()
    subscriber_id, queue = hub.register()
    hub.subscribe(subscriber_id, ["alerts"])
    alerts = AlertEngine(hub)
    store = StatusStore()

    store.update(engine="online", connection="connected", last_tick_ts="2026-12-02T15:29:00Z")
    connection = store.snapshot().get("connection")
    assert (
        alerts.observe_connection(
            connection if isinstance(connection, str) else None, now=OPEN_WEDNESDAY
        )
        is False
    )

    for minute in range(3):
        store.update(**VIEWER_STATUS, role="viewer", epoch=1)
        snapshot = store.snapshot()
        connection = snapshot.get("connection")
        fired = alerts.observe_connection(
            connection if isinstance(connection, str) else None,
            now=OPEN_WEDNESDAY + dt.timedelta(minutes=minute + 1),
        )
        assert fired is False
        assert snapshot["engine"] == "viewer"
        assert snapshot["last_tick_ts"] is None

    assert _alerts(queue) == []
