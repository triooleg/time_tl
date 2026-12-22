"""Regression for the live 10-row Alerts Energy page boundary."""

import httpx
import pytest
from pydantic import SecretStr

from time_tl.infrastructure.power_outages.base import PowerFetchError
from time_tl.infrastructure.power_outages.budget_client import BudgetedEnergyApiClient


@pytest.mark.parametrize("fault", [None, "missing", "first", "index", "total", "short", "limit"])
async def test_all_pages_share_budget_and_never_return_a_partial_map(fault):
    calls = []

    class Budget:
        async def reserve(self, now):
            calls.append(now)

    def respond(request):
        index = int(request.url.params.get("page", 1))
        start = (index - 1) * 10
        rows = list(range(start, min(start + 10, 42)))
        headers = {
            "X-Pagination-Page": str(index),
            "X-Pagination-Page-Size": "10",
            "X-Pagination-Total": "42",
            "X-Pagination-Total-Pages": "5",
            "X-Pagination-Has-Next": str(index < 5).lower(),
        }
        if index == 1 and fault == "first":
            headers.clear()
        if index == 2:
            if fault == "missing":
                headers.clear()
            if fault == "index":
                headers["X-Pagination-Page"] = "1"
            if fault == "total":
                headers["X-Pagination-Total"] = "41"
            if fault == "short":
                rows.pop()
        return httpx.Response(200, headers=headers, json=rows)

    client = BudgetedEnergyApiClient(
        api_key=SecretStr("synthetic"), budget=Budget(), transport=httpx.MockTransport(respond)
    )
    path = "source-registry/areas/example/shutdowns"
    if fault:
        with pytest.raises(PowerFetchError):
            await client.collection(path, limit=12 if fault == "limit" else 64)
        assert len(calls) <= 2
    else:
        assert await client.collection(path, limit=64) == list(range(42))
        assert len(calls) == 5


async def test_empty_house_assignment_is_not_a_schedule():
    from time_tl.infrastructure.power_outages.alerts_energy_api import AlertsEnergyApiClient

    headers = {
        "X-Pagination-Page": "1",
        "X-Pagination-Page-Size": "10",
        "X-Pagination-Total": "0",
        "X-Pagination-Total-Pages": "0",
        "X-Pagination-Has-Next": "false",
    }
    client = AlertsEnergyApiClient(
        api_key=SecretStr("synthetic"),
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, headers=headers, json={"assignments": []})
        ),
    )
    result = await client.collection(
        "address-directory/streets/fixture/queues", limit=64, field="assignments"
    )
    assert result == {"assignments": []}
