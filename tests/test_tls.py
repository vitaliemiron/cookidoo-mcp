import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from cookidoo_service import CookidooService


def test_login_session_verifies_tls_certificates() -> None:
    localization = SimpleNamespace(
        country_code="ro",
        language="en",
        url="https://example.test/foundation/en",
    )

    async def run() -> None:
        service = CookidooService(
            "person@example.com",
            "secret",
            country="ro",
            language="en",
        )
        with (
            patch(
                "cookidoo_service.resolve_cookidoo_localization",
                new=AsyncMock(return_value=localization),
            ),
            patch("cookidoo_service.Cookidoo.login", new=AsyncMock()),
        ):
            await service.login()

        try:
            # True is aiohttp's default: full certificate verification.
            assert service._session.connector._ssl is True
        finally:
            await service.close()

    asyncio.run(run())
