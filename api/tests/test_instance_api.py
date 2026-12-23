"""Stav stroje v API: `/instance`, role, požadavky, nastavení stroje a jen pro čtení (#1848).

ADR-0063 body 2, 3, 6 a 12. Soubory stavu stroje čte a píše `gexlens_engine.instance`; tady
se ověřuje HTTP vrstva a middleware jen pro čtení v roli prohlížení.
"""

import datetime as dt
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import gexlens_api
from gexlens_api import restore
from gexlens_api.full_backup import EXCLUDED_DIRS
from gexlens_api.instance_routes import VIEWER_DETAIL, WRITE_METHODS, viewer_write_allowed
from gexlens_api.main import create_app
from gexlens_api.meta_repo import MetaRepository
from gexlens_api.ops import SNAPSHOT_ACTIVE_ONLY
from gexlens_engine.config import Settings
from gexlens_engine.instance import (
    overlay_machine_settings,
    read_machine_settings,
    write_service_version,
)

TOKEN = "test-token"
AUTH = {"X-GEXLens-Token": TOKEN}
PEER = "https://server.example"

#: Inventura všech zápisových endpointů API s rozhodnutím pro roli prohlížení (#1848).
#: `viewer` = projde i v prohlížení, `409` = v prohlížení odmítnut, `settings` = projde jen
#: s klíčem nastavení stroje. Nový zápisový endpoint bez zařazení test shodí.
WRITE_ENDPOINTS: dict[tuple[str, str], str] = {
    # deník, watchlist, alerty, playbook, anotace (crud.py)
    ("POST", "/watchlist"): "409",
    ("DELETE", "/watchlist/{item_id}"): "409",
    ("POST", "/alerts"): "409",
    ("PATCH", "/alerts/{alert_id}"): "409",
    ("DELETE", "/alerts/{alert_id}"): "409",
    ("POST", "/playbook"): "409",
    ("PATCH", "/playbook/{item_id}"): "409",
    ("POST", "/journal"): "409",
    ("PATCH", "/journal/{entry_id}"): "409",
    ("DELETE", "/journal/{entry_id}"): "409",
    ("POST", "/annotations"): "409",
    ("PUT", "/annotations/{annotation_id}"): "409",
    ("DELETE", "/annotations/{annotation_id}"): "409",
    # přepojení zdrojů: engine v prohlížení nesbírá
    ("POST", "/engine/reconnect"): "409",
    ("PUT", "/settings/{key}"): "settings",
    # ingest z enginu: stav publikuje i engine v prohlížení, kanály ne
    ("POST", "/internal/status"): "viewer",
    ("POST", "/internal/publish"): "409",
    # ad-hoc pohled žádá engine o sběr
    ("POST", "/adhoc/{symbol}"): "409",
    ("POST", "/setups/params"): "409",
    ("POST", "/setups/stage"): "409",
    ("PATCH", "/setups/{symbol}/{setup_id}/review"): "409",
    ("POST", "/paper/orders"): "409",
    ("DELETE", "/paper/orders/{order_id}"): "409",
    ("PATCH", "/paper/orders/{order_id}"): "409",
    ("POST", "/paper/kill"): "409",
    ("POST", "/paper/resume"): "409",
    ("POST", "/paper/events"): "409",
    ("POST", "/scenarios"): "409",
    ("PUT", "/scenarios/{scenario_id}/image"): "409",
    ("DELETE", "/scenarios/images"): "409",
    ("DELETE", "/scenarios/{scenario_id}"): "409",
    ("PATCH", "/news/sources/{source}"): "409",
    # volá Gemini a zapisuje cache vysvětlení
    ("POST", "/news/{event_id}/explain"): "409",
    ("POST", "/review/{event_id}"): "409",
    # lístek ke stažení úplné zálohy nic v datech nemění
    ("POST", "/backup/full/ticket"): "viewer",
    # stav stroje a požadavky z UI
    ("PUT", "/instance/role"): "viewer",
    ("POST", "/instance/requests"): "viewer",
    ("PUT", "/instance/requests/{kind}"): "viewer",
}


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        database_url=f"sqlite+pysqlite:///{tmp_path / 'meta.db'}",
    )


