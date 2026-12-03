import asyncio
import json

import httpx2 as httpx
import pytest
from pydantic import MISSING
from test_lifecycle import terminal
from test_mod_client import COMBAT, RUN

from sts2_harness.client import ClientFailureKind, ClientUnavailable, ModClient
from sts2_harness.client.models import (
    CombatState,
    DecisionOwner,
    RunState,
    StateCompleted,
    TerminalState,
)
from sts2_harness.context import CombatActInput, Context
from sts2_harness.context.models import RunActInput
from sts2_harness.deck import deck_context, deck_observation
from sts2_harness.prompts import PackagedPrompts


async def read_observation(payload: str) -> StateCompleted:
    async with ModClient(
        "http://mod.test",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200, content='{"status":"completed","observation":' + payload + "}"
            )
        ),
    ) as client:
        result = await client.state()
    assert isinstance(result, StateCompleted)
    return result


@pytest.mark.parametrize(("character", "slots"), [("IRONCLAD", 0), ("DEFECT", 3)])
def test_run_and_deck_receive_native_base_orb_slots(character: str, slots: int) -> None:
    payload = RUN.replace("CHARACTER.TEST", f"CHARACTER.{character}").replace(
        '"base_orb_slots":0', f'"base_orb_slots":{slots}'
    )

    async def read() -> None:
        result = await read_observation(payload)
        observation = result.observation
        assert isinstance(observation.state, RunState)
        assert observation.state.player.base_orb_slots == slots

        run = Context(DecisionOwner.RUN)
        run.append_task(RunActInput(), observation)
        assert (
            json.loads(run.model_input()[-1].text)["observation"]["player"]["base_orb_slots"]
            == slots
        )

        focused = deck_observation(observation, None)
        deck = deck_context(PackagedPrompts(), (), focused, minimal=False)
        deck.append_task(RunActInput(), focused)
        assert (
            json.loads(deck.model_input()[-1].text)["observation"]["player"]["base_orb_slots"]
            == slots
        )

    asyncio.run(read())


@pytest.mark.parametrize("value", [None, "null", "true", '"0"', "-1"])
def test_mod_rejects_missing_or_invalid_base_orb_slots(value: str | None) -> None:
    replacement = "" if value is None else f',"base_orb_slots":{value}'
    payload = RUN.replace(',"base_orb_slots":0', replacement)

    async def read() -> None:
        with pytest.raises(ClientUnavailable) as failure:
            await read_observation(payload)
        assert failure.value.reason is ClientFailureKind.PROTOCOL

    asyncio.run(read())


def test_zero_orb_capacity_is_visible_without_fabricating_base_slots() -> None:
    payload = COMBAT.replace(
        '"capacity":1,"slots":[{"name":"闪电",\n'
        '      "definition_id":"ORB.LIGHTNING","passive":0,"evoke":null}]',
        '"capacity":0,"slots":[]',
    )
    assert payload != COMBAT

    async def read() -> None:
        result = await read_observation(payload)
        assert isinstance(result.observation.state, CombatState)
        orbs = result.observation.state.orbs
        assert orbs is not MISSING
        assert orbs.capacity == 0
        assert orbs.slots == ()

        combat = Context(DecisionOwner.COMBAT)
        combat.append_task(CombatActInput(), result.observation)
        view = json.loads(combat.model_input()[-1].text)["observation"]
        assert view["orbs"] == {"capacity": 0, "filled": 0, "empty": 0}
        assert "base_orb_slots" not in view["player"]

        run = Context(DecisionOwner.RUN)
        run.append_task(RunActInput(), result.observation)
        view = json.loads(run.model_input()[-1].text)["observation"]
        assert "base_orb_slots" not in view["player"]

        ended = await read_observation(terminal(result.observation).to_json())
        assert isinstance(ended.observation.state, TerminalState)
        assert ended.observation.state.player.base_orb_slots is MISSING
        ended_run = Context(DecisionOwner.RUN)
        ended_run.append_task(RunActInput(), ended.observation)
        view = json.loads(ended_run.model_input()[-1].text)["observation"]
        assert "base_orb_slots" not in view["player"]

    asyncio.run(read())


