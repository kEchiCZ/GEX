"""Neplatný grant tastytrade (#2103): stav v sezení, log bez tokenů a hlídač s alertem."""

import datetime as dt
import logging
from collections.abc import Callable

import httpx
import pytest

from gexlens_engine.compute.marketclock import is_market_closed
from gexlens_engine.tasty.grant_watch import GrantWatch, grant_alert_message
from gexlens_engine.tasty.session import (
    API_BASE,
    GrantError,
    TastyCredentials,
    TastySession,
    oauth_error,
)

SECRET = "super-tajny-client-secret-1234567890"
REFRESH = "super-tajny-refresh-token-0987654321"
DEACTIVATED = {"error_code": "invalid_grant", "error_description": "Grant deactivated"}
T0 = dt.datetime(2027, 1, 3, 6, 0, tzinfo=dt.UTC)  # neděle ráno, trh zavřený


def _session(handler: Callable[[httpx.Request], httpx.Response]) -> TastySession:
    http = httpx.AsyncClient(base_url=API_BASE, transport=httpx.MockTransport(handler))
    return TastySession(TastyCredentials(client_secret=SECRET, refresh_token=REFRESH), http=http)


async def test_invalid_grant_drzi_stav_a_loguje_jen_pri_vzniku(
    caplog: pytest.LogCaptureFixture,
) -> None:
    session = _session(lambda request: httpx.Response(400, json=DEACTIVATED))
    with caplog.at_level(logging.INFO):
        with pytest.raises(httpx.HTTPStatusError):
            await session.access_token()
        first = session.grant_error
        with pytest.raises(httpx.HTTPStatusError):
            await session.access_token()

    assert first is not None
    assert first.description == "Grant deactivated"
    assert session.grant_error is first  # vznik se nepřepisuje, `since` drží
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "invalid_grant" in errors[0].getMessage()
    assert "Grant deactivated" in errors[0].getMessage()
    assert SECRET not in caplog.text
    assert REFRESH not in caplog.text


async def test_platna_obnova_stav_nuluje() -> None:
    responses = iter(
        [
            httpx.Response(400, json=DEACTIVATED),
            httpx.Response(
                200, json={"access_token": "novy-access-token-123456", "expires_in": 900}
            ),
        ]
    )
    session = _session(lambda request: next(responses))
    with pytest.raises(httpx.HTTPStatusError):
        await session.access_token()
    assert session.grant_error is not None

    assert await session.access_token() == "novy-access-token-123456"
    assert session.grant_error is None


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (500, {"error_code": "server_error"}),  # přechodná chyba serveru
        (400, {"error_code": "invalid_request", "error_description": "x"}),
        (401, DEACTIVATED),  # neplatnost grantu je jen 400 + invalid_grant
    ],
)
async def test_jine_chyby_stav_nevytvori_jen_warning(
    caplog: pytest.LogCaptureFixture, status: int, body: dict[str, str]
) -> None:
    session = _session(lambda request: httpx.Response(status, json=body))
    with caplog.at_level(logging.INFO), pytest.raises(httpx.HTTPStatusError):
        await session.access_token()
    assert session.grant_error is None
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [
        f"tasty OAuth obnova odmítnuta: HTTP {status} {body['error_code']} "
        f"({body.get('error_description', 'bez popisu')})"
    ]


def test_oauth_error_cte_jen_pole_chyby() -> None:
    request = httpx.Request("POST", f"{API_BASE}/oauth/token")
    assert oauth_error(httpx.Response(400, json=DEACTIVATED, request=request)) == (
        "invalid_grant",
        "Grant deactivated",
    )
    assert oauth_error(httpx.Response(400, json={"error": "invalid_grant"}, request=request)) == (
        "invalid_grant",
        None,
    )
    assert oauth_error(httpx.Response(502, text="<html>Bad Gateway</html>", request=request)) == (
        None,
        None,
    )
    assert oauth_error(httpx.Response(400, json=["x"], request=request)) == (None, None)
    long = oauth_error(httpx.Response(400, json={"error_description": "x" * 999}, request=request))
    assert long[1] is not None and len(long[1]) == 200


def test_hlidac_hlasi_pri_vzniku_a_pak_jednou_denne() -> None:
    watch = GrantWatch(cumdelta_prints=True)
    error = GrantError(since=T0, description="Grant deactivated")

    first = watch.check(T0, error)
    assert first is not None
    assert first.startswith("Grant tastytrade je neplatný (invalid_grant: Grant deactivated)")
    assert "CumΔ z tisků" in first
    for minutes in (1, 60, 23 * 60 + 59):
        assert watch.check(T0 + dt.timedelta(minutes=minutes), error) is None
    reminder = watch.check(T0 + dt.timedelta(days=1), error)
    assert reminder is not None
    assert reminder.startswith("Grant tastytrade je neplatný už 24 h")
    assert watch.check(T0 + dt.timedelta(days=1, minutes=1), error) is None


def test_hlidac_po_platne_obnove_hlasi_novy_vznik_hned() -> None:
    watch = GrantWatch(cumdelta_prints=False)
    error = GrantError(since=T0, description="Grant deactivated")
    assert watch.check(T0, error) is not None
    assert watch.check(T0 + dt.timedelta(minutes=1), None) is None
    later = T0 + dt.timedelta(minutes=2)
    assert watch.check(later, GrantError(since=later, description="Grant revoked")) is not None


@pytest.mark.parametrize(
    ("moment", "closed"),
    [
        (dt.datetime(2027, 1, 2, 12, 0, tzinfo=dt.UTC), True),  # sobota
        (dt.datetime(2027, 1, 5, 22, 30, tzinfo=dt.UTC), True),  # denní pauza 16:30 CT
        (dt.datetime(2027, 1, 3, 23, 0, tzinfo=dt.UTC), False),  # nedělní otevření 17:00 CT
    ],
)
def test_hlidac_hlasi_i_pri_zavrenem_trhu(moment: dt.datetime, closed: bool) -> None:
    """Rozhodnutí 2 A (#2103): výslovné odmítnutí grantu, ne ticho — bez brány trhu."""
    assert is_market_closed(moment) is closed
    watch = GrantWatch(cumdelta_prints=True)
    assert watch.check(moment, GrantError(since=moment, description="Grant deactivated"))


def test_otevreni_trhu_neopakuje_alert_ze_zavreneho_trhu() -> None:
    """Grant neplatný v neděli ráno se ohlásí hned; otevření v 17:00 CT ho znovu nehlásí."""
    watch = GrantWatch(cumdelta_prints=True)
    error = GrantError(since=T0, description="Grant deactivated")
    assert watch.check(T0, error) is not None
    sunday_open = dt.datetime(2027, 1, 3, 23, 0, tzinfo=dt.UTC)
    assert not is_market_closed(sunday_open)
    assert watch.check(sunday_open, error) is None


def test_text_bez_cumdelta_pod_midpointem() -> None:
    error = GrantError(since=T0, description="Grant deactivated")
    message = grant_alert_message(error, T0 + dt.timedelta(hours=40), cumdelta_prints=False)
    assert message.startswith("Grant tastytrade je neplatný už 40 h")
    assert "CumΔ" not in message
