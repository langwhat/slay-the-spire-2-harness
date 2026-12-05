"""Tests for end_turn_preview wire decoding, Combat-only projection, slimming, and diffing."""

import asyncio
import json

import httpx2 as httpx
import pytest
from pydantic import MISSING
from test_mod_client import COMBAT

from sts2_harness.client import ClientFailureKind, ClientUnavailable, ModClient
from sts2_harness.client.models import CombatState, DecisionOwner, EndTurnCertainty, StateCompleted
from sts2_harness.context import CombatActInput, Context, RunActInput
from sts2_harness.context.models import ForeignCombatState
from sts2_harness.context.view import visible_observation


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


def _sample_preview(
    *,
    certainty: str = "exact",
    incoming_attack_damage: int = 12,
    block_before_enemies: int = 5,
    hand_self_damage: int = 0,
    other_self_damage: int = 0,
    osty_hp_loss: int = 0,
    player_hp_loss: int = 7,
    player_hp_after: int = 58,
    retained_block: int = 0,
    lethal: bool | None = False,
    uncertain_factors: list[str] | None = None,
    next_turn_start_self_damage: int | None = None,
) -> dict[str, object]:
    row: dict[str, object] = {
        "certainty": certainty,
        "incoming_attack_damage": incoming_attack_damage,
        "block_before_enemies": block_before_enemies,
        "hand_self_damage": hand_self_damage,
        "other_self_damage": other_self_damage,
        "osty_hp_loss": osty_hp_loss,
        "player_hp_loss": player_hp_loss,
        "player_hp_after": player_hp_after,
        "retained_block": retained_block,
        "lethal": lethal,
        "uncertain_factors": uncertain_factors or [],
    }
    if next_turn_start_self_damage is not None:
        row["next_turn_start_self_damage"] = next_turn_start_self_damage
    return row


def test_combat_decodes_slims_diffs_and_clears_end_turn_preview() -> None:
    async def run() -> None:
        context = Context(DecisionOwner.COMBAT)
        payload = json.loads(COMBAT)
        payload["state"]["end_turn_preview"] = _sample_preview()

        observed = (await read_observation(json.dumps(payload))).observation
        assert isinstance(observed.state, CombatState)
        assert observed.state.end_turn_preview is not MISSING
        assert observed.state.end_turn_preview.certainty is EndTurnCertainty.EXACT
        assert observed.state.end_turn_preview.lethal is False

        context.append_task(CombatActInput(), observed)
        first = json.loads(context.model_input()[-1].text)["observation"]
        assert first["end_turn_preview"] == {
            "certainty": "exact",
            "incoming_attack_damage": 12,
            "block_before_enemies": 5,
            "player_hp_loss": 7,
            "player_hp_after": 58,
            "lethal": False,
        }

        # Unchanged preview on next observation is omitted by section-level diffing.
        payload["stamp"]["observation_sequence"] += 1
        payload["state"]["player"]["resources"]["energy"] = 2
        observed2 = (await read_observation(json.dumps(payload))).observation
        context.append_task(CombatActInput(), observed2)
        second = json.loads(context.model_input()[-1].text)["observation"]
        assert "end_turn_preview" not in second

        # Partial preview with nonzero optional fields and lethal=None omits lethal, keeps factors.
        payload["stamp"]["observation_sequence"] += 1
        payload["state"]["end_turn_preview"] = _sample_preview(
            certainty="partial",
            incoming_attack_damage=18,
            block_before_enemies=6,
            hand_self_damage=2,
            other_self_damage=3,
            osty_hp_loss=4,
            player_hp_loss=5,
            player_hp_after=53,
            retained_block=0,
            lethal=None,
            uncertain_factors=["hidden or unknown enemy intent"],
        )
        observed3 = (await read_observation(json.dumps(payload))).observation
        context.append_task(CombatActInput(), observed3)
        third = json.loads(context.model_input()[-1].text)["observation"]
        assert third["end_turn_preview"] == {
            "certainty": "partial",
            "incoming_attack_damage": 18,
            "block_before_enemies": 6,
            "hand_self_damage": 2,
            "other_self_damage": 3,
            "osty_hp_loss": 4,
            "player_hp_loss": 5,
            "player_hp_after": 53,
            "uncertain_factors": ["hidden or unknown enemy intent"],
        }

        # Partial lethal baseline keeps lethal=True, zero player_hp_after, and retained_block.
        payload["stamp"]["observation_sequence"] += 1
        payload["state"]["end_turn_preview"] = _sample_preview(
            certainty="partial",
            incoming_attack_damage=0,
            block_before_enemies=14,
            hand_self_damage=13,
            player_hp_loss=10,
            player_hp_after=0,
            retained_block=4,
            lethal=True,
            uncertain_factors=["Lightning Orb random-target end-of-turn damage"],
        )
        observed4 = (await read_observation(json.dumps(payload))).observation
        context.append_task(CombatActInput(), observed4)
        fourth = json.loads(context.model_input()[-1].text)["observation"]
        assert fourth["end_turn_preview"] == {
            "certainty": "partial",
            "incoming_attack_damage": 0,
            "block_before_enemies": 14,
            "hand_self_damage": 13,
            "player_hp_loss": 10,
            "player_hp_after": 0,
            "retained_block": 4,
            "lethal": True,
            "uncertain_factors": ["Lightning Orb random-target end-of-turn damage"],
        }

        # Absent end_turn_preview emits explicit null to clear the section.
        del payload["state"]["end_turn_preview"]
        payload["stamp"]["observation_sequence"] += 1
        observed5 = (await read_observation(json.dumps(payload))).observation
        assert isinstance(observed5.state, CombatState)
        assert observed5.state.end_turn_preview is MISSING
        context.append_task(CombatActInput(), observed5)
        fifth = json.loads(context.model_input()[-1].text)["observation"]
        assert fifth["end_turn_preview"] is None

    asyncio.run(run())


