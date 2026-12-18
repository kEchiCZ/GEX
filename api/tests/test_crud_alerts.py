"""Integrační testy CRUD a alert enginu (issue #21)."""

import asyncio
import datetime as dt
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from gexlens_api.alerts import AlertEngine
from gexlens_api.live import LiveHub
from gexlens_api.main import create_app
from gexlens_engine.config import Settings


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    settings = Settings(
        data_dir=tmp_path / "data",
        database_url=f"sqlite+pysqlite:///{tmp_path / 'meta.db'}",
    )
    return TestClient(create_app(settings))


# ── CRUD integračně (AC) ───────────────────────────────────────────


def test_watchlist_ticker_validace(client: TestClient) -> None:
    """#1191: kořen i pinovaný kontrakt projdou (uppercase), nesmysl 422."""
    assert client.post("/watchlist", json={"symbol": "esz6"}).json()["symbol"] == "ESZ6"
    assert client.post("/watchlist", json={"symbol": "nq"}).json()["symbol"] == "NQ"
    assert client.post("/watchlist", json={"symbol": "ES-Z6"}).status_code == 422
    assert client.post("/watchlist", json={"symbol": "ES Z6"}).status_code == 422


def test_watchlist_crud(client: TestClient) -> None:
    assert client.get("/watchlist").json() == {"watchlist": []}

    created = client.post("/watchlist", json={"symbol": "ES"})
    assert created.status_code == 201
    item_id = created.json()["id"]
    client.post("/watchlist", json={"symbol": "SPY"})

    listed = client.get("/watchlist").json()["watchlist"]
    assert [item["symbol"] for item in listed] == ["ES", "SPY"]

    assert client.post("/watchlist", json={"symbol": "ES"}).status_code == 409  # duplicita
    assert client.delete(f"/watchlist/{item_id}").status_code == 204
    assert client.delete(f"/watchlist/{item_id}").status_code == 404
    assert [i["symbol"] for i in client.get("/watchlist").json()["watchlist"]] == ["SPY"]


def test_alerts_crud_and_validation(client: TestClient) -> None:
    created = client.post(
        "/alerts",
        json={"symbol": "ES", "kind": "disconnect", "params": {"note": "provozni"}},
    )
    assert created.status_code == 201
    alert_id = created.json()["id"]
    assert created.json()["enabled"] is True

    invalid = client.post("/alerts", json={"symbol": "ES", "kind": "teleport"})
    assert invalid.status_code == 422  # neznámý druh alertu
    # Odstraněné druhy (#949 B) už API nesmí přijmout — pravidlo, které nikdo
    # nevyhodnocuje, je horší než odmítnutí
    zruseny = client.post("/alerts", json={"symbol": "ES", "kind": "price_cross"})
    assert zruseny.status_code == 422

    patched = client.patch(f"/alerts/{alert_id}", json={"enabled": False})
    assert patched.json()["enabled"] is False
    assert patched.json()["params"] == {"note": "provozni"}  # params nezměněny

    assert client.patch(f"/alerts/{alert_id}", json={}).status_code == 422
    assert client.delete(f"/alerts/{alert_id}").status_code == 204
    assert client.get("/alerts").json() == {"alerts": []}


def test_annotations_crud(client: TestClient) -> None:
    payload = {"tool": "arrow", "color": "#ff0000", "points": [[1, 7600], [5, 7650]]}
    created = client.post(
        "/annotations", json={"symbol": "ES", "day": "2026-07-16", "payload": payload}
    )
    assert created.status_code == 201

    listed = client.get("/annotations", params={"symbol": "ES", "date": "2026-07-16"}).json()
    assert len(listed["annotations"]) == 1
    assert listed["annotations"][0]["payload"] == payload

    other_day = client.get("/annotations", params={"symbol": "ES", "date": "2026-07-15"}).json()
    assert other_day["annotations"] == []  # persistence per instrument+den (SPEC 7.4)

    annotation_id = created.json()["id"]

    # Přesun tažením (#589): PUT přepíše payload a drží id, symbol i den
    moved = {"tool": "arrow", "color": "#ff0000", "points": [[3, 7620], [7, 7670]]}
    updated = client.put(f"/annotations/{annotation_id}", json={"payload": moved})
    assert updated.status_code == 200
    assert updated.json()["id"] == annotation_id
    assert updated.json()["payload"] == moved
    after = client.get("/annotations", params={"symbol": "ES", "date": "2026-07-16"}).json()
    assert after["annotations"] == [
        {"id": annotation_id, "symbol": "ES", "day": "2026-07-16", "payload": moved}
    ]
    assert client.put("/annotations/424242", json={"payload": moved}).status_code == 404

    assert client.delete(f"/annotations/{annotation_id}").status_code == 204
    assert client.delete(f"/annotations/{annotation_id}").status_code == 404


