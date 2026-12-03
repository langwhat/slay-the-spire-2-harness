import asyncio
import json
from pathlib import Path

import httpx2 as httpx
import pytest
from pydantic import ValidationError
from test_mod_client import COMBAT, RUN

from sts2_harness.client import models as native
from sts2_harness_eval.cases import ReplaySpan, ReplayStep
from sts2_harness_eval.checkpoints import (
    CardKey,
    CheckpointClient,
    CheckpointUncertain,
    MapPointKey,
)
from sts2_harness_eval.laboratory import (
    LaboratoryCardAdd,
    LaboratoryCardMatch,
    LaboratoryClient,
    LaboratoryErrorCode,
    LaboratoryOutcome,
    LaboratoryPile,
    LaboratoryRecipe,
)
from sts2_harness_eval.native import (
    MutationUnsupported,
    assert_map_only_suffix,
    wait_ready_identity,
)
from sts2_harness_eval.verification import KeyedRefs, RefBinding

RECIPE = LaboratoryRecipe(
    deck=("CARD.BURNING_PACT", "CARD.SECOND_WIND", "CARD.SECOND_WIND"),
    relics=("RELIC.STRAWBERRY",),
    potions=(),
    encounter="ENCOUNTER.SOUL_FYSH_BOSS",
)