@pytest.fixture
def client(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("GEXLENS_API_TOKEN", TOKEN)
    return TestClient(create_app(settings))


def local(settings: Settings) -> Path:
    path = settings.data_dir / "local"
    path.mkdir(parents=True, exist_ok=True)
    return path


def write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def set_role(settings: Settings, role: str, epoch: int = 0) -> None:
    write_json(
        local(settings) / "instance.json",
        {"role": role, "epoch": epoch, "changed_at": "2026-12-02T12:00:00Z"},
    )


def viewer_with_peer(settings: Settings) -> None:
    set_role(settings, "viewer", epoch=1)
    write_json(local(settings) / "instance_settings.json", {"peer_url": PEER})


def concrete(path: str, key: str = "theme") -> str:
    """Cesta s doplněnými parametry; `/settings/{key}` dostane `key`."""
    if path == "/settings/{key}":
        return f"/settings/{key}"
    return re.sub(r"\{[^}]+\}", "1", path)


# ── inventura zápisových endpointů ──────────────────────────────────────────────────────


def test_inventura_zapisovych_endpointu_je_uplna(settings: Settings) -> None:
    """Každý zápisový endpoint má rozhodnutí; nový bez zařazení test shodí.

    Seznam je z OpenAPI schématu: FastAPI od 0.14x vkládá routery líně a `app.routes` je
    neukazuje. Endpoint skrytý ze schématu (`include_in_schema=False`) by inventura minula,
    proto ho API nesmí mít.
    """
    app = create_app(settings)
    found = {
        (method.upper(), path)
        for path, operations in app.openapi()["paths"].items()
        for method in operations
        if method.upper() in WRITE_METHODS
    }
    sources = Path(gexlens_api.__file__).parent.glob("*.py")
    assert not [src.name for src in sources if "include_in_schema" in src.read_text("utf-8")]

    assert found == set(WRITE_ENDPOINTS), (
        f"nezařazené: {sorted(found - set(WRITE_ENDPOINTS))}, "
        f"neexistující: {sorted(set(WRITE_ENDPOINTS) - found)}"
    )
    for (method, path), decision in WRITE_ENDPOINTS.items():
        if decision == "settings":
            assert viewer_write_allowed(method, concrete(path, "ibkr_host"))
            assert viewer_write_allowed(method, concrete(path, "peer_url"))
            assert not viewer_write_allowed(method, concrete(path, "theme"))
        else:
            assert viewer_write_allowed(method, concrete(path)) is (decision == "viewer"), path


def test_v_prohlizeni_kazdy_zapis_vrati_409_s_adresou_aktivniho(
    client: TestClient, settings: Settings
) -> None:
    viewer_with_peer(settings)

    for (method, path), decision in WRITE_ENDPOINTS.items():
        if decision == "viewer":
            continue
        response = client.request(method, concrete(path), json={}, headers=AUTH)
        assert response.status_code == 409, (method, path, response.text)
        assert response.json() == {
            "detail": VIEWER_DETAIL,
            "role": "viewer",
            "active_url": PEER,
        }


def test_v_prohlizeni_bez_adresy_druheho_stroje_je_active_url_null(
    client: TestClient, settings: Settings
) -> None:
    set_role(settings, "viewer")

    response = client.post("/watchlist", json={"symbol": "ES"})

    assert response.status_code == 409
    assert response.json()["active_url"] is None


def test_v_prohlizeni_cteni_a_ws_beze_zmeny(client: TestClient, settings: Settings) -> None:
    viewer_with_peer(settings)

    for path in ("/health", "/status", "/instance", "/settings", "/instruments", "/push/status"):
        assert client.get(path).status_code == 200, path
    with client.websocket_connect("/ws/live") as ws:
        ws.send_json({"action": "subscribe", "channels": ["status", "price.ES"]})
        ack = ws.receive_json()
    assert ack["type"] == "ack"
    assert ack["channels"] == ["price.ES", "status"]


def test_v_prohlizeni_projdou_vyjimky(client: TestClient, settings: Settings) -> None:
    viewer_with_peer(settings)

    status = client.post(
        "/internal/status", json={"engine": "viewer", "role": "viewer"}, headers=AUTH
    )
    machine = client.put("/settings/ibkr_host", json={"value": "ib-gateway"})
    request = client.post("/instance/requests", json={"kind": "update_pc"}, headers=AUTH)
    ticket = client.post("/backup/full/ticket", headers=AUTH)
    role = client.put("/instance/role", json={"role": "active"}, headers=AUTH)

    assert status.status_code == 200
    assert machine.status_code == 200
    assert request.status_code == 201
    assert ticket.status_code == 200
    assert role.json()["role"] == "active"
    # po aktivaci zápisy zase projdou (API vidí novou roli hned, ne až po cache)
    assert client.put("/settings/theme", json={"value": "dark"}).status_code == 200


def test_bez_souboru_je_role_aktivni_a_zapisy_jako_drive(
    client: TestClient, settings: Settings
) -> None:
    assert client.post("/watchlist", json={"symbol": "ES"}).status_code == 201
    assert client.put("/settings/theme", json={"value": "dark"}).status_code == 200
    instance = client.get("/instance").json()
    assert (instance["role"], instance["epoch"], instance["role_file"]) == ("active", 0, False)
    assert not (settings.data_dir / "local" / "instance.json").exists()


def test_poskozeny_stav_stroje_zapisy_odmitne(client: TestClient, settings: Settings) -> None:
    (local(settings) / "instance.json").write_text("{", encoding="utf-8")

    response = client.put("/settings/theme", json={"value": "dark"})

    assert response.status_code == 503
    assert "Stav stroje nejde přečíst" in response.json()["detail"]
    assert "instance.json" in client.get("/instance").json()["errors"]


# ── role a epocha ───────────────────────────────────────────────────────────────────────


def test_zmena_role_bez_tokenu_401(client: TestClient) -> None:
    assert client.put("/instance/role", json={"role": "viewer"}).status_code == 401
    bad = client.put("/instance/role", json={"role": "viewer"}, headers={"X-GEXLens-Token": "x"})
    assert bad.status_code == 401


def test_aktivace_zvedne_epochu_deaktivace_ne(client: TestClient, settings: Settings) -> None:
    set_role(settings, "viewer", epoch=2)

    activated = client.put(
        "/instance/role", json={"role": "active", "peer_epoch": 4}, headers=AUTH
    ).json()
    again = client.put("/instance/role", json={"role": "active"}, headers=AUTH).json()
    deactivated = client.put("/instance/role", json={"role": "viewer"}, headers=AUTH).json()

    assert (activated["role"], activated["epoch"], activated["changed"]) == ("active", 5, True)
    assert (again["epoch"], again["changed"]) == (5, False)
    assert (deactivated["role"], deactivated["epoch"], deactivated["changed"]) == (
        "viewer",
        5,
        True,
    )
    stored = json.loads((local(settings) / "instance.json").read_text(encoding="utf-8"))
    assert (stored["role"], stored["epoch"]) == ("viewer", 5)


def test_neplatna_role_422(client: TestClient) -> None:
    for body in ({"role": "standby"}, {"role": "active", "peer_epoch": -1}):
        assert client.put("/instance/role", json=body, headers=AUTH).status_code == 422


def test_status_a_ws_nesou_roli_a_epochu(client: TestClient, settings: Settings) -> None:
    assert (client.get("/status").json()["role"], client.get("/status").json()["epoch"]) == (
        "active",
        0,
    )
    with client.websocket_connect("/ws/live") as ws:
        ws.send_json({"action": "subscribe", "channels": ["status"]})
        ws.receive_json()  # ack
        client.put("/instance/role", json={"role": "viewer"}, headers=AUTH)
        pushed = ws.receive_json()["data"]
        client.post("/internal/status", json={"engine": "online"}, headers=AUTH)
        ingested = ws.receive_json()["data"]

    assert (pushed["role"], pushed["epoch"]) == ("viewer", 0)
    assert (ingested["role"], ingested["epoch"]) == ("viewer", 0)


def test_engine_v_prohlizeni_nahradi_cely_snimek_statusu(client: TestClient) -> None:
    """Sloučený snímek by v `/status` nechal čísla posledního aktivního běhu (#1847)."""
    client.post(
        "/internal/status",
        json={"engine": "online", "connection": "connected", "greeks_complete": 300},
        headers=AUTH,
    )
    client.post(
        "/internal/status",
        json={
            "engine": "viewer",
            "connection": None,
            "last_tick_ts": None,
            "role": "viewer",
            "epoch": 1,
            "last_written_minute": {"ES": "2026-12-02T15:29:00Z"},
            "stopped_at": "2026-12-02T15:29:40Z",
        },
        headers=AUTH,
    )

    status = client.get("/status").json()
    assert "greeks_complete" not in status
    assert status["engine"] == "viewer"
    assert status["connection"] is None
    assert client.get("/instance").json()["last_written_minute"] == {"ES": "2026-12-02T15:29:00Z"}


@pytest.mark.parametrize(
    ("machine", "ibkr_on_server"),
    [
        # PC: soubor stroje bez klíče nebo vůbec žádný = zapnuto, výpadek se hlásí dál
        (None, True),
        ({"peer_url": PEER}, True),
        ({"ibkr_on_server": True}, True),
        ({"ibkr_on_server": False}, False),
    ],
)
def test_vypadek_ibkr_pri_otevrenem_trhu_podle_prepinace(
    client: TestClient,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    machine: dict[str, object] | None,
    ibkr_on_server: bool,
) -> None:
    """#1977: vypnutý přepínač „IBKR na serveru“ = Gateway stojí záměrně, ne výpadek.

    `/status`, WS `status` a `GET /instance` nesou přepínač (stavová lišta „IBKR: vypnuto“,
    sekce Settings); hlídač výpadku ho čte z téhož snímku.
    """
    # Test zapojení, ne rozvrhu (vzor test_internal): trh otevřený bez ohledu na den běhu
    monkeypatch.setattr("gexlens_api.alerts.is_market_closed", lambda _now: False)
    if machine is not None:
        write_json(local(settings) / "instance_settings.json", machine)
    fired: list[dict[str, object]] = []
    client.app.state.live_hub.alert_listeners.append(fired.append)  # type: ignore[attr-defined]

    with client.websocket_connect("/ws/live") as ws:
        ws.send_json({"action": "subscribe", "channels": ["status"]})
        ws.receive_json()  # ack
        client.post(
            "/internal/status", json={"engine": "online", "connection": "connected"}, headers=AUTH
        )
        ws.receive_json()
        client.post("/internal/status", json={"connection": "disconnected"}, headers=AUTH)
        pushed = ws.receive_json()["data"]

    assert pushed["ibkr_on_server"] is ibkr_on_server
    assert client.get("/status").json()["ibkr_on_server"] is ibkr_on_server
    assert client.get("/instance").json()["ibkr_on_server"] is ibkr_on_server
    assert [alert["kind"] for alert in fired] == ([] if not ibkr_on_server else ["disconnect"])


def test_necitelny_soubor_stroje_vypadek_neskryje(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Přepínač se z poškozeného souboru nehádá (`None`): výpadek se hlásí jako dřív."""
    monkeypatch.setattr("gexlens_api.alerts.is_market_closed", lambda _now: False)
    (local(settings) / "instance_settings.json").write_text("{", encoding="utf-8")
    fired: list[dict[str, object]] = []
    client.app.state.live_hub.alert_listeners.append(fired.append)  # type: ignore[attr-defined]

    client.post("/internal/status", json={"connection": "disconnected"}, headers=AUTH)

    assert client.get("/status").json()["ibkr_on_server"] is None
    instance = client.get("/instance").json()
    assert instance["ibkr_on_server"] is None
    assert "instance_settings.json" in instance["errors"]
    assert [alert["kind"] for alert in fired] == ["disconnect"]


# ── požadavky z UI pro úlohy hostitele ──────────────────────────────────────────────────


def test_pozadavek_ceka_na_ulohu_hostitele(client: TestClient, settings: Settings) -> None:
    created = client.post("/instance/requests", json={"kind": "update_pc"}, headers=AUTH)
    repeated = client.post("/instance/requests", json={"kind": "update_pc"}, headers=AUTH)

    assert created.status_code == 201
    assert created.json()["state"] == "pending"
    assert repeated.status_code == 200  # čekající požadavek se neduplikuje
    assert repeated.json()["id"] == created.json()["id"]
    on_disk = json.loads(
        (local(settings) / "requests" / "update_pc.json").read_text(encoding="utf-8")
    )
    assert on_disk == created.json()

    request_id = created.json()["id"]
    running = client.put(
        "/instance/requests/update_pc", json={"id": request_id, "state": "running"}, headers=AUTH
    )
    done = client.put(
        "/instance/requests/update_pc",
        json={"id": request_id, "state": "done", "detail": "revize sha-abc"},
        headers=AUTH,
    )
    closed = client.put(
        "/instance/requests/update_pc", json={"id": request_id, "state": "failed"}, headers=AUTH
    )

    assert running.json()["state"] == "running"
    assert done.json()["detail"] == "revize sha-abc"
    assert closed.status_code == 409
    assert client.get("/instance").json()["last_request"]["state"] == "done"
    fresh = client.post("/instance/requests", json={"kind": "update_pc"}, headers=AUTH)
    assert fresh.status_code == 201
    assert fresh.json()["id"] != request_id


def test_snimek_ted_vysledek_s_id_snimku(client: TestClient, settings: Settings) -> None:
    # F19b #2067: služba snímku serveru zapíše running a pak done s id snímku v detail
    created = client.post("/instance/requests", json={"kind": "sync_snapshot"}, headers=AUTH)
    assert created.status_code == 201
    request_id = created.json()["id"]
    snapshot_id = "4f" * 32

    running = client.put(
        "/instance/requests/sync_snapshot",
        json={"id": request_id, "state": "running", "detail": "snímek běží"},
        headers=AUTH,
    )
    # druhý požadavek během snímku druhý snímek nezaloží: vrátí běžící
    repeated = client.post("/instance/requests", json={"kind": "sync_snapshot"}, headers=AUTH)
    done = client.put(
        "/instance/requests/sync_snapshot",
        json={"id": request_id, "state": "done", "detail": snapshot_id},
        headers=AUTH,
    )

    assert running.json()["state"] == "running"
    assert (repeated.status_code, repeated.json()["id"]) == (200, request_id)
    assert repeated.json()["state"] == "running"
    assert done.json()["detail"] == snapshot_id
    last = client.get("/instance").json()["last_request"]
    assert (last["kind"], last["state"], last["detail"]) == ("sync_snapshot", "done", snapshot_id)


def test_otevreny_snimek_opakovany_pozadavek_znovu_spusti_sluzbu(
    client: TestClient, settings: Settings
) -> None:
    # Službu snímku spouští jen zápis souboru (.path bez časovače): opakovaný POST otevřený
    # požadavek přepíše týmž obsahem, ať nedokončený požadavek nezůstane otevřený navždy
    created = client.post("/instance/requests", json={"kind": "sync_snapshot"}, headers=AUTH)
    client.post("/instance/requests", json={"kind": "ibkr_login"}, headers=AUTH)
    snapshot = local(settings) / "requests" / "sync_snapshot.json"
    login = local(settings) / "requests" / "ibkr_login.json"
    for path in (snapshot, login):
        os.utime(path, (0, 0))

    again = client.post("/instance/requests", json={"kind": "sync_snapshot"}, headers=AUTH)
    client.post("/instance/requests", json={"kind": "ibkr_login"}, headers=AUTH)

    assert (again.status_code, again.json()) == (200, created.json())
    assert json.loads(snapshot.read_text(encoding="utf-8")) == created.json()
    assert snapshot.stat().st_mtime > 0
    # ostatní druhy mají vlastní časovač nebo úlohu: soubor se nepřepisuje
    assert login.stat().st_mtime == 0


def test_snimek_ted_v_prohlizeni_odmitnut_a_nic_nezapise(
    client: TestClient, settings: Settings
) -> None:
    viewer_with_peer(settings)

    refused = client.post("/instance/requests", json={"kind": "sync_snapshot"}, headers=AUTH)
    other = client.post("/instance/requests", json={"kind": "update_pc"}, headers=AUTH)

    assert refused.status_code == 409
    assert refused.json()["detail"] == SNAPSHOT_ACTIVE_ONLY
    assert not (local(settings) / "requests" / "sync_snapshot.json").exists()
    # ostatní požadavky v prohlížení projdou dál (aktualizace PC běží právě na prohlížení)
    assert other.status_code == 201
    assert client.post("/instance/requests", json={"kind": "sync_snapshot"}).status_code == 401


def test_pozadavek_bez_tokenu_a_cizi_id(client: TestClient) -> None:
    assert client.post("/instance/requests", json={"kind": "update_pc"}).status_code == 401
    assert (
        client.post("/instance/requests", json={"kind": "reboot"}, headers=AUTH).status_code == 422
    )
    client.post("/instance/requests", json={"kind": "ibkr_login"}, headers=AUTH)
    stale = client.put(
        "/instance/requests/ibkr_login", json={"id": "jine", "state": "done"}, headers=AUTH
    )
    assert stale.status_code == 404


# ── GET /instance ───────────────────────────────────────────────────────────────────────


def test_instance_preposle_stav_sluzeb_hostitele(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEXLENS_BUILD_SHA", "a" * 40)
    viewer_with_peer(settings)
    write_json(local(settings) / "gateway_state.json", {"state": "stopped", "reason": "viewer"})
    write_service_version(
        settings.data_dir,
        "engine",
        environ={"GEXLENS_BUILD_SHA": "b" * 40},
        now=lambda: dt.datetime(2026, 12, 2, 12, tzinfo=dt.UTC),
    )
    (local(settings) / "idle.json").write_text("[1]", encoding="utf-8")

    instance = client.get("/instance").json()

    assert (instance["role"], instance["epoch"], instance["role_file"]) == ("viewer", 1, True)
    assert instance["changed_at"] == "2026-12-02T12:00:00Z"
    assert instance["peer_url"] == PEER
    assert instance["versions"]["api"]["build_sha"] == "a" * 40
    assert instance["versions"]["engine"] == {
        "build_sha": "b" * 40,
        "started_at": "2026-12-02T12:00:00Z",
    }
    # frontend hlásí revizi až od F10 #1807, ops od F7a #1804 (Rozhodnuto 2. 12., 1 A)
    assert instance["versions"]["frontend"] is None
    assert set(instance["versions"]) == {"engine", "api", "news-engine", "frontend", "ops"}
    assert instance["gateway_state"] == {"state": "stopped", "reason": "viewer"}
    assert instance["idle"] is None
    assert "idle.json" in instance["errors"]


# ── nastavení stroje (past #446/#992) ────────────────────────────────────────────────────


def test_migrace_z_pg_a_zapis_do_souboru_stroje(client: TestClient, settings: Settings) -> None:
    repository = MetaRepository(settings)
    repository.setting_put("ibkr_host", "host.docker.internal")
    repository.setting_put("ibkr_port", 7497)

    shown = client.get("/settings").json()["settings"]
    saved = client.put("/settings/ibkr_client_id", json={"value": 3}).json()

    assert shown["ibkr_host"] == "host.docker.internal"
    assert saved == {"key": "ibkr_client_id", "value": 3}
    machine = json.loads((local(settings) / "instance_settings.json").read_text(encoding="utf-8"))
    assert machine == {"ibkr_host": "host.docker.internal", "ibkr_port": 7497, "ibkr_client_id": 3}
    assert "ibkr_client_id" not in repository.settings_all()  # do PG už nejde


def test_neplatne_nastaveni_stroje_422_a_soubor_beze_zmeny(
    client: TestClient, settings: Settings
) -> None:
    client.put("/settings/ibkr_port", json={"value": 4003})
    before = (local(settings) / "instance_settings.json").read_bytes()

    for key, value in (("ibkr_port", 0), ("ibkr_port", "4003"), ("peer_url", "server")):
        response = client.put(f"/settings/{key}", json={"value": value})
        assert response.status_code == 422, (key, value)
        assert str(settings.data_dir) not in response.json()["detail"]  # bez cesty kontejneru

    assert (local(settings) / "instance_settings.json").read_bytes() == before


def test_nastaveni_stroje_po_obnove_z_jineho_stroje_zustanou(
    client: TestClient, settings: Settings
) -> None:
    """Obnova balíčku z jiného stroje přepíše PG celou, `data/local/` vynechá (#1800)."""
    repository = MetaRepository(settings)
    repository.setting_put("ibkr_host", "host.docker.internal")
    repository.setting_put("ibkr_port", 7497)
    client.get("/settings")  # migrace PC: soubor stroje vznikne z PG

    # obnova DB ze serveru: jeho adresa IBKR včetně klíče, který PC v Settings nemělo
    for key, value in (("ibkr_host", "ib-gateway"), ("ibkr_port", 4003), ("ibkr_client_id", 7)):
        repository.setting_put(key, value)
    assert restore._excluded("local/instance_settings.json")
    assert "local" in EXCLUDED_DIRS

    shown = client.get("/settings").json()["settings"]
    engine_view = overlay_machine_settings(
        repository.settings_all(), read_machine_settings(settings.data_dir)
    )

    for view in (shown, engine_view):
        assert view["ibkr_host"] == "host.docker.internal"
        assert view["ibkr_port"] == 7497
        assert "ibkr_client_id" not in view  # platí `.env` stroje, ne hodnota ze serveru


def test_neplatna_revize_sluzby_v_errors(client: TestClient, settings: Settings) -> None:
    (local(settings) / "versions").mkdir()
    (local(settings) / "versions" / "engine.json").write_text("{}", encoding="utf-8")

    instance = client.get("/instance").json()

    assert instance["versions"] is None
    assert "versions" in instance["errors"]
    assert instance["role"] == "active"  # ostatní pole platí dál


def test_start_api_preneese_adresu_ibkr_a_zapise_revizi(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Migrace běží při startu API (lifespan), ne až při prvním čtení Settings."""
    monkeypatch.setenv("GEXLENS_BUILD_SHA", "d" * 40)
    MetaRepository(settings).setting_put("ibkr_port", 4001)
    machine_file = settings.data_dir / "local" / "instance_settings.json"

    with TestClient(create_app(settings)):
        for _ in range(200):  # migrace jede ve vlákně na pozadí
            if machine_file.exists():
                break
            time.sleep(0.01)

    assert json.loads(machine_file.read_text(encoding="utf-8")) == {"ibkr_port": 4001}
    version = json.loads(
        (settings.data_dir / "local" / "versions" / "api.json").read_text(encoding="utf-8")
    )
    assert version["build_sha"] == "d" * 40


def test_soubezne_aktivace_nedaji_stejnou_epochu(client: TestClient, settings: Settings) -> None:
    """Zámek kolem zápisu role: každá skutečná aktivace má vlastní epochu (ADR-0063 bod 6)."""
    set_role(settings, "viewer", epoch=1)

    def toggle(role: str) -> dict[str, object]:
        response = client.put("/instance/role", json={"role": role}, headers=AUTH)
        assert response.status_code == 200, response.text
        result: dict[str, object] = response.json()
        return result

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(toggle, ["active", "viewer"] * 10))

    epochs = sorted(
        int(str(result["epoch"]))
        for result in results
        if result["role"] == "active" and result["changed"]
    )
    assert epochs == list(range(2, 2 + len(epochs)))  # bez dvojic a bez mezer
    stored = json.loads((local(settings) / "instance.json").read_text(encoding="utf-8"))
    assert stored["epoch"] == 1 + len(epochs)
