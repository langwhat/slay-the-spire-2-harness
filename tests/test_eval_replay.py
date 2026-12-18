import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from test_mod_client import COMBAT, RUN

from sts2_harness.client import models as native
from sts2_harness.journal import ArchiveError, Journal
from sts2_harness_eval.cases import (
    Artifact,
    Case,
    CaseStore,
    CheckpointRef,
    ShortcutBinding,
    SourceRef,
    TargetBattle,
    plan_restore,
)
from sts2_harness_eval.checkpoints import IdentityFacts, IdentityRead, ReloadTarget
from sts2_harness_eval.results import ModelAnchor
from sts2_harness_eval.verification import (
    KeyedRefs,
    LoadedCorrespondence,
    Publication,
    Reference,
    SourceCorrespondence,
    VerificationFailure,
)


@pytest.mark.parametrize("field", ["enemies", "inactive_enemies"])
def test_enemy_move_history_omits_only_empty_defaults(field: str) -> None:
    payload = json.loads(
        COMBAT.replace('"c1"', '"card:1:1"')
        .replace('"c2"', '"card:1:2"')
        .replace('"c3"', '"card:1:3"')
        .replace('"e1"', '"enemy:1:4"')
    )
    enemy = payload["state"]["enemies"].pop()
    payload["state"][field].append(enemy)
    entry = {k: v for k, v in enemy.items() if k != "ref"}
    entry["kind"] = "enemy"
    payload["objects"][enemy["ref"]] = entry
    live = native.Observation.model_validate_json(json.dumps(payload))
    enemy["recent_moves"] = entry["recent_moves"] = []
    archived = native.Observation.model_validate_json(json.dumps(payload))
    verifier = SourceCorrespondence()
    verifier.compare(archived, live, 1)
    for entity in (enemy, entry):
        entity["recent_moves"] = ["ATTACK"]
        with pytest.raises(VerificationFailure):
            verifier.compare(
                archived, native.Observation.model_validate_json(json.dumps(payload)), 2
            )
        entity["recent_moves"] = []


def _map_read(room: str | None, card: str | None, hp: int = 10) -> IdentityRead:
    payload = json.loads(RUN)
    state = payload["state"]
    state["actions"] = []
    state["progress"]["room_type"] = room
    state["player"]["hp"] = hp
    state["battle_turns"] = 11
    if card:
        state["battle_cards_played"] = [{"definition_id": card, "name": card}]
    return IdentityRead(
        status=native.ResultStatus.COMPLETED,
        observation=native.Observation.model_validate_json(json.dumps(payload)),
        identities=IdentityFacts(cards=(), creatures=(), map_travel=(), relics=()),
    )


def test_only_unloaded_combat_room_can_lose_previous_card_history() -> None:
    original = _map_read("boss", "CARD.STRIKE")
    reference = Publication(
        source_sequence=1, source_stamp=original.observation.stamp, read=original
    )
    verifier = LoadedCorrespondence()
    difference = verifier.compare(reference, _map_read(None, None), allow_unloaded_room=True)
    assert difference is not None and difference.omitted_battle_cards_played
    assert not verifier.compare(reference, original, allow_unloaded_room=True)
    for actual in (
        _map_read("boss", None),
        _map_read(None, "CARD.DEFEND"),
        _map_read(None, None, hp=9),
    ):
        with pytest.raises(VerificationFailure):
            verifier.compare(reference, actual, allow_unloaded_room=True)
    with pytest.raises(VerificationFailure):
        verifier.compare(reference, _map_read(None, None))


def test_case_reference_is_lossless_and_rejects_corrupt_content(tmp_path: Path) -> None:
    store = CaseStore(tmp_path)
    read = _map_read("boss", "CARD.STRIKE")
    publication = Publication(source_sequence=1, source_stamp=read.observation.stamp, read=read)
    reference = Reference(
        boundary=publication,
        suffix=(publication,),
        target=publication,
        follow_on_before=(),
        follow_on=(),
    )
    key = store.content(Artifact.REFERENCES, reference)
    binding = ShortcutBinding(
        suffix=(), target=KeyedRefs(source_sequence=1, refs=()), follow_on=(), reference=key
    )
    path = store.artifact_path(Artifact.REFERENCES, key)
    assert path.stat().st_size < len(reference.model_dump_json().encode())
    assert store.reference(binding) == reference
    assert store.content(Artifact.REFERENCES, reference) == key
    path.write_bytes(path.read_bytes()[:-1])
    with pytest.raises(ArchiveError, match="dependency"):
        store.reference(binding)


def test_changed_archive_refuses_checkpoint_shortcut(tmp_path: Path) -> None:
    archive = tmp_path / "archive.sqlite"
    with closing(sqlite3.connect(archive)) as connection:
        connection.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")
    case = Case(
        id="sample",
        archive_sha256=Journal.archive_sha256(archive),
        source=SourceRef(
            archive=archive,
            anchor=ModelAnchor("run", 10),
            semantic_digest="a" * 64,
            target_cursor=2,
        ),
        checkpoint=CheckpointRef(
            sha256="b" * 64,
            bytes=1,
            boundary_sequence=4,
            boundary_cursor=1,
            target=ReloadTarget(
                canonical_seed="seed",
                game_mode="standard",
                character="SILENT",
                ascension=10,
                act=1,
                floor=1,
            ),
        ),
        binding="c" * 64,
        evidence="d" * 64,
        endpoint=TargetBattle(),
    )
    with closing(sqlite3.connect(archive)) as connection:
        connection.execute("DROP TABLE sample")
    with pytest.raises(ArchiveError, match="archive has changed"):
        plan_restore(case, tmp_path)
