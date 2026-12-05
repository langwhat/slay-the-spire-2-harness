import asyncio
import json
from pathlib import Path

import httpx2 as httpx
import pytest
from pydantic import MISSING
from test_deck_choice import RewardGame
from test_mod_client import CARD, COMBAT, RUN
from test_responses import configuration

from sts2_harness.client import ModClient
from sts2_harness.client import models as native
from sts2_harness.entry_materials import entry_materials
from sts2_harness.execution import Execution
from sts2_harness.game import LiveGame
from sts2_harness.journal import Manifest, SessionMaterials
from sts2_harness.knowledge import MaterialRole, SkillRead, SkillSummary, SubjectId
from sts2_harness.live_session import live_session
from sts2_harness.llm.client import Llm
from sts2_harness.material_text import MaterialUnavailable
from sts2_harness.materials import DocumentSource, FileDocuments
from sts2_harness.note_values import NotesState


class ObjectDocuments(FileDocuments):
    async def list(self, role: native.DecisionOwner) -> tuple[SkillSummary, ...]:
        return ()


def test_combat_guidance_uses_current_public_objects_without_skill_navigation(
    tmp_path: Path,
) -> None:
    value = json.loads(COMBAT)
    value["encounter"] = {"name": "Encounter", "definition_id": "ENCOUNTER.TEST"}
    state = value["state"]
    for pile in ("hand", "draw", "discard", "exhaust", "other"):
        state["piles"][pile] = [pile]
        value["objects"][pile] = dict(json.loads(CARD), definition_id=f"CARD.{pile.upper()}")
    value["objects"]["candidate"] = dict(json.loads(CARD), definition_id="CARD.CANDIDATE")
    value["objects"]["unreferenced"] = dict(json.loads(CARD), definition_id="CARD.HIDDEN")
    value["objects"]["option"] = {"kind": "option", "name": "Skip"}
    value["objects"]["relic"] = {
        "kind": "relic",
        "name": "Relic",
        "definition_id": "RELIC.TEST",
        "is_used_up": True,
    }
    value["objects"]["potion"] = {
        "kind": "potion",
        "name": "Potion",
        "definition_id": "POTION.TEST",
        "usable": True,
        "needs_target": False,
        "target_type": None,
        "usage": None,
    }
    state["relics"] = ["relic"]
    state["potions"] = ["potion"]
    state["selection"]["candidates"] = ["candidate", "hand", "option"]
    state["enemies"][0]["powers"] = [{"name": "Enemy power", "definition_id": "POWER.ENEMY"}]
    state["inactive_enemies"] = [dict(state["enemies"][0], definition_id="ENEMY.INACTIVE")]
    state["allies"] = [
        {
            "ref": "ally",
            "name": "Ally",
            "hp": 1,
            "max_hp": 1,
            "block": 0,
            "alive": True,
            "powers": [{"name": "Ally power", "definition_id": "POWER.ALLY"}],
        }
    ]
    state["orbs"]["slots"].append({"name": "Unknown orb", "passive": None, "evoke": None})
    observation = native.Observation.model_validate_json(json.dumps(value))
    expected = (
        "CARD.HAND",
        "CARD.DRAW",
        "CARD.DISCARD",
        "CARD.EXHAUST",
        "CARD.OTHER",
        "CARD.CANDIDATE",
        "RELIC.TEST",
        "POTION.TEST",
        "ENCOUNTER.TEST",
        "ENEMY.ONE",
        "ENEMY.INACTIVE",
        "POWER.STRENGTH",
        "POWER.ENEMY",
        "POWER.ALLY",
        "ORB.LIGHTNING",
    )
    identities = (*expected, "CARD.HIDDEN", "CARD.ONE", "ENCOUNTER.BOSS")
    sources: list[DocumentSource] = []
    for identity in identities:
        path = tmp_path / identity
        path.write_text(f"Rules for {identity}.", encoding="utf-8")
        sources.append(
            DocumentSource(
                identity,
                identity,
                "Rules",
                path,
                subjects=(
                    SubjectId(category=identity.split(".")[0].lower(), definition_id=identity),
                ),
            )
        )

    run_only = tmp_path / "run-only.txt"
    run_only.write_text("Non-combat mechanics.")
    sources.append(
        DocumentSource(
            "run-only",
            "Run rules",
            "Non-combat rules",
            run_only,
            subjects=(SubjectId(category="encounter", definition_id="ENCOUNTER.TEST"),),
            auto_roles=(MaterialRole.RUN,),
        )
    )

    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Combat guidance must use the current publication.")

    async def scenario() -> None:
        async with ModClient("http://mod", transport=httpx.MockTransport(unexpected)) as client:
            execution = Execution(
                LiveGame(client, namespace="test", game_instance_id="game", run_id="run"),
                game_instance_id="game",
                run_id="run",
            )
            documents = ObjectDocuments(tuple(sources))
            found = await entry_materials(
                execution, documents, MaterialRole.COMBAT, observation, ()
            )
            assert tuple(document.id for document in found) == expected
            value["state"]["progress"].update(room_type="boss", bosses_left=2)
            value["map"]["bosses"].insert(0, value["encounter"])
            first_boss = native.Observation.model_validate_json(json.dumps(value))
            boss_guidance = await entry_materials(
                execution, documents, MaterialRole.COMBAT, first_boss, ()
            )
            assert {document.id for document in boss_guidance} == {*expected, "ENCOUNTER.BOSS"}
            assert (await documents.read(SkillRead("run-only"))).text.body == run_only.read_text()
            assert "run-only" in {
                document.id
                for document in await documents.lookup(
                    (SubjectId(category="encounter", definition_id="ENCOUNTER.TEST"),)
                )
            }
            run = native.Observation.model_validate_json(RUN).model_copy(
                update={"map": observation.map}
            )
            assert tuple(
                document.id
                for document in await entry_materials(
                    execution, documents, MaterialRole.RUN, run, ()
                )
            ) == ("ENCOUNTER.BOSS",)
            incomplete = observation.model_copy(
                update={
                    "objects": {
                        key: entry for key, entry in observation.objects.items() if key != "hand"
                    }
                }
            )
            with pytest.raises(MaterialUnavailable, match="Current object 'hand' is unavailable"):
                await entry_materials(execution, documents, MaterialRole.COMBAT, incomplete, ())

    asyncio.run(scenario())


