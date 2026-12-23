"""Offline tests against a stand-in that enforces Cookidoo's PATCH rules."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

import cookidoo_service
from cookidoo_service import CookidooService

ALLOWED_PAIRS = (
    {"prepTime", "totalTime"},
    {"image", "isImageOwnedByUser"},
    {"workStatus", "isImageOwnedByUser"},
)


class FakeResponse:
    def __init__(
        self, status: int, body: dict | None = None, retry_after: str | None = None
    ) -> None:
        self.status = status
        self._body = body or {}
        self.headers = {} if retry_after is None else {"Retry-After": retry_after}

    async def __aenter__(self) -> "FakeResponse":
        return self

    async def __aexit__(self, *_: Any) -> None:
        return None

    async def text(self) -> str:
        return json.dumps(self._body)

    async def json(self) -> dict:
        return self._body


CLIENT_ERROR = {"statusCode": 400, "code": "clientError"}


class FakeSession:
    """Accept a change only if its fields may be sent together."""

    def __init__(self, first_responses: list[FakeResponse] | None = None) -> None:
        self.first_responses = first_responses or []
        self.sent: list[dict] = []
        self.saved: dict[str, Any] = {}

    def post(self, url: str, **_: Any) -> FakeResponse:
        return FakeResponse(200, {"recipeId": "NEW"})

    def patch(self, url: str, *, json: dict, headers: dict) -> FakeResponse:
        self.sent.append(json)
        if self.first_responses:
            return self.first_responses.pop(0)
        if len(json) > 1 and set(json) not in ALLOWED_PAIRS:
            return FakeResponse(400, CLIENT_ERROR)
        self.saved.update(json)
        return FakeResponse(200)


@pytest.fixture
def sleeps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    slept: list[float] = []

    async def sleep(seconds: float) -> None:
        slept.append(seconds)

    monkeypatch.setattr(cookidoo_service.asyncio, "sleep", sleep)
    return slept


def service_with(session: FakeSession) -> CookidooService:
    service = CookidooService("person@example.com", "secret")
    service._session = session
    service._api_client = SimpleNamespace(
        _session=session,
        _api_headers={},
        localization=SimpleNamespace(
            url="https://example.test/foundation/en", language="en"
        ),
        remove_custom_recipe=AsyncMock(),
    )
    return service


def create(service: CookidooService) -> str:
    return asyncio.run(
        service.create_custom_recipe(
            "Soup",
            ["1 g salt"],
            ["Stir."],
            servings=3,
            prep_time=10,
            total_time=15,
            hints=["Hot", "Tasty"],
        )
    )


def test_new_recipe_is_saved_with_every_field(sleeps: list[float]) -> None:
    session = FakeSession()

    assert create(service_with(session)) == "NEW"
    assert session.saved == {
        "ingredients": [{"type": "INGREDIENT", "text": "1 g salt"}],
        "instructions": [{"type": "STEP", "text": "Stir."}],
        "tools": ["TM6"],
        "yield": {"value": 3, "unitText": "portion"},
        "prepTime": 600,
        "totalTime": 900,
        "hints": "Hot\nTasty",
    }
    assert sleeps == []


def test_failed_creation_removes_the_incomplete_recipe(
    sleeps: list[float],
) -> None:
    service = service_with(FakeSession([FakeResponse(200), FakeResponse(500)]))

    with pytest.raises(Exception, match="Status: 500"):
        create(service)
    service._api_client.remove_custom_recipe.assert_awaited_once_with("NEW")


def test_failed_cleanup_names_the_incomplete_recipe(sleeps: list[float]) -> None:
    service = service_with(FakeSession([FakeResponse(500)]))
    service._api_client.remove_custom_recipe.side_effect = RuntimeError("offline")

    with pytest.raises(Exception, match="Status: 500.*incomplete recipe NEW"):
        create(service)


def test_change_is_retried_until_a_new_recipe_is_ready(
    sleeps: list[float],
) -> None:
    session = FakeSession([FakeResponse(400, CLIENT_ERROR)] * 2)

    asyncio.run(
        service_with(session).update_custom_recipe_ingredients("ID", ["1 g salt"])
    )
    assert len(session.sent) == 3
    assert sleeps == [1, 2]


def test_lasting_refusal_is_reported(sleeps: list[float]) -> None:
    session = FakeSession([FakeResponse(400, CLIENT_ERROR)] * 10)

    with pytest.raises(Exception, match="clientError"):
        asyncio.run(service_with(session).update_custom_recipe_steps("ID", ["Stir."]))
    assert len(session.sent) == 4


def test_validation_error_is_not_retried(sleeps: list[float]) -> None:
    session = FakeSession([FakeResponse(400, {"code": "validationError"})])

    with pytest.raises(Exception, match="validationError"):
        asyncio.run(service_with(session).update_custom_recipe_steps("ID", ["Stir."]))
    assert len(session.sent) == 1


@pytest.mark.parametrize(
    ("responses", "expected_sleeps", "succeeds"),
    [
        ([FakeResponse(429, retry_after="45")], [46], True),
        ([FakeResponse(429, retry_after="45")] * 2, [46], False),
        ([FakeResponse(429, retry_after="600")], [], False),
        ([FakeResponse(429)], [], False),
    ],
)
def test_rate_limit_waits_once_for_a_bounded_time(
    sleeps: list[float],
    responses: list[FakeResponse],
    expected_sleeps: list[int],
    succeeds: bool,
) -> None:
    service = service_with(FakeSession(list(responses)))
    update = service.update_custom_recipe_steps("ID", ["Stir."])

    if succeeds:
        asyncio.run(update)
    else:
        with pytest.raises(Exception, match="Status: 429"):
            asyncio.run(update)
    assert sleeps == expected_sleeps
