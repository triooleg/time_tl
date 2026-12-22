"""An address lookup confirms only one selection. No raw address enters storage."""

from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest

from time_tl.domain.power_outages.models import PowerProvider, PowerSubscription
from time_tl.infrastructure.db.power_map_preferences import (
    PostgresPowerMapPreferences,
    binding_key,
    decode,
    is_address_verified,
    preference_key,
)


@pytest.fixture
def repo():
    user_id = uuid4()
    rows = {}
    session = MagicMock()
    session.__aenter__ = AsyncMock(return_value=session)
    session.begin.return_value = session
    session.scalar = AsyncMock(return_value=user_id)
    session.get = AsyncMock(side_effect=lambda cls, key, **kw: rows.get(key))
    session.add.side_effect = lambda row: rows.update({row.key: row})
    session.delete = AsyncMock(side_effect=lambda row: rows.pop(row.key))
    return PostgresPowerMapPreferences(Mock(return_value=session)), session, rows, str(user_id)


async def test_confirmation_roundtrip_preserves_only_the_same_selection(repo):
    prefs, session, rows, uid = repo
    first = await prefs.save(
        42, PowerProvider.DTEK, "1.1", expected_revision=None, address_verified=True
    )
    assert first.address_verified and not first.enabled
    assert await prefs.get(42) == first
    assert rows[binding_key(uid)].value == {
        "user": uid,
        "revision": 1,
        "provider": first.provider.value,
        "group": "1.1",
    }
    # A rollback reader still sees a valid v2 selection without the supplementary proof.
    raw = rows[preference_key(uid)].value
    assert raw["version"] == 2 and decode(raw, uid) == replace(first, address_verified=False)
    second = await prefs.save(42, PowerProvider.DTEK, "1.1", expected_revision=1, enabled=True)
    assert second.address_verified and await is_address_verified(session, second)
    assert not await is_address_verified(session, first)
    with pytest.raises(ValueError, match="configuration_changed"):
        await prefs.save(42, PowerProvider.DTEK, "2.1", expected_revision=1)
    assert await prefs.get(42) == second
    third = await prefs.save(42, PowerProvider.DTEK, "2.1", expected_revision=2)
    assert not third.address_verified and binding_key(uid) not in rows
    assert not (await prefs.get(42)).address_verified


@pytest.mark.parametrize(
    "field, value",
    [
        ("revision", True),
        ("revision", 1.0),
        ("revision", 2),
        ("user", str(uuid4())),
        ("provider", PowerProvider.CEK.value),
        ("group", "2.1"),
        ("street", "invalid"),
    ],
)
async def test_proof_mismatch_is_never_inherited(repo, field, value):
    prefs, session, rows, uid = repo
    first = await prefs.save(
        42, PowerProvider.DTEK, "1.1", expected_revision=None, address_verified=True
    )
    rows[binding_key(uid)].value[field] = value
    assert not await is_address_verified(session, first)
    assert not (await prefs.get(42)).address_verified
    result = await prefs.save(42, PowerProvider.DTEK, "1.1", expected_revision=1)
    assert not result.address_verified and binding_key(uid) not in rows


async def test_revoke_same_selection_and_reject_forged_claims(repo):
    prefs, _, rows, uid = repo
    with pytest.raises(ValueError):
        PowerSubscription(uid, PowerProvider.CEK, "1.1", address_verified=True)
    with pytest.raises(ValueError):
        await prefs.save(42, PowerProvider.DTEK, "1.1", expected_revision=None, address_verified=1)
    await prefs.save(42, PowerProvider.DTEK, "1.1", expected_revision=None, address_verified=True)
    result = await prefs.save(
        42, PowerProvider.DTEK, "1.1", expected_revision=1, address_verified=False
    )
    assert not result.address_verified and binding_key(uid) not in rows


async def test_extended_queue_requires_explicit_confirmation_and_verified_reader(repo):
    prefs, session, rows, uid = repo
    with pytest.raises(ValueError):
        await prefs.save(42, PowerProvider.DTEK, "18.1", expected_revision=None)
    first = await prefs.save(
        42, PowerProvider.DTEK, "18.1", expected_revision=None, address_verified=True
    )
    assert first.address_verified and await prefs.get(42) == first
    raw = rows[preference_key(uid)].value
    with pytest.raises(ValueError):
        decode(raw, uid)
    decoded = decode(raw, uid, allow_address_groups=True)
    assert not decoded.address_verified and await is_address_verified(session, decoded)
    rows.pop(binding_key(uid))
    assert not (await prefs.get(42)).address_verified
    with pytest.raises(ValueError):
        await prefs.save(42, PowerProvider.DTEK, "18.1", expected_revision=1, enabled=True)


@pytest.mark.parametrize(
    "provider, group",
    [
        (PowerProvider.DTEK, "6.2"),
        (PowerProvider.DTEK, "7.2"),
        (PowerProvider.DTEK, "19.1"),
        (PowerProvider.CEK, "7.1"),
    ],
)
def test_address_queues_restricted_to_current_operator_and_numbering(provider, group):
    with pytest.raises(ValueError):
        PowerSubscription(str(uuid4()), provider, group, address_verified=True)
