"""OAuth2 sezení tastytrade (#613, #620, ADR-0025) — výhradně scope `read`.

Nikdy `/sessions` (přihlášení heslem je zakázané i pro vývoj), nikdy scope
`trade`. Access token platí 15 minut — správce ho obnovuje s předstihem
a refresh token s client secretem drží jen v paměti z env (S10). Tokeny se
NIKDY nesmí objevit v logu ani v repr — doloženo testem (precedens #553).
"""

import asyncio
import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

API_BASE = "https://api.tastytrade.com"
# Obnova s předstihem: token platí 900 s, obnovuje se po 12 minutách
_REFRESH_MARGIN_S = 180.0
#: Kód, kterým `/oauth/token` odmítá zrušený nebo deaktivovaný grant (#2103)
INVALID_GRANT = "invalid_grant"
# Strop délky polí chyby v logu a alertu — tělo cizí odpovědi neomezené nebereme
_ERROR_FIELD_MAX = 200


def redact(value: str) -> str:
    """Bezpečná reprezentace tajemství do logu: délka + zlomek, nikdy obsah."""
    if len(value) <= 8:
        return "***"
    return f"{value[:4]}…({len(value)} znaků)"


@dataclass
class TastyCredentials:
    """Přihlašovací údaje z env; repr nikdy neukazuje obsah (#620)."""

    client_secret: str
    refresh_token: str

    def __repr__(self) -> str:  # pragma: no cover - triviální
        return (
            f"TastyCredentials(client_secret={redact(self.client_secret)}, "
            f"refresh_token={redact(self.refresh_token)})"
        )


@dataclass(frozen=True)
class GrantError:
    """Neplatný grant (#2103): `/oauth/token` vrátil `400 invalid_grant`.

    Stav se sám nespraví — tasty větev stojí, dokud vlastník nevydá nový grant
    a nerestartuje engine. Přechodné chyby (5xx, síť) ho nevytvoří.
    """

    since: dt.datetime
    description: str


def oauth_error(response: httpx.Response) -> tuple[str | None, str | None]:
    """(kód, popis) z těla chybové odpovědi `/oauth/token`, jinak (None, None).

    tastytrade posílá `error_code` a `error_description`, RFC 6749 `error`. Tělo
    chyby tokeny nenese; přesto se čtou jen tahle pole, nikdy celé tělo.
    """
    try:
        payload = response.json()
    except ValueError:
        return None, None
    if not isinstance(payload, dict):
        return None, None
    code = payload.get("error_code", payload.get("error"))
    description = payload.get("error_description")
    return (
        None if code is None else str(code)[:_ERROR_FIELD_MAX],
        None if description is None else str(description)[:_ERROR_FIELD_MAX],
    )


class TastySession:
    """Držák access tokenu s automatickou obnovou (platnost 15 min).

    `access_token()` vrací platný token; obnovu serializuje zámek, aby
    souběžné požadavky neposlaly refresh dvakrát.
    """

    def __init__(
        self, credentials: TastyCredentials, *, http: httpx.AsyncClient | None = None
    ) -> None:
        self._credentials = credentials
        self._http = http or httpx.AsyncClient(base_url=API_BASE, timeout=15)
        self._token: str | None = None
        self._expires_at = dt.datetime.min.replace(tzinfo=dt.UTC)
        self._lock = asyncio.Lock()
        self._grant_error: GrantError | None = None

    @property
    def grant_error(self) -> GrantError | None:
        """Trvající neplatný grant (#2103), nebo None; čte ho hlídač z hlavní smyčky."""
        return self._grant_error

    async def access_token(self) -> str:
        async with self._lock:
            now = dt.datetime.now(dt.UTC)
            if self._token is not None and now < self._expires_at:
                return self._token
            response = await self._http.post(
                "/oauth/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": self._credentials.refresh_token,
                    "client_secret": self._credentials.client_secret,
                },
            )
            if response.is_error:
                self._note_refresh_error(response, now)
            response.raise_for_status()
            payload = response.json()
            self._grant_error = None
            self._token = str(payload["access_token"])
            lifetime = float(payload.get("expires_in", 900.0))
            self._expires_at = now + dt.timedelta(seconds=max(60.0, lifetime - _REFRESH_MARGIN_S))
            logger.info(
                "tasty OAuth token obnoven (platnost %.0f s, token %s)",
                lifetime,
                redact(self._token),
            )
            return self._token

    def _note_refresh_error(self, response: httpx.Response, now: dt.datetime) -> None:
        """Důvod odmítnutí obnovy do logu; `400 invalid_grant` drží jako stav (#2103).

        Dřív log nesl jen `400 Bad Request` s tracebackem volajícího a trvalé
        odmítnutí grantu se nedalo odlišit od přechodné chyby (24.–25. 12. 2026
        stálo tasty na PC 40 h). Neplatný grant se loguje jen při vzniku —
        volající ho dál zkouší každou minutu a traceback logují sami.
        """
        code, description = oauth_error(response)
        if response.status_code == httpx.codes.BAD_REQUEST and code == INVALID_GRANT:
            if self._grant_error is None:
                self._grant_error = GrantError(since=now, description=description or code)
                logger.error(
                    "tasty grant neplatný: HTTP 400 %s (%s) — sám se nespraví, "
                    "nutný nový grant a restart enginu (#620, #2103)",
                    code,
                    description or "bez popisu",
                )
            return
        logger.warning(
            "tasty OAuth obnova odmítnuta: HTTP %d %s (%s)",
            response.status_code,
            code or "bez kódu",
            description or "bez popisu",
        )

    async def get_json(self, path: str) -> dict[str, Any]:
        """GET s Bearer tokenem; vrací JSON obálku tastytrade API."""
        token = await self.access_token()
        response = await self._http.get(path, headers={"Authorization": f"Bearer {token}"})
        response.raise_for_status()
        return dict(response.json())

    async def quote_token(self) -> tuple[str, str]:
        """(dxlink_url, quote_token) z /api-quote-tokens — vstup pro stream."""
        payload = await self.get_json("/api-quote-tokens")
        data = payload["data"]
        return str(data["dxlink-url"]), str(data["token"])

    async def close(self) -> None:
        await self._http.aclose()
