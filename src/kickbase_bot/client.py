"""Read-only client for the Kickbase API v4.

Endpoints follow the community documentation at https://github.com/kevinskyba/kickbase-api-doc.
The API is unofficial and can change without notice.

Phase 1 is deliberately read-only: there are no methods that bid, sell or change the lineup.
"""

import json
import logging
import os
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger(__name__)

BASE_URL = "https://api.kickbase.com"
USER_AGENT = "kickbase-bot/0.1 (personal, read-only)"

ResponseHook = Callable[[str, dict[str, Any] | None, Any], None]


class KickbaseError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class KickbaseClient:
    def __init__(
        self,
        email: str,
        password: str,
        token_path: Path,
        request_delay: float = 1.0,
        http: httpx.Client | None = None,
        on_response: ResponseHook | None = None,
        max_retries: int = 3,
    ):
        self._email = email
        self._password = password
        self._token_path = token_path
        self._delay = request_delay
        self._http = http or httpx.Client(base_url=BASE_URL, timeout=30.0)
        self._http.headers.update({"Accept": "application/json", "User-Agent": USER_AGENT})
        self._token: str | None = None
        self._token_expiry: datetime | None = None
        self._last_request = 0.0
        self._max_retries = max_retries
        self.on_response = on_response
        self.request_count = 0
        self._load_cached_token()

    # ---- auth -------------------------------------------------------------

    def _load_cached_token(self) -> None:
        try:
            cached = json.loads(self._token_path.read_text())
        except (OSError, ValueError):
            return
        expiry = _parse_time(cached.get("expires"))
        if cached.get("token") and expiry and expiry > datetime.now(UTC) + timedelta(minutes=10):
            self._token, self._token_expiry = cached["token"], expiry

    def _save_token(self) -> None:
        self._token_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "token": self._token,
            "expires": self._token_expiry.isoformat() if self._token_expiry else None,
        }
        fd = os.open(self._token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(payload, f)

    def login(self) -> dict[str, Any]:
        self._throttle()
        resp = self._http.post(
            "/v4/user/login",
            json={"em": self._email, "pass": self._password, "loy": False, "rep": {}},
        )
        self.request_count += 1
        if resp.status_code != 200:
            raise KickbaseError(f"Login failed with HTTP {resp.status_code}", resp.status_code)
        data = resp.json()
        self._token = data["tkn"]
        # Fall back to a short lifetime if the expiry is missing or unreadable.
        self._token_expiry = _parse_time(data.get("tknex")) or datetime.now(UTC) + timedelta(hours=1)
        self._save_token()
        log.info("Logged in; token valid until %s", self._token_expiry.isoformat())
        return data

    def _auth_headers(self) -> dict[str, str]:
        if not self._token or (self._token_expiry and self._token_expiry <= datetime.now(UTC)):
            self.login()
        return {"Authorization": f"Bearer {self._token}"}

    # ---- transport --------------------------------------------------------

    def _throttle(self) -> None:
        wait = self._last_request + self._delay - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last_request = time.monotonic()

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        relogged = False
        attempt = 0
        while True:
            headers = self._auth_headers()
            self._throttle()
            try:
                resp = self._http.get(path, params=params, headers=headers)
            except httpx.TransportError as exc:
                attempt += 1
                if attempt > self._max_retries:
                    raise KickbaseError(f"Network error for {path}: {exc}") from exc
                time.sleep(2**attempt)
                continue
            self.request_count += 1
            if resp.status_code == 401 and not relogged:
                relogged = True
                self._token = None
                continue
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < self._max_retries:
                attempt += 1
                backoff = float(resp.headers.get("Retry-After") or 2 ** (attempt + 1))
                log.warning("HTTP %s for %s, retrying in %.0fs", resp.status_code, path, backoff)
                time.sleep(backoff)
                continue
            if resp.status_code != 200:
                raise KickbaseError(f"HTTP {resp.status_code} for GET {path}", resp.status_code)
            body = resp.json()
            if self.on_response:
                self.on_response(path, params, body)
            return body

    # ---- endpoints (all GET) ----------------------------------------------

    def leagues(self) -> Any:
        return self.get("/v4/leagues/selection")

    def league_me(self, league_id: str) -> Any:
        return self.get(f"/v4/leagues/{league_id}/me")

    def budget(self, league_id: str) -> Any:
        return self.get(f"/v4/leagues/{league_id}/me/budget")

    def market(self, league_id: str) -> Any:
        return self.get(f"/v4/leagues/{league_id}/market")

    def ranking(self, league_id: str, day: int | None = None) -> Any:
        return self.get(f"/v4/leagues/{league_id}/ranking", {"dayNumber": day} if day else None)

    def my_squad(self, league_id: str) -> Any:
        return self.get(f"/v4/leagues/{league_id}/squad")

    def manager_squad(self, league_id: str, manager_id: str) -> Any:
        return self.get(f"/v4/leagues/{league_id}/managers/{manager_id}/squad")

    def manager_transfers(self, league_id: str, manager_id: str, start: int = 0) -> Any:
        return self.get(f"/v4/leagues/{league_id}/managers/{manager_id}/transfer", {"start": start})

    def activities(self, league_id: str, start: int = 0, max_items: int = 50) -> Any:
        return self.get(f"/v4/leagues/{league_id}/activitiesFeed", {"start": start, "max": max_items})

    def player(self, league_id: str, player_id: str) -> Any:
        return self.get(f"/v4/leagues/{league_id}/players/{player_id}")

    def player_performance(self, league_id: str, player_id: str) -> Any:
        return self.get(f"/v4/leagues/{league_id}/players/{player_id}/performance")

    def player_market_value(self, league_id: str, player_id: str, timeframe: int = 365) -> Any:
        return self.get(f"/v4/leagues/{league_id}/players/{player_id}/marketValue/{timeframe}")

    def team_profile(self, league_id: str, team_id: str) -> Any:
        # The trailing slash is how the community docs list this endpoint.
        return self.get(f"/v4/leagues/{league_id}/teams/{team_id}/teamprofile/")

    def competition_table(self, competition_id: str) -> Any:
        return self.get(f"/v4/competitions/{competition_id}/table")

    def matchdays(self, competition_id: str) -> Any:
        return self.get(f"/v4/competitions/{competition_id}/matchdays")

    def player_center(self, competition_id: str, player_id: str, day: int, league_id: str) -> Any:
        return self.get(
            f"/v4/competitions/{competition_id}/playercenter/{player_id}",
            {"dayNumber": day, "leagueId": league_id},
        )

    def event_types(self) -> Any:
        return self.get("/v4/live/eventtypes")


def _parse_time(value: Any) -> datetime | None:
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