def test_construct_sends_the_recipe_once_and_decodes_both_native_observations() -> None:
    requests: list[httpx.Request] = []

    def mod(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.path == "/operator/eval/scenario"
        assert request.method == "POST"
        assert json.loads(request.content) == {
            "deck": ["CARD.BURNING_PACT", "CARD.SECOND_WIND", "CARD.SECOND_WIND"],
            "relics": ["RELIC.STRAWBERRY"],
            "potions": [],
            "encounter": "ENCOUNTER.SOUL_FYSH_BOSS",
        }
        return httpx.Response(
            200,
            content='{"status":"completed","error":null,"prepared_observation":'
            + RUN
            + ',"observation":'
            + COMBAT
            + "}",
        )

    async def scenario() -> None:
        async with LaboratoryClient("http://mod", transport=httpx.MockTransport(mod)) as client:
            reply = await client.construct(RECIPE)
        assert reply.status is LaboratoryOutcome.COMPLETED
        assert reply.error is None
        assert reply.prepared_observation == native.Observation.model_validate_json(RUN)
        assert reply.observation is not None
        assert reply.observation == native.Observation.model_validate_json(COMBAT)
        assert isinstance(reply.observation.state, native.CombatState)
        assert reply.observation.state.phase is native.Phase.COMBAT

    asyncio.run(scenario())


@pytest.mark.parametrize("cancel", (False, True))
def test_interrupted_construction_propagates_without_repeating(cancel: bool) -> None:
    requests = 0

    def mod(request: httpx.Request) -> httpx.Response:
        nonlocal requests
        requests += 1
        if cancel:
            raise asyncio.CancelledError
        raise httpx.ReadTimeout("Reply interrupted.", request=request)

    async def scenario() -> None:
        async with LaboratoryClient("http://mod", transport=httpx.MockTransport(mod)) as client:
            with pytest.raises(asyncio.CancelledError if cancel else httpx.ReadTimeout):
                await client.construct(RECIPE)

    asyncio.run(scenario())


def test_incremental_mutation_serializes_only_specified_fields() -> None:
    mutation = LaboratoryRecipe(
        add_cards=(LaboratoryCardAdd(id="CARD.GLACIER", upgrades=1),),
        remove_cards=(LaboratoryCardMatch(id="CARD.LIGHTNING_ROD", count=1),),
        upgrade_cards=(LaboratoryCardMatch(id="CARD.DEFRAGMENT", pile=LaboratoryPile.DECK),),
        add_relics=("RELIC.DATA_DISK",),
        remove_potions=("POTION.FIRE_POTION",),
        hp=45,
        gold=180,
        console_commands=("block 10",),
    )

    def mod(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/operator/eval/scenario"
        assert json.loads(request.content) == {
            "add_cards": [
                {
                    "id": "CARD.GLACIER",
                    "upgrades": 1,
                    "enchantment_id": None,
                    "enchantment_amount": 1,
                    "pile": "deck",
                }
            ],
            "remove_cards": [
                {"id": "CARD.LIGHTNING_ROD", "upgrades": None, "count": 1, "pile": "deck"}
            ],
            "upgrade_cards": [
                {"id": "CARD.DEFRAGMENT", "upgrades": None, "count": 1, "pile": "deck"}
            ],
            "add_relics": ["RELIC.DATA_DISK"],
            "remove_potions": ["POTION.FIRE_POTION"],
            "hp": 45,
            "gold": 180,
            "console_commands": ["block 10"],
        }
        return httpx.Response(
            200,
            content='{"status":"completed","error":null,"prepared_observation":'
            + RUN
            + ',"observation":'
            + RUN
            + "}",
        )

    async def scenario() -> None:
        async with LaboratoryClient("http://mod", transport=httpx.MockTransport(mod)) as client:
            reply = await client.construct(mutation)
        assert reply.status is LaboratoryOutcome.COMPLETED
        assert reply.observation == native.Observation.model_validate_json(RUN)

    asyncio.run(scenario())


def test_laboratory_recipe_validation_rules() -> None:
    # Empty recipe is rejected.
    with pytest.raises(ValidationError):
        LaboratoryRecipe()
    # Empty deck replacement is rejected.
    with pytest.raises(ValidationError):
        LaboratoryRecipe(deck=())
    # Deck replacement cannot combine with incremental deck card mutations.
    with pytest.raises(ValidationError):
        LaboratoryRecipe(
            deck=("CARD.STRIKE_DEFECT",),
            add_cards=(LaboratoryCardAdd(id="CARD.ZAP", pile=LaboratoryPile.DECK),),
        )
    # Deck replacement CAN combine with combat-pile card mutations.
    valid_mixed = LaboratoryRecipe(
        deck=("CARD.STRIKE_DEFECT",),
        add_cards=(LaboratoryCardAdd(id="CARD.ZAP", pile=LaboratoryPile.HAND),),
    )
    assert valid_mixed.deck == ("CARD.STRIKE_DEFECT",)
    # Duplicate relics or conflicting replacement + incremental ops are rejected.
    with pytest.raises(ValidationError):
        LaboratoryRecipe(relics=("RELIC.DATA_DISK", "RELIC.DATA_DISK"))
    with pytest.raises(ValidationError):
        LaboratoryRecipe(relics=("RELIC.DATA_DISK",), add_relics=("RELIC.CRACKED_CORE",))
    with pytest.raises(ValidationError):
        LaboratoryRecipe(add_relics=("RELIC.DATA_DISK", "RELIC.DATA_DISK"))
    with pytest.raises(ValidationError):
        LaboratoryRecipe(potions=(), add_potions=("POTION.FIRE_POTION",))
    with pytest.raises(ValidationError):
        LaboratoryRecipe(hp=40, heal_full=True)


def test_assert_map_only_suffix_accepts_map_interact_and_rejects_other_steps() -> None:
    obs = native.Observation.model_validate_json(RUN)
    map_step = ReplayStep(
        sequence=1,
        cursor=1,
        step=native.Interact(kind=native.StepKind.INTERACT, action="map:1:1"),
        boundary=native.InputReadiness.READY,
    )
    map_span = ReplaySpan(before=obs, steps=(map_step,), after=obs)
    map_binding = KeyedRefs(
        source_sequence=1,
        refs=(RefBinding(source_ref="map:1:1", native_key=MapPointKey(act=1, row=1, col=2)),),
    )
    assert_map_only_suffix((map_span,), (map_binding,))

    non_map_binding = KeyedRefs(
        source_sequence=1,
        refs=(
            RefBinding(
                source_ref="map:1:1",
                native_key=CardKey(combat_id=7, deck=None),
            ),
        ),
    )
    with pytest.raises(MutationUnsupported) as error:
        assert_map_only_suffix((map_span,), (non_map_binding,))
    assert error.value.cause.code is LaboratoryErrorCode.UNSUPPORTED

    end_turn_step = ReplayStep(
        sequence=2,
        cursor=2,
        step=native.EndTurn(kind=native.StepKind.END_TURN),
        boundary=native.InputReadiness.READY,
    )
    end_turn_span = ReplaySpan(before=obs, steps=(end_turn_step,), after=obs)
    with pytest.raises(MutationUnsupported):
        assert_map_only_suffix((end_turn_span,), (map_binding,))


def test_wait_ready_identity_enforces_location_and_sequence_freshness() -> None:
    obs1 = native.Observation.model_validate_json(COMBAT)
    obs2 = obs1.model_copy(
        update={
            "stamp": obs1.stamp.model_copy(
                update={"observation_sequence": obs1.stamp.observation_sequence + 1}
            )
        }
    )
    reads = [obs1, obs2]
    calls = 0

    def mod(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        assert request.url.path == "/operator/checkpoint/identity"
        current = reads[min(calls, len(reads) - 1)]
        calls += 1
        return httpx.Response(
            200,
            content=json.dumps(
                {
                    "status": "completed",
                    "observation": json.loads(current.to_json()),
                    "identities": {
                        "cards": [],
                        "creatures": [],
                        "map_travel": [],
                        "relics": [],
                    },
                }
            ),
        )

    async def scenario() -> None:
        async with CheckpointClient("http://mod", transport=httpx.MockTransport(mod)) as cp:
            settled = await wait_ready_identity(
                cp,
                expected_location=obs2.location,
                min_sequence=obs2.stamp.observation_sequence,
            )
        assert settled.observation.stamp.observation_sequence == obs2.stamp.observation_sequence
        assert calls == 2

    asyncio.run(scenario())


def test_laboratory_error_reply_decodes_cleanly() -> None:
    def mod(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "rejected",
                "error": {"code": "invalid_recipe", "message": "Unknown card id"},
                "prepared_observation": None,
                "observation": None,
            },
        )

    async def scenario() -> None:
        async with LaboratoryClient("http://mod", transport=httpx.MockTransport(mod)) as client:
            reply = await client.construct(LaboratoryRecipe(hp=30))
        assert reply.status is LaboratoryOutcome.REJECTED
        assert reply.error is not None
        assert reply.error.code is LaboratoryErrorCode.INVALID_RECIPE
        assert isinstance(CheckpointUncertain(reply.error.message), CheckpointUncertain)

    asyncio.run(scenario())


def test_native_restorer_warm_standby_prewarms_and_cleans_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sts2_harness.headless import StandardRunRecipe
    from sts2_harness_eval.cases import CaseStore
    from sts2_harness_eval.native import NativeLaunch, NativeRestorer

    class _FakeProcess:
        returncode: int | None = None

    class _FakeOwner:
        def __init__(self, idx: int) -> None:
            self.idx = idx
            self.process = _FakeProcess()
            self.closed = False

        async def aclose(self) -> None:
            self.closed = True

    created: list[_FakeOwner] = []

    async def fake_start(self: NativeRestorer, recipe: StandardRunRecipe) -> object:
        owner = _FakeOwner(len(created) + 1)
        created.append(owner)
        return owner

    monkeypatch.setattr(NativeRestorer, "_start_fresh_menu", fake_start)

    async def scenario() -> None:
        restorer = NativeRestorer(
            NativeLaunch(tmp_path, tmp_path, tmp_path),
            CaseStore(tmp_path),
            warm_standby=True,
        )
        recipe = StandardRunRecipe()
        async with restorer:
            async with restorer._fresh_menu_owner(recipe) as first:  # pyright: ignore[reportPrivateUsage]
                assert first is created[0]
                await asyncio.sleep(0)
                # Standby #2 already prewarmed while #1 is in use.
                assert len(created) == 2
            assert created[0].closed
            async with restorer._fresh_menu_owner(recipe) as second:  # pyright: ignore[reportPrivateUsage]
                assert second is created[1]
                await asyncio.sleep(0)
                assert len(created) == 3
            assert created[1].closed
        # Exiting restorer closes unused standby #3 cleanly.
        assert created[2].closed

    asyncio.run(scenario())