def test_documents_default_to_every_role_and_honor_explicit_audiences(tmp_path: Path) -> None:
    path = tmp_path / "rules.md"
    path.write_text("Current card rules.")
    subject = SubjectId(category="card", definition_id="CARD.ONE")
    documents = ObjectDocuments(
        (
            DocumentSource("default", "Default", "Rules", path, subjects=(subject,)),
            DocumentSource(
                "run-only",
                "Run",
                "Rules",
                path,
                subjects=(subject,),
                auto_roles=(MaterialRole.RUN,),
            ),
        )
    )
    combat = native.Observation.model_validate_json(COMBAT)
    run = native.Observation.model_validate_json(RUN)
    assert isinstance(run.state, native.RunState)
    run = run.model_copy(
        update={
            "map": combat.map,
            "objects": combat.objects,
            "state": run.state.model_copy(update={"deck": ("c1",)}),
        }
    )

    async def scenario() -> None:
        def unexpected(request: httpx.Request) -> httpx.Response:
            raise AssertionError("The current observation supplies all required identities.")

        async with ModClient("http://mod", transport=httpx.MockTransport(unexpected)) as client:
            execution = Execution(
                LiveGame(client, namespace="test", game_instance_id="game", run_id="run"),
                game_instance_id="game",
                run_id="run",
            )
            for role in MaterialRole:
                found = await entry_materials(
                    execution,
                    documents,
                    role,
                    combat if role is MaterialRole.COMBAT else run,
                    (),
                )
                assert {item.id for item in found} == (
                    {"default", "run-only"} if role is MaterialRole.RUN else {"default"}
                )

    asyncio.run(scenario())