def test_settings_roundtrip(client: TestClient) -> None:
    assert client.get("/settings").json() == {"settings": {}}
    client.put("/settings/theme", json={"value": "dark"})
    client.put("/settings/strike_range_points", json={"value": 200})
    client.put("/settings/theme", json={"value": "light"})  # upsert

    assert client.get("/settings").json() == {
        "settings": {"theme": "light", "strike_range_points": 200}
    }


# ── Provozní alerty (#949 varianta B) ──────────────────────────────


def _drain(queue: asyncio.Queue[dict[str, object]]) -> list[dict[str, object]]:
    """Vybere všechny alerty z fronty subskribenta a vrátí jejich `data`."""
    messages = [queue.get_nowait() for _ in range(queue.qsize())]
    return [message["data"] for message in messages if isinstance(message["data"], dict)]


# Září 2026 je CDT (UTC−5): čtvrtek 24. 9. 15:00 UTC = 10:00 CT (seance),
# sobota 26. 9. celý den zavřeno, neděle 27. 9. 22:00 UTC = otevření 17:00 CT
OPEN_THURSDAY = dt.datetime(2026, 9, 24, 15, 0, tzinfo=dt.UTC)
SATURDAY = dt.datetime(2026, 9, 26, 12, 0, tzinfo=dt.UTC)
SUNDAY_OPEN = dt.datetime(2026, 9, 27, 22, 0, tzinfo=dt.UTC)


async def test_vypadek_spojeni_strili_jen_na_hrane() -> None:
    """Status chodí ~1×/min; bez hrany by zvoneček zvonil pořád dokola."""
    hub = LiveHub()
    subscriber_id, queue = hub.register()
    hub.subscribe(subscriber_id, ["alerts"])
    engine = AlertEngine(hub)

    def observe(connection: str) -> bool:
        return engine.observe_connection(connection, now=OPEN_THURSDAY)

    assert observe("connected") is False
    assert observe("disconnected") is True  # hrana
    assert observe("disconnected") is False  # drží se, už nezvoní
    assert observe("connecting") is False
    assert observe("connected") is False  # návrat = natažení
    assert observe("disconnected") is True  # druhý výpadek zvoní znovu

    messages = _drain(queue)
    assert [m["kind"] for m in messages] == ["disconnect", "disconnect"]
    assert "disconnected" in str(messages[0]["message"])


async def test_vypnuty_prepinac_ibkr_na_serveru_vypadek_nehlasi_zapnuty_ano() -> None:
    """#1977: vypnutý přepínač „IBKR na serveru“ zastavil Gateway záměrně (služba Gateway,
    #1850), stroj jede přes tasty. Odpojené IBKR při otevřeném trhu není výpadek; hrana se
    nenatahuje, takže po zapnutí se výpadek ohlásí, dokud se Gateway nepřihlásí."""
    hub = LiveHub()
    subscriber_id, queue = hub.register()
    hub.subscribe(subscriber_id, ["alerts"])
    engine = AlertEngine(hub)

    assert engine.observe_connection("connected", now=OPEN_THURSDAY) is False
    for minute in range(3):
        fired = engine.observe_connection(
            "disconnected",
            ibkr_on_server=False,
            now=OPEN_THURSDAY + dt.timedelta(minutes=minute + 1),
        )
        assert fired is False
    assert _drain(queue) == []

    later = OPEN_THURSDAY + dt.timedelta(minutes=10)
    assert engine.observe_connection("disconnected", ibkr_on_server=True, now=later) is True
    assert engine.observe_connection("connecting", now=later + dt.timedelta(minutes=1)) is False
    assert [m["kind"] for m in _drain(queue)] == ["disconnect"]