def test_orbs_projection_reports_queue_facts_whether_full_or_partial() -> None:
    def with_orbs(orbs_json: str) -> str:
        updated = COMBAT.replace(
            '"capacity":1,"slots":[{"name":"闪电",\n'
            '      "definition_id":"ORB.LIGHTNING","passive":0,"evoke":null}]',
            orbs_json,
        )
        assert updated != COMBAT
        return updated

    partial_payload = with_orbs(
        '"capacity":3,"slots":[{"name":"Orb Alpha","definition_id":"ORB.SYNTH_A",'
        '"passive":3.0,"evoke":8}]'
    )
    full_payload = with_orbs(
        '"capacity":3,"slots":['
        '{"name":"Orb Beta","definition_id":"ORB.SYNTH_B","passive":7,"evoke":10},'
        '{"name":"Orb Beta (alt)","definition_id":"ORB.SYNTH_B","passive":7.0,"evoke":10},'
        '{"name":"Orb Gamma","definition_id":"ORB.SYNTH_C","passive":8,"evoke":16}'
        "]"
    )
    unknown_cap_payload = with_orbs(
        '"capacity":null,"slots":['
        '{"name":"Orb Beta","definition_id":"ORB.SYNTH_B","passive":0,"evoke":8},'
        '{"name":"Orb Unknown","passive":4,"evoke":9},'
        '{"name":"Orb Null","definition_id":"ORB.SYNTH_D","passive":null,"evoke":5}'
        "]"
    )
    overflow_payload = with_orbs(
        '"capacity":1,"slots":['
        '{"name":"Orb Alpha","definition_id":"ORB.SYNTH_A","passive":2,"evoke":4},'
        '{"name":"Orb Beta","definition_id":"ORB.SYNTH_B","passive":5,"evoke":7}'
        "]"
    )
    zero_cap_with_slot_payload = with_orbs(
        '"capacity":0,"slots":['
        '{"name":"Orb Alpha","definition_id":"ORB.SYNTH_A","passive":2,"evoke":4}'
        "]"
    )

    async def read() -> None:
        partial_obs = (await read_observation(partial_payload)).observation
        full_obs = (await read_observation(full_payload)).observation
        unknown_obs = (await read_observation(unknown_cap_payload)).observation
        overflow_obs = (await read_observation(overflow_payload)).observation
        zero_cap_obs = (await read_observation(zero_cap_with_slot_payload)).observation

        # Multi-turn single-Context diff: full -> partial -> compaction safety
        combat = Context(DecisionOwner.COMBAT)
        combat.append_task(CombatActInput(), full_obs)
        full_orbs = json.loads(combat.model_input()[-1].text)["observation"]["orbs"]
        assert full_orbs["capacity"] == 3
        assert full_orbs["filled"] == 3
        assert full_orbs["empty"] == 0
        assert full_orbs["next_channel_evicts"] == {
            "definition_id": "ORB.SYNTH_B",
            "evoke": 10,
            "name": "Orb Beta",
            "passive": 7,
        }
        assert full_orbs["slot_reduction_removes"] == {
            "definition_id": "ORB.SYNTH_C",
            "evoke": 16,
            "name": "Orb Gamma",
            "passive": 8,
        }
        # Same definition_id merges across localized names and integral float 7.0.
        assert full_orbs["passive_totals"] == [
            {"count": 2, "definition_id": "ORB.SYNTH_B", "name": "Orb Beta", "passive_sum": 14},
            {"count": 1, "definition_id": "ORB.SYNTH_C", "name": "Orb Gamma", "passive_sum": 8},
        ]

        combat.append_task(CombatActInput(), partial_obs)
        partial_orbs = json.loads(combat.model_input()[-1].text)["observation"]["orbs"]
        assert partial_orbs["capacity"] == 3
        assert partial_orbs["filled"] == 1
        assert partial_orbs["empty"] == 2
        assert "next_channel_evicts" not in partial_orbs
        assert "slot_reduction_removes" not in partial_orbs
        assert partial_orbs["passive_totals"] == [
            {"count": 1, "definition_id": "ORB.SYNTH_A", "name": "Orb Alpha", "passive_sum": 3}
        ]

        combat_unknown = Context(DecisionOwner.COMBAT)
        combat_unknown.append_task(CombatActInput(), unknown_obs)
        unknown_orbs = json.loads(combat_unknown.model_input()[-1].text)["observation"]["orbs"]
        assert unknown_orbs["filled"] == 3
        assert "empty" not in unknown_orbs
        assert "next_channel_evicts" not in unknown_orbs
        assert "slot_reduction_removes" not in unknown_orbs
        # Missing definition_id and passive=None are excluded from passive_totals; passive=0 stays.
        assert unknown_orbs["passive_totals"] == [
            {"count": 1, "definition_id": "ORB.SYNTH_B", "name": "Orb Beta", "passive_sum": 0}
        ]

        # Inconsistent capacity (filled > capacity or capacity=0 with orbs) omits single-orb
        # eviction/reduction predictions.
        for inconsistent_obs in (overflow_obs, zero_cap_obs):
            ctx = Context(DecisionOwner.COMBAT)
            ctx.append_task(CombatActInput(), inconsistent_obs)
            orbs = json.loads(ctx.model_input()[-1].text)["observation"]["orbs"]
            assert "next_channel_evicts" not in orbs
            assert "slot_reduction_removes" not in orbs

    asyncio.run(read())