def test_end_turn_preview_is_isolated_from_run_and_foreign_combat_state() -> None:
    async def run() -> None:
        payload = json.loads(COMBAT)
        payload["state"]["end_turn_preview"] = _sample_preview()
        observed = (await read_observation(json.dumps(payload))).observation

        run_view = visible_observation(observed, DecisionOwner.RUN)
        assert isinstance(run_view.state, ForeignCombatState)
        assert not hasattr(run_view.state, "end_turn_preview")

        run_context = Context(DecisionOwner.RUN)
        run_context.append_task(RunActInput(), observed)
        delivered = json.loads(run_context.model_input()[-1].text)["observation"]
        assert "end_turn_preview" not in delivered

    asyncio.run(run())


def test_mod_rejects_invalid_end_turn_preview_certainty_or_negative_counts() -> None:
    async def read_bad(preview: dict[str, object]) -> None:
        payload = json.loads(COMBAT)
        payload["state"]["end_turn_preview"] = preview
        with pytest.raises(ClientUnavailable) as failure:
            await read_observation(json.dumps(payload))
        assert failure.value.reason is ClientFailureKind.PROTOCOL

    asyncio.run(read_bad(_sample_preview(certainty="guessed")))
    asyncio.run(read_bad(_sample_preview(player_hp_after=-1)))
    asyncio.run(read_bad(_sample_preview(uncertain_factors=[""])))
    asyncio.run(read_bad(_sample_preview(next_turn_start_self_damage=-1)))


def test_end_turn_preview_projects_nonzero_next_turn_start_self_damage_and_strips_zero() -> None:
    async def run() -> None:
        context = Context(DecisionOwner.COMBAT)
        payload = json.loads(COMBAT)
        payload["state"]["end_turn_preview"] = _sample_preview(next_turn_start_self_damage=2)

        observed = (await read_observation(json.dumps(payload))).observation
        assert isinstance(observed.state, CombatState)
        assert observed.state.end_turn_preview is not MISSING
        assert observed.state.end_turn_preview.next_turn_start_self_damage == 2

        context.append_task(CombatActInput(), observed)
        first = json.loads(context.model_input()[-1].text)["observation"]
        assert first["end_turn_preview"]["next_turn_start_self_damage"] == 2

        payload["stamp"]["observation_sequence"] += 1
        payload["state"]["end_turn_preview"] = _sample_preview(next_turn_start_self_damage=0)
        observed2 = (await read_observation(json.dumps(payload))).observation
        context.append_task(CombatActInput(), observed2)
        second = json.loads(context.model_input()[-1].text)["observation"]
        assert "next_turn_start_self_damage" not in second["end_turn_preview"]

    asyncio.run(run())