@pytest.mark.parametrize("role", (MaterialRole.RUN, MaterialRole.DECK))
@pytest.mark.parametrize("has_map", (True, False))
def test_run_and_deck_send_stable_guidance_before_current_choices(
    tmp_path: Path, role: MaterialRole, has_map: bool
) -> None:
    game = RewardGame(minimal=False)
    state = game.observation.state
    assert isinstance(state, native.RunState)
    assert game.observation.map is not MISSING
    public_map = game.observation.map.model_copy(
        update={"bosses": (native.NamedDefinition(name="Boss", definition_id="ENCOUNTER.BOSS"),)}
    )
    if role is MaterialRole.RUN:
        state = state.model_copy(
            update={
                "screen": native.RunScreen.SHOP,
                "offers": (),
                "actions": (native.Action(ref="leave", label="Leave", enabled=True),),
            }
        )
    game.observation = game.observation.model_copy(
        update={"state": state, "map": public_map if has_map else MISSING}
    )
    character = SubjectId(category="character", definition_id=state.player.definition_id)
    owned = SubjectId(category="card", definition_id="CARD.OWNED")
    candidate = SubjectId(category="card", definition_id="CARD.LOCAL")
    boss = SubjectId(category="encounter", definition_id="ENCOUNTER.BOSS")
    registrations = (
        ("candidate-a", (candidate,)),
        ("owned-b", (owned,)),
        ("mixed-owned-current", (candidate, owned)),
        ("character-b", (character,)),
        ("mixed-character-owned", (owned, character)),
        ("boss", (boss,)),
        ("configured", (candidate,)),
        ("owned-a", (owned,)),
        ("candidate-b", (candidate,)),
    )
    sources: list[DocumentSource] = []
    for identity, subjects in registrations:
        path = tmp_path / identity
        path.write_text(f"Facts for {identity}.")
        sources.append(
            DocumentSource(
                identity,
                identity,
                "Facts",
                path,
                subjects=subjects,
                auto_roles=(MaterialRole.RUN, MaterialRole.DECK),
            )
        )
    inputs: list[bytes] = []

    class Captured(Exception):
        pass

    def mod(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/inspect":
            return httpx.Response(
                200,
                content=native.InspectCompleted(
                    status=native.ResultStatus.COMPLETED,
                    observation=game.observation,
                    data=native.MapData(map=public_map),
                ).to_json(),
            )
        return game.mod(request)

    def model(request: httpx.Request) -> httpx.Response:
        inputs.append(request.content)
        raise Captured

    async def scenario() -> None:
        with pytest.raises(Captured):
            async with live_session(
                ModClient("http://mod", transport=httpx.MockTransport(mod)),
                Manifest(
                    materials=SessionMaterials(
                        entry_documents_enabled=True,
                        act_guidance={1: ("configured",)},
                        battle_guidance=(),
                    ),
                    recording_id="stable-guidance",
                    core_version="test",
                    game_instance_id="game",
                    run_id="run",
                    initial_notes=NotesState(),
                ),
                tmp_path / "archive.sqlite",
                model=Llm(configuration(tmp_path), transport=httpx.MockTransport(model)),
                documents=FileDocuments(tuple(sources)),
            ) as session:
                await session.run()

    asyncio.run(scenario())
    guidance = [
        json.loads(message["content"])["guidance"]
        for message in json.loads(inputs[0])["input"]
        if message.get("role") == "system" and message["content"].startswith('{"guidance":')
    ]
    assert len(guidance) == 1
    assert [document["id"] for document in guidance[0]] == [
        "configured",
        "character-b",
        "mixed-character-owned",
        "boss",
        "owned-b",
        "mixed-owned-current",
        "owned-a",
        "candidate-a",
        "candidate-b",
    ]
    assert {document["id"]: document["text"] for document in guidance[0]} == {
        identity: f"Facts for {identity}." for identity, _ in registrations
    }


def test_combat_boss_guide_delivery_is_gated_to_boss_rooms(tmp_path: Path) -> None:
    from sts2_harness.entry_materials import combat_subjects

    def doc(identity: str) -> DocumentSource:
        path = tmp_path / f"{identity}.md"
        path.write_text(f"Guide for {identity}.", encoding="utf-8")
        return DocumentSource(
            identity,
            identity,
            "Encounter guide",
            path,
            subjects=(SubjectId(category=native.NativeCategory.ENCOUNTER, definition_id=identity),),
        )

    documents = ObjectDocuments(
        (
            doc("ENCOUNTER.MONSTER"),
            doc("ENCOUNTER.ELITE"),
            doc("ENCOUNTER.BOSS_ONE"),
            doc("ENCOUNTER.BOSS_TWO"),
        )
    )
    boss_one = {"name": "Boss One", "definition_id": "ENCOUNTER.BOSS_ONE"}
    boss_two = {"name": "Boss Two", "definition_id": "ENCOUNTER.BOSS_TWO"}

    def combat_obs(
        room: str,
        bosses_left: int,
        encounter_id: str,
        bosses: list[dict[str, str]],
    ) -> native.Observation:
        payload = json.loads(COMBAT)
        payload["encounter"] = {"name": encounter_id, "definition_id": encounter_id}
        payload["map"] = {
            "bosses": bosses,
            "nodes": [{"position": "map:4:0", "room_type": room, "children": []}],
            "legal_destinations": [],
        }
        payload["state"]["progress"].update(
            act=3, position="map:4:0", room_type=room, bosses_left=bosses_left
        )
        return native.Observation.model_validate_json(json.dumps(payload))

    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Combat guidance must use the current publication.")

    async def scenario() -> None:
        async with ModClient("http://mod", transport=httpx.MockTransport(unexpected)) as client:
            execution = Execution(
                LiveGame(client, namespace="boss-gate", game_instance_id="game", run_id="run"),
                game_instance_id="game",
                run_id="run",
            )

            # Monster and Elite fights must NOT inject Boss guides even when bosses are known.
            monster = combat_obs("monster", 2, "ENCOUNTER.MONSTER", [boss_one, boss_two])
            monster_docs = await entry_materials(
                execution, documents, MaterialRole.COMBAT, monster, ()
            )
            assert [item.id for item in monster_docs] == ["ENCOUNTER.MONSTER"]

            elite = combat_obs("elite", 2, "ENCOUNTER.ELITE", [boss_one, boss_two])
            elite_docs = await entry_materials(execution, documents, MaterialRole.COMBAT, elite, ())
            assert [item.id for item in elite_docs] == ["ENCOUNTER.ELITE"]

            # Act 3 Boss 1 of 2 injects both remaining Bosses in fight order, deduplicating Boss 1.
            boss_first = combat_obs("boss", 2, "ENCOUNTER.BOSS_ONE", [boss_one, boss_two])
            first_subjects = [
                subject.definition_id
                for subject in combat_subjects(boss_first, native.DecisionOwner.COMBAT)
                if subject.category == native.NativeCategory.ENCOUNTER
            ]
            assert first_subjects == ["ENCOUNTER.BOSS_ONE", "ENCOUNTER.BOSS_TWO"]
            first_docs = await entry_materials(
                execution, documents, MaterialRole.COMBAT, boss_first, ()
            )
            assert [item.id for item in first_docs] == [
                "ENCOUNTER.BOSS_ONE",
                "ENCOUNTER.BOSS_TWO",
            ]

            # Act 3 Boss 2 of 2 injects only Boss 2, not already-defeated Boss 1.
            boss_second = combat_obs("boss", 1, "ENCOUNTER.BOSS_TWO", [boss_one, boss_two])
            second_subjects = [
                subject.definition_id
                for subject in combat_subjects(boss_second, native.DecisionOwner.COMBAT)
                if subject.category == native.NativeCategory.ENCOUNTER
            ]
            assert second_subjects == ["ENCOUNTER.BOSS_TWO"]
            second_docs = await entry_materials(
                execution, documents, MaterialRole.COMBAT, boss_second, ()
            )
            assert [item.id for item in second_docs] == ["ENCOUNTER.BOSS_TWO"]

            # Single-Boss fight deduplicates current encounter with upcoming Boss.
            single_boss = combat_obs("boss", 1, "ENCOUNTER.BOSS_ONE", [boss_one])
            single_subjects = [
                subject.definition_id
                for subject in combat_subjects(single_boss, native.DecisionOwner.COMBAT)
                if subject.category == native.NativeCategory.ENCOUNTER
            ]
            assert single_subjects == ["ENCOUNTER.BOSS_ONE"]

    asyncio.run(scenario())