async def test_vypadek_spojeni_pri_zavrenem_trhu_nezvoni_trvajici_po_otevreni_ano() -> None:
    """#1307: údržba IBKR o víkendu nebo denní odpojení kolem 00:00 UTC není
    výpadek sběru — žádná data nejsou. Trvá-li výpadek i po otevření v neděli
    17:00 CT, ohlásí ho první status po otevření (jednou, hranově)."""
    hub = LiveHub()
    subscriber_id, queue = hub.register()
    hub.subscribe(subscriber_id, ["alerts"])
    engine = AlertEngine(hub)

    assert engine.observe_connection("connected", now=SATURDAY) is False
    assert engine.observe_connection("disconnected", now=SATURDAY) is False
    assert engine.observe_connection("connecting", now=SATURDAY + dt.timedelta(hours=5)) is False
    assert _drain(queue) == []

    assert engine.observe_connection("disconnected", now=SUNDAY_OPEN) is True
    assert engine.observe_connection("disconnected", now=SUNDAY_OPEN + dt.timedelta(minutes=1)) is (
        False
    )
    assert [m["kind"] for m in _drain(queue)] == ["disconnect"]

    # Výpadek, který skončil ještě o víkendu, po otevření nezvoní
    quiet = AlertEngine(hub)
    assert quiet.observe_connection("disconnected", now=SATURDAY) is False
    assert quiet.observe_connection("connected", now=SATURDAY + dt.timedelta(hours=1)) is False
    assert quiet.observe_connection("connected", now=SUNDAY_OPEN) is False
    assert _drain(queue) == []


async def test_chybejici_stav_spojeni_neni_vypadek() -> None:
    """Engine posílá do /internal/status jen změněné klíče — None nesmí zvonit."""
    engine = AlertEngine(LiveHub())
    assert engine.observe_connection(None) is False
    assert engine.observe_connection(None) is False


async def test_disk_limit_strili_jen_na_hrane() -> None:
    hub = LiveHub()
    subscriber_id, queue = hub.register()
    hub.subscribe(subscriber_id, ["alerts"])
    engine = AlertEngine(hub)

    assert engine.observe_disk(1_000_000_000, 5_000_000_000) is False
    assert engine.observe_disk(5_000_000_000, 5_000_000_000) is True  # dotyk limitu = překročení
    assert engine.observe_disk(6_000_000_000, 5_000_000_000) is False  # už zvonilo
    assert engine.observe_disk(2_000_000_000, 5_000_000_000) is False  # uklidilo se
    assert engine.observe_disk(9_000_000_000, 5_000_000_000) is True  # a znovu

    messages = _drain(queue)
    assert [m["kind"] for m in messages] == ["disk_limit", "disk_limit"]
    assert "GB" in str(messages[0]["message"])


async def test_disk_bez_pouzitelnych_cisel_nezvoni() -> None:
    engine = AlertEngine(LiveHub())
    assert engine.observe_disk(None, 5_000_000_000) is False
    assert engine.observe_disk(1_000, None) is False
    assert engine.observe_disk("hodne", "malo") is False
    assert engine.observe_disk(1_000, 0) is False  # limit nenastaven


# ── Ruční přepojení (#950) ─────────────────────────────────────────


def test_reconnect_zapise_razitko_pro_zvoleny_zdroj(client: TestClient) -> None:
    response = client.post("/engine/reconnect", json={"target": "ibkr"})
    assert response.status_code == 200
    assert response.json()["targets"] == ["ibkr"]

    stored = client.get("/settings").json()["settings"]
    assert stored["reconnect_request_ibkr"] == response.json()["requested_at"]
    assert "reconnect_request_tasty" not in stored


def test_reconnect_both_zapise_oba(client: TestClient) -> None:
    response = client.post("/engine/reconnect", json={"target": "both"})
    assert sorted(response.json()["targets"]) == ["ibkr", "tasty"]
    stored = client.get("/settings").json()["settings"]
    assert stored["reconnect_request_ibkr"] == stored["reconnect_request_tasty"]


def test_reconnect_odmitne_neznamy_cil(client: TestClient) -> None:
    assert client.post("/engine/reconnect", json={"target": "teleport"}).status_code == 422


def test_kazde_vyzadani_da_nove_razitko(client: TestClient) -> None:
    """Engine reaguje na ZMĚNU hodnoty — dvě stejná razítka by druhý požadavek ztratila."""
    first = client.post("/engine/reconnect", json={"target": "tasty"}).json()["requested_at"]
    second = client.post("/engine/reconnect", json={"target": "tasty"}).json()["requested_at"]
    assert second > first


def test_reconnect_klice_nejdou_nastavit_primo(client: TestClient) -> None:
    """Razítko generuje server (#542 C4) — klient nesmí podvrhnout hodnotu."""
    blocked = client.put("/settings/reconnect_request_ibkr", json={"value": 1})
    assert blocked.status_code == 422
