"""Automated tests for the standalone skills/play-sts2/scripts/sts2_cli.py client."""

import argparse
import importlib.util
import json
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import cast

import pytest

_CLI_PATH = Path(__file__).resolve().parents[1] / "skills" / "play-sts2" / "scripts" / "sts2_cli.py"

type JsonObj = dict[str, object]
type AutoStep = tuple[JsonObj, str, tuple[str, str] | None] | None


def _load_cli_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("play_sts2_cli", _CLI_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_MOD = _load_cli_module()
_NS: dict[str, object] = vars(_MOD)
_render_reply = cast(Callable[..., str], _NS["render_reply"])
_record_guards = cast(
    Callable[[JsonObj, JsonObj], None],
    _NS["_record_observed_auto_guards"],
)
_next_auto = cast(Callable[..., AutoStep], _NS["_next_auto_step"])
_auto_advance = cast(
    Callable[..., tuple[JsonObj, list[str]]],
    _NS["_run_auto_advance"],
)
_cmd_call = cast(Callable[..., int], _NS["cmd_call"])
_cmd_tools = cast(Callable[..., int], _NS["cmd_tools"])
_cli_main = cast(Callable[[], int], _NS["main"])


def _base_run_payload(
    *,
    run_id: str = "run-1",
    node_id: str = "node-1",
    game_instance_id: str = "game-1",
    act: int = 1,
    floor: int = 2,
    position: str = "map:1:0",
    room_type: str = "monster",
    screen: str = "rewards",
    empty_potions: int = 1,
    offers: Sequence[Mapping[str, object]] | None = None,
    actions: Sequence[Mapping[str, object]] | None = None,
    selection: Mapping[str, object] | None = None,
    objects: Mapping[str, object] | None = None,
    descriptions: Mapping[str, object] | None = None,
    mechanisms: Sequence[Mapping[str, object]] | None = None,
    outcome: Mapping[str, object] | None = None,
    include_location: bool = True,
) -> JsonObj:
    payload: JsonObj = {
        "outcome": dict(outcome) if outcome is not None else {"status": "completed"},
        "state": {
            "phase": "run",
            "screen": screen,
            "control": "ready",
            "progress": {
                "acts": 3,
                "act": act,
                "floor": floor,
                "position": position,
                "room_type": room_type,
                "bosses_left": 1,
            },
            "player": {
                "name": "Ironclad",
                "definition_id": "CHARACTER.IRONCLAD",
                "hp": 70,
                "max_hp": 80,
                "gold": 99,
                "potion_slot_count": 3,
                "empty_potion_slot_count": empty_potions,
                "base_draw": 5,
                "base_energy": 3,
            },
            "relics": ["relic-1"],
            "potions": [],
            "deck": ["card-1"],
            "offers": [dict(item) for item in offers] if offers is not None else [],
            "actions": [dict(item) for item in actions] if actions is not None else [],
            "selection": dict(selection) if selection is not None else None,
            "event": None,
            "card_rarity_offset": 0.0,
        },
        "objects": {
            "relic-1": {
                "kind": "relic",
                "definition_id": "RELIC.BURNING_BLOOD",
                "name": "Burning Blood",
                "status": "normal",
                "is_used_up": False,
                "is_melted": False,
                "stack_count": 1,
            },
            "card-1": {
                "kind": "card",
                "definition_id": "CARD.STRIKE_IRONCLAD",
                "name": "Strike",
                "upgrades": 0,
                "card_type": "attack",
                "card_pool": "ironclad",
                "rarity": "basic",
                "is_upgradable": True,
                "is_removable": True,
                "keywords": [],
                "should_retain_this_turn": False,
                "exhaust_on_next_play": False,
                "has_turn_end_in_hand_effect": False,
                "enchantment": None,
                "affliction": None,
                "cost": {"energy": 1},
            },
            **(dict(objects) if objects is not None else {}),
        },
        "descriptions": {
            "relic-1": "At the end of combat, heal 6 HP.",
            "card-1": "Deal 6 damage.",
            **(dict(descriptions) if descriptions is not None else {}),
        },
        "modifier_descriptions": {},
        "upgrades": {},
        "generated": {},
        "mechanisms": (
            [dict(item) for item in mechanisms]
            if mechanisms is not None
            else [
                {
                    "kind": "other",
                    "definition_id": "ENCOUNTER.BOSS_A",
                    "name": "Act Boss",
                    "text": "First move: SLAM",
                    "owner": "act",
                }
            ]
        ),
    }
    if include_location:
        payload["location"] = {
            "game_instance_id": game_instance_id,
            "run_id": run_id,
            "node_id": node_id,
            "owner": "run",
        }
    return payload


def _combat_payload(
    *,
    mechanisms: Sequence[Mapping[str, object]] | None = None,
) -> JsonObj:
    return {
        "outcome": {"status": "completed"},
        "location": {
            "game_instance_id": "game-1",
            "run_id": "run-1",
            "node_id": "node-2",
            "owner": "combat",
        },
        "state": {
            "phase": "combat",
            "screen": "combat",
            "control": "ready",
            "turn": 1,
            "progress": {
                "acts": 3,
                "act": 1,
                "floor": 3,
                "position": "map:2:0",
                "room_type": "monster",
                "bosses_left": 1,
            },
            "player": {
                "name": "Ironclad",
                "definition_id": "CHARACTER.IRONCLAD",
                "hp": 65,
                "max_hp": 80,
                "gold": 99,
                "potion_slot_count": 3,
                "empty_potion_slot_count": 2,
                "block": 0,
                "resources": {"energy": 3, "stars": 0},
                "powers": [],
            },
            "relics": ["relic-1"],
            "potions": [],
            "deck": ["card-1"],
            "piles": {
                "hand": ["card-1"],
                "draw": [],
                "discard": [],
                "exhaust": [],
                "other": [],
            },
            "enemies": [
                {
                    "ref": "enemy-1",
                    "name": "Cultist",
                    "definition_id": "MONSTER.CULTIST",
                    "hp": 48,
                    "max_hp": 48,
                    "block": 0,
                    "hp_display": "numeric",
                    "powers": [],
                    "intents": [{"type": "attack", "damage": 6, "hits": 1}],
                    "next_move_id": "INCANTATION",
                }
            ],
            "inactive_enemies": [],
            "actions": [],
            "selection": None,
        },
        "objects": {
            "relic-1": {
                "kind": "relic",
                "definition_id": "RELIC.BURNING_BLOOD",
                "name": "Burning Blood",
                "status": "normal",
                "is_used_up": False,
                "is_melted": False,
                "stack_count": 1,
            },
            "card-1": {
                "kind": "card",
                "definition_id": "CARD.STRIKE_IRONCLAD",
                "name": "Strike",
                "upgrades": 0,
                "card_type": "attack",
                "card_pool": "ironclad",
                "rarity": "basic",
                "is_upgradable": True,
                "is_removable": True,
                "keywords": [],
                "should_retain_this_turn": False,
                "exhaust_on_next_play": False,
                "has_turn_end_in_hand_effect": False,
                "enchantment": None,
                "affliction": None,
                "cost": {"energy": 1},
                "playable": True,
            },
            "enemy-1": {
                "kind": "enemy",
                "name": "Cultist",
                "definition_id": "MONSTER.CULTIST",
                "hp": 48,
                "max_hp": 48,
                "block": 0,
                "hp_display": "numeric",
                "powers": [],
                "intents": [{"type": "attack", "damage": 6, "hits": 1}],
                "next_move_id": "INCANTATION",
            },
        },
        "descriptions": {
            "relic-1": "At the end of combat, heal 6 HP.",
            "card-1": "Deal 6 damage.",
        },
        "modifier_descriptions": {},
        "upgrades": {},
        "generated": {},
        "mechanisms": [dict(item) for item in mechanisms] if mechanisms is not None else [],
    }


def _start_fake_server(
    replies: Sequence[JsonObj],
    *,
    get_replies: Sequence[JsonObj] = (),
) -> tuple[ThreadingHTTPServer, str, list[tuple[str, JsonObj]]]:
    requests_log: list[tuple[str, JsonObj]] = []
    queue = list(replies)
    get_queue = list(get_replies)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            requests_log.append((self.path, {}))
            body: JsonObj = get_queue.pop(0) if get_queue else {"roles": {"run": [], "combat": []}}
            encoded = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            requests_log.append((self.path, cast(JsonObj, json.loads(raw))))
            body: JsonObj = (
                queue.pop(0) if queue else {"outcome": {"status": "failed"}, "state": None}
            )
            encoded = json.dumps(body).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host = server.server_address[0]
    port = server.server_address[1]
    assert isinstance(host, str)
    return server, f"http://{host}:{port}", requests_log


def _string_list(value: object) -> list[str]:
    assert isinstance(value, list)
    result: list[str] = []
    for item in cast(list[object], value):
        assert isinstance(item, str)
        result.append(item)
    return result


def test_same_session_deduplicates_static_definitions_and_mechanisms() -> None:
    cache: JsonObj = {}
    payload = _base_run_payload(
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "EVENT.SHRINE",
                "name": "Shrine Rule",
                "text": "Grants a random upgrade.",
                "owner": "event",
            },
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.BOSS_A",
                "name": "Act Boss",
                "text": "First move: SLAM",
                "owner": "act",
            },
        ]
    )
    first = _render_reply(payload, cache)
    second = _render_reply(payload, cache)

    assert "MECHANISMS (new):" in first
    assert "Shrine Rule(EVENT.SHRINE)" in first
    assert "Act Boss(ENCOUNTER.BOSS_A)" not in first
    assert "Burning Blood" in first
    assert "MECHANISMS (new):" not in second
    assert "session_calls=2" in second

    with_act = _render_reply(payload, cache, include_act_mechanisms=True)
    assert "MECHANISMS (new):" in with_act
    assert "Act Boss(ENCOUNTER.BOSS_A)" in with_act


def test_new_run_detected_via_location_even_at_same_character_act_and_floor() -> None:
    cache: JsonObj = {}
    run_mechs: list[JsonObj] = [
        {
            "kind": "keyword",
            "definition_id": None,
            "name": "Exhaust",
            "text": "Removed until end of combat.",
            "owner": "card-1",
        }
    ]
    first_payload = _base_run_payload(
        run_id="run-1", node_id="node-1", act=1, floor=1, mechanisms=run_mechs
    )
    _render_reply(first_payload, cache)
    cache["opened_shops"] = ["game-1:run-1:node-1"]
    cache["opened_card_offers"] = ["game-1:run-1:node-1:offer-a"]

    restarted_same_floor = _base_run_payload(
        run_id="run-2", node_id="node-1", act=1, floor=1, mechanisms=run_mechs
    )
    rendered = _render_reply(restarted_same_floor, cache)

    assert cache["run_id"] == "run-2"
    assert "opened_shops" not in cache
    assert "opened_card_offers" not in cache
    assert "MECHANISMS (new):" in rendered
    assert "session_calls=1" in rendered


def test_overlapping_card_offers_mark_only_actually_opened_reward() -> None:
    cache: JsonObj = {}
    offers: list[JsonObj] = [
        {
            "ref": "offer-overlay",
            "parent_offer_ref": "offer-a",
            "kind": "card",
            "contents": ["card-shared", "card-a2"],
            "actions": ["act-overlay"],
            "requires_selection": True,
        },
        {
            "ref": "offer-a",
            "kind": "card",
            "contents": ["card-shared", "card-a2"],
            "actions": ["act-a"],
            "requires_selection": True,
        },
        {
            "ref": "offer-b",
            "kind": "card",
            "contents": ["card-shared", "card-b2"],
            "actions": ["act-b"],
            "requires_selection": True,
        },
    ]
    selection: JsonObj = {
        "prompt": "Choose a card",
        "source": None,
        "min": 0,
        "max": 1,
        "candidates": ["card-shared", "card-a2"],
        "selected": [],
        "offer_ref": "offer-a",
    }
    payload = _base_run_payload(offers=offers, selection=selection)
    _record_guards(payload, cache)
    opened = set(_string_list(cache["opened_card_offers"]))
    assert "game-1:run-1:node-1:offer-a" in opened
    assert "game-1:run-1:node-1:offer-b" not in opened

    # Fallback without offer_ref uses strict equality rather than arbitrary intersection.
    cache_fallback: JsonObj = {}
    selection_no_ref = {k: v for k, v in selection.items() if k != "offer_ref"}
    offers_no_parent = [dict(offers[1]), dict(offers[2])]
    payload_fallback = _base_run_payload(offers=offers_no_parent, selection=selection_no_ref)
    _record_guards(payload_fallback, cache_fallback)
    opened_fallback = set(_string_list(cache_fallback["opened_card_offers"]))
    assert "game-1:run-1:node-1:offer-a" in opened_fallback
    assert "game-1:run-1:node-1:offer-b" not in opened_fallback


def test_auto_advance_rejected_preserves_guard_and_unknown_stops_immediately() -> None:
    shop_state = _base_run_payload(
        room_type="shop",
        screen="shop",
        offers=[],
        actions=[
            {"ref": "open", "label": "Open Shop", "enabled": True, "operation": "open_shop"},
            {"ref": "leave", "label": "Leave", "enabled": True, "operation": "leave_shop"},
        ],
    )
    rejected_reply = _base_run_payload(
        room_type="shop",
        screen="shop",
        outcome={"status": "rejected", "reason": {"code": "busy", "message": "Busy"}},
    )
    server, url, requests_log = _start_fake_server([rejected_reply])
    try:
        cache: JsonObj = {}
        final, log = _auto_advance(
            url,
            shop_state,
            cache,
            allow_stateful_auto=True,
            skip_card_open=False,
        )
        outcome = cast(JsonObj, final["outcome"])
        assert outcome["status"] == "rejected"
        assert len(requests_log) == 1
        assert cache["opened_shops"] == []
        assert any("auto stopped" in entry and "rejected" in entry for entry in log)
    finally:
        server.shutdown()

    unknown_reply: JsonObj = {
        "outcome": {
            "status": "unknown",
            "confirmed_steps": 0,
            "uncertain_step": 1,
            "reason": {"code": "execution_uncertain", "message": "Uncertain"},
        },
        "state": None,
    }
    server2, url2, requests_log2 = _start_fake_server([unknown_reply, shop_state])
    try:
        cache2: JsonObj = {}
        final2, log2 = _auto_advance(
            url2,
            shop_state,
            cache2,
            allow_stateful_auto=True,
            skip_card_open=False,
        )
        outcome2 = cast(JsonObj, final2["outcome"])
        assert outcome2["status"] == "unknown"
        assert len(requests_log2) == 1
        assert any("unknown" in entry for entry in log2)
    finally:
        server2.shutdown()


def test_battle_reward_auto_respects_potion_slots_and_unambiguous_relics() -> None:
    two_potions: list[JsonObj] = [
        {
            "ref": "offer-p1",
            "kind": "potion",
            "contents": ["pot-1"],
            "actions": ["act-p1"],
        },
        {
            "ref": "offer-p2",
            "kind": "potion",
            "contents": ["pot-2"],
            "actions": ["act-p2"],
        },
    ]
    potion_actions: list[JsonObj] = [
        {"ref": "act-p1", "label": "Potion 1", "enabled": True, "subject": "offer-p1"},
        {"ref": "act-p2", "label": "Potion 2", "enabled": True, "subject": "offer-p2"},
    ]
    tight_slots = _base_run_payload(
        empty_potions=1,
        offers=two_potions,
        actions=potion_actions,
    )
    assert (
        _next_auto(
            tight_slots,
            opened_shops=set(),
            opened_card_offers=set(),
            allow_stateful_auto=True,
            skip_card_open=False,
        )
        is None
    )

    enough_slots = _base_run_payload(
        empty_potions=2,
        offers=two_potions,
        actions=potion_actions,
    )
    step = _next_auto(
        enough_slots,
        opened_shops=set(),
        opened_card_offers=set(),
        allow_stateful_auto=True,
        skip_card_open=False,
    )
    assert step is not None
    assert step[0] == {"kind": "interact", "action": "act-p1"}

    # Relic with requires_selection=True is left to Run; unambiguous relic before card is claimed.
    selective_relic = _base_run_payload(
        offers=[
            {
                "ref": "offer-rel",
                "kind": "relic",
                "contents": ["rel-new"],
                "actions": ["act-rel"],
                "requires_selection": True,
            }
        ],
        actions=[{"ref": "act-rel", "label": "Relic", "enabled": True, "subject": "offer-rel"}],
    )
    assert (
        _next_auto(
            selective_relic,
            opened_shops=set(),
            opened_card_offers=set(),
            allow_stateful_auto=True,
            skip_card_open=False,
        )
        is None
    )

    relic_and_card = _base_run_payload(
        offers=[
            {
                "ref": "offer-card",
                "kind": "card",
                "contents": ["card-1"],
                "actions": ["act-card"],
                "requires_selection": True,
            },
            {
                "ref": "offer-rel",
                "kind": "relic",
                "contents": ["rel-new"],
                "actions": ["act-rel"],
            },
        ],
        actions=[
            {"ref": "act-card", "label": "Card", "enabled": True, "subject": "offer-card"},
            {"ref": "act-rel", "label": "Relic", "enabled": True, "subject": "offer-rel"},
        ],
    )
    relic_step = _next_auto(
        relic_and_card,
        opened_shops=set(),
        opened_card_offers=set(),
        allow_stateful_auto=True,
        skip_card_open=False,
    )
    assert relic_step is not None
    assert relic_step[0] == {"kind": "interact", "action": "act-rel"}


def test_shop_auto_skips_foul_potion_when_ectoplasm_owned() -> None:
    payload = _base_run_payload(
        room_type="shop",
        screen="shop",
        offers=[],
        actions=[
            {"ref": "open", "label": "Open Shop", "enabled": True, "operation": "open_shop"},
            {"ref": "leave", "label": "Leave", "enabled": True, "operation": "leave_shop"},
        ],
        objects={
            "relic-ecto": {
                "kind": "relic",
                "definition_id": "RELIC.ECTOPLASM",
                "name": "Ectoplasm",
                "status": "normal",
                "is_used_up": False,
                "is_melted": False,
                "stack_count": 1,
            },
            "pot-foul": {
                "kind": "potion",
                "definition_id": "POTION.FOUL_POTION",
                "name": "Foul Potion",
                "usable": True,
                "needs_target": False,
                "target_type": "none",
                "usage": "any_time",
            },
        },
    )
    state = cast(JsonObj, payload["state"])
    state["relics"] = ["relic-ecto"]
    state["potions"] = ["pot-foul"]

    step = _next_auto(
        payload,
        opened_shops=set(),
        opened_card_offers=set(),
        allow_stateful_auto=True,
        skip_card_open=False,
    )
    assert step is not None
    assert step[0] == {"kind": "interact", "action": "open"}


def test_rotation_hint_at_48_calls_and_handoff_trim_and_mechanism_completeness() -> None:
    cache: JsonObj = {"calls": 47}
    combat = _combat_payload(
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "MONSTER.CULTIST",
                "name": "Cultist",
                "text": "First move: INCANTATION",
                "owner": "enemy-1",
                "completeness": "partial",
            },
            {
                "kind": "other",
                "definition_id": "MONSTER.MYSTERY",
                "name": "Mystery",
                "text": None,
                "owner": "enemy-2",
                "completeness": "unavailable",
            },
        ]
    )
    rendered = _render_reply(combat, cache, handoff_trim=True)

    assert "session_calls=48" in rendered
    assert "ROTATE_RECOMMENDED" in rendered
    assert "Cultist" in rendered
    assert "65/80" in rendered
    assert "Strike" in rendered
    assert "[partial]" in rendered
    assert "[unavailable]: (rules unavailable)" in rendered


@pytest.mark.parametrize("status", ["completed"])
def test_cmd_call_roundtrip_against_fake_http_server(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    status: str,
) -> None:
    payload = _base_run_payload(outcome={"status": status})
    server, url, requests_log = _start_fake_server([payload])

    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)
    try:
        rc = _cmd_call(
            url, "run_inspect", '{"area":"state"}', session="unit", full=False, raw=False
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "OUTCOME: status=completed" in out
        assert requests_log == [("/tools/run_inspect", {"area": "state"})]
    finally:
        server.shutdown()


@pytest.mark.parametrize("auto_on_skip", [False, True])
def test_cmd_call_new_run_after_raw_preserves_skipped_card_guard(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    auto_on_skip: bool,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # Seed existing session cache from an older run at identical act/floor/character.
    old_cache: JsonObj = {
        "game_instance_id": "game-1",
        "run_id": "run-1",
        "last_act": 1,
        "last_floor": 2,
        "player_definition_id": "CHARACTER.IRONCLAD",
        "was_terminal": False,
        "calls": 7,
        "defs": {"CARD.STRIKE_IRONCLAD": "Deal 6 damage."},
        "opened_card_offers": ["game-1:run-1:node-old:offer-old"],
    }
    cache_path("shared").write_text(json.dumps(old_cache), encoding="utf-8")

    card_offer = {
        "ref": "offer-card-1",
        "kind": "card",
        "requires_selection": True,
        "contents": [],
        "actions": ["interaction:1:12"],
    }
    card_action = {
        "ref": "interaction:1:12",
        "label": "Choose a Card",
        "enabled": True,
        "subject": "offer-card-1",
    }
    new_run_state = _base_run_payload(
        run_id="run-2",
        node_id="node-new",
        offers=[card_offer],
        actions=[card_action],
    )
    # Sanity-check that without the skip guard, auto-advance would open this card reward.
    unguarded_step = _next_auto(
        new_run_state,
        opened_shops=set(),
        opened_card_offers=set(),
        allow_stateful_auto=True,
        skip_card_open=False,
    )
    assert unguarded_step is not None
    assert unguarded_step[0] == {"kind": "interact", "action": "interaction:1:12"}
    server, url, requests_log = _start_fake_server(
        [
            new_run_state,  # 1. --raw inspect (does not touch cache)
            new_run_state,  # 2. run_act open + skip card reward
            new_run_state,  # 3. follow-up run_inspect --auto
        ]
    )
    try:
        # Step 1: raw inspect on new run leaves old session cache untouched.
        rc_raw = _cmd_call(
            url, "run_inspect", '{"area":"state"}', session="shared", full=False, raw=True
        )
        assert rc_raw == 0
        capsys.readouterr()

        # Step 2: first normal response on new run opens & skips the card reward.
        skip_args = json.dumps(
            {
                "steps": [
                    {"kind": "interact", "action": "interaction:1:12"},
                    {"kind": "select", "refs": []},
                ]
            }
        )
        rc_skip = _cmd_call(
            url,
            "run_act",
            skip_args,
            session="shared",
            full=False,
            raw=False,
            auto=auto_on_skip,
        )
        assert rc_skip == 0
        skip_out = capsys.readouterr().out
        assert "session_calls=1" in skip_out
        assert "Deal 6 damage." in skip_out

        saved = cast(JsonObj, json.loads(cache_path("shared").read_text(encoding="utf-8")))
        assert saved["run_id"] == "run-2"
        assert saved["opened_card_offers"] == ["game-1:run-2:node-new:offer-card-1"]

        # Step 3: next auto inspect must NOT re-open the skipped card offer.
        rc_auto = _cmd_call(
            url,
            "run_inspect",
            '{"area":"state"}',
            session="shared",
            full=False,
            raw=False,
            auto=True,
        )
        assert rc_auto == 0
        capsys.readouterr()
        assert [path for path, _ in requests_log] == [
            "/tools/run_inspect",
            "/tools/run_act",
            "/tools/run_inspect",
        ]
    finally:
        server.shutdown()


def test_cmd_tools_raw_flag_outputs_raw_json(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools_reply: JsonObj = {
        "roles": {
            "run": [
                {
                    "name": "run_inspect",
                    "description": "Inspect run state.",
                    "input_schema": {"type": "object"},
                }
            ],
            "combat": [
                {
                    "name": "combat_act",
                    "description": "Execute combat steps.",
                    "input_schema": {"type": "object"},
                }
            ],
        }
    }
    server, url, requests_log = _start_fake_server(
        [],
        get_replies=[tools_reply, tools_reply, tools_reply],
    )
    try:
        rc_compact = _cmd_tools(url)
        assert rc_compact == 0
        compact_out = capsys.readouterr().out
        assert "[run]" in compact_out
        assert "run_inspect: Inspect run state." in compact_out
        assert "input_schema" not in compact_out

        monkeypatch.setattr("sys.argv", ["sts2_cli.py", "--url", url, "tools", "--raw"])
        assert _cli_main() == 0
        raw_after_out = capsys.readouterr().out
        assert json.loads(raw_after_out) == tools_reply

        monkeypatch.setattr("sys.argv", ["sts2_cli.py", "--url", url, "--raw", "tools"])
        assert _cli_main() == 0
        raw_before_out = capsys.readouterr().out
        assert json.loads(raw_before_out) == tools_reply

        assert requests_log == [("/tools", {}), ("/tools", {}), ("/tools", {})]
    finally:
        server.shutdown()


def test_render_combat_melodies_turn_activity_sly_and_needs_target_deltas() -> None:
    from test_mod_client import COMBAT

    from sts2_harness.client import models as native
    from sts2_harness.raw import render
    from sts2_harness.results import QueryToolResult, ReadCompleted

    base = native.Observation.model_validate_json(COMBAT)
    assert isinstance(base.state, native.CombatState)
    c1 = base.objects["c1"]
    assert isinstance(c1, native.CardEntry)
    c2 = c1.model_copy(
        update={
            "definition_id": "CARD.DISCARD_SLY",
            "name": "Prepared Shot",
            "cost": native.ResourceCosts(energy=1),
            "enchantment": None,
            "is_sly_this_turn": True,
        }
    )

    # Turn 1: melodies active, turn_activity populated, hand card needs_target & is_sly_this_turn,
    # discard pile card has temporary Sly.
    turn1 = base.model_copy(
        update={
            "state": base.state.model_copy(
                update={
                    "turn": 1,
                    "melodies": (native.MelodyTag.WAH, native.MelodyTag.CHO),
                    "turn_activity": native.TurnActivity(
                        cards_played=2,
                        attacks_played=1,
                        skills_played=1,
                        powers_played=0,
                        cards_exhausted=0,
                        cards_discarded=1,
                    ),
                    "piles": base.state.piles.model_copy(
                        update={
                            "hand": ("c1",),
                            "discard": ("c2",),
                        }
                    ),
                }
            ),
            "objects": {
                **base.objects,
                "c1": c1.model_copy(update={"needs_target": True, "is_sly_this_turn": True}),
                "c2": c2,
            },
            "descriptions": {**base.descriptions, "c2": "Deal 4 damage."},
        }
    )
    payload1 = cast(JsonObj, json.loads(render(QueryToolResult(ReadCompleted(), turn1)).to_json()))
    cache: JsonObj = {}
    out1 = _render_reply(payload1, cache, full=True)
    assert "MELODIES: [wah, cho]" in out1
    assert (
        "TURN_ACTIVITY: cards_played=2 attacks_played=1 skills_played=1 cards_discarded=1" in out1
    )
    assert "powers_played=0" not in out1
    assert "SLY_THIS_TURN" in out1
    assert "NEEDS_TARGET" in out1
    assert "PILE.DISCARD (1): Prepared Shot(1E)[SLY_THIS_TURN]" in out1

    # Same turn with updated counts & new melody: incremental render reflects changes.
    turn1b = turn1.model_copy(
        update={
            "state": turn1.state.model_copy(
                update={
                    "melodies": (native.MelodyTag.WAH, native.MelodyTag.CHO, native.MelodyTag.KI),
                    "turn_activity": native.TurnActivity(
                        cards_played=3,
                        attacks_played=2,
                        skills_played=1,
                        powers_played=0,
                        cards_exhausted=1,
                        cards_discarded=1,
                    ),
                }
            ),
        }
    )
    payload1b = cast(
        JsonObj, json.loads(render(QueryToolResult(ReadCompleted(), turn1b)).to_json())
    )
    out1b = _render_reply(payload1b, cache, full=False)
    assert "MELODIES: [wah, cho, ki]" in out1b
    assert "cards_played=3 attacks_played=2" in out1b
    assert "cards_exhausted=1" in out1b
    assert "PILE.DISCARD: unchanged (1)" in out1b

    # Next turn: melodies cleared to empty, turn_activity reset to 0, discard card loses Sly.
    turn2 = turn1b.model_copy(
        update={
            "state": turn1b.state.model_copy(
                update={
                    "turn": 2,
                    "melodies": (),
                    "turn_activity": native.TurnActivity(
                        cards_played=0,
                        attacks_played=0,
                        skills_played=0,
                        powers_played=0,
                        cards_exhausted=0,
                    ),
                }
            ),
            "objects": {
                **turn1b.objects,
                "c1": c1.model_copy(update={"needs_target": False, "is_sly_this_turn": False}),
                "c2": c2.model_copy(update={"is_sly_this_turn": False}),
            },
        }
    )
    payload2 = cast(JsonObj, json.loads(render(QueryToolResult(ReadCompleted(), turn2)).to_json()))
    out2 = _render_reply(payload2, cache, full=False)
    assert "MELODIES: none" in out2
    assert "TURN_ACTIVITY: 0" in out2
    assert "SLY_THIS_TURN" not in out2
    assert "NEEDS_TARGET" not in out2
    # Losing is_sly_this_turn in discard pile MUST invalidate pile unchanged cache.
    assert "PILE.DISCARD (1): Prepared Shot(1E)" in out2

    # If melodies/turn_activity disappear after being shown, CLI explicitly emits clearing lines.
    turn3_shown = _render_reply(payload1, cache, full=False)
    assert "MELODIES: [wah, cho]" in turn3_shown
    payload_absent = cast(
        JsonObj, json.loads(render(QueryToolResult(ReadCompleted(), base)).to_json())
    )
    out_cleared = _render_reply(payload_absent, cache, full=False)
    assert "MELODIES: none" in out_cleared
    assert "TURN_ACTIVITY: none" in out_cleared


def test_render_offer_can_reroll_tag() -> None:
    payload = _base_run_payload(
        offers=[
            {
                "ref": "offer-card-1",
                "kind": "card",
                "contents": [],
                "actions": ["a1"],
                "requires_selection": True,
                "can_reroll": True,
            }
        ],
        actions=[{"ref": "a1", "label": "Choose a card", "enabled": True}],
    )
    out = _render_reply(payload, {}, full=True)
    assert "CAN_REROLL" in out


@pytest.mark.parametrize(
    ("room_type", "offer_kind", "relic_id", "expected_auto"),
    [
        ("monster", "potion", None, True),
        ("monster", "potion", "RELIC.BELT_BUCKLE", False),
        ("event", "potion", "RELIC.BELT_BUCKLE", False),
        ("event", "potion", None, True),
        ("monster", "potion", "RELIC.SOZU", False),
        ("event", "potion", "RELIC.SOZU", False),
        ("monster", "gold", None, True),
        ("monster", "gold", "RELIC.ECTOPLASM", False),
    ],
)
def test_cli_auto_rewards_match_builtin_auto_relic_guards(
    room_type: str,
    offer_kind: str,
    relic_id: str | None,
    expected_auto: bool,
) -> None:
    from test_mod_client import RUN

    from sts2_harness.auto import battle_reward, choose_auto
    from sts2_harness.client import models as native
    from sts2_harness.raw import render
    from sts2_harness.results import QueryToolResult, ReadCompleted

    base = native.Observation.model_validate_json(RUN)
    assert isinstance(base.state, native.RunState)
    objects: dict[str, native.ObjectEntry] = dict(base.objects)
    relics: tuple[str, ...] = ()
    if relic_id is not None:
        objects["r-guard"] = native.RelicEntry(
            kind=native.ObjectKind.RELIC,
            definition_id=relic_id,
            name=relic_id,
        )
        relics = ("r-guard",)
    contents: tuple[str, ...] = ()
    if offer_kind == "potion":
        objects["p-reward"] = native.PotionEntry(
            kind=native.ObjectKind.POTION,
            definition_id="POTION.FIRE_POTION",
            name="Fire Potion",
            usable=False,
            needs_target=True,
            target_type="any_enemy",
            usage="combat_only",
        )
        contents = ("p-reward",)
    obs = base.model_copy(
        update={
            "state": base.state.model_copy(
                update={
                    "screen": native.RunScreen.REWARDS,
                    "progress": base.state.progress.model_copy(update={"room_type": room_type}),
                    "player": base.state.player.model_copy(update={"empty_potion_slot_count": 2}),
                    "relics": relics,
                    "offers": (
                        native.Offer(
                            ref="offer-1",
                            kind=native.OfferKind(offer_kind),
                            contents=contents,
                            actions=("act-claim",),
                            requires_selection=False,
                        ),
                    ),
                    "actions": (
                        native.Action(
                            ref="act-claim",
                            label="Claim",
                            enabled=True,
                            subject="offer-1",
                        ),
                        native.Action(
                            ref="act-proceed",
                            label="Proceed",
                            enabled=True,
                            operation=native.ActionOperation.PROCEED,
                        ),
                    ),
                }
            ),
            "objects": objects,
        }
    )

    if room_type == "event":
        builtin = choose_auto(obs, shop_strategy=False, allow_event_potion=True)
        builtin_claims = builtin is not None
    else:
        builtin_action = battle_reward(obs)
        builtin_claims = builtin_action is not None

    payload = cast(JsonObj, json.loads(render(QueryToolResult(ReadCompleted(), obs)).to_json()))
    cli_step = _next_auto(
        payload,
        opened_shops=set(),
        opened_card_offers=set(),
        allow_stateful_auto=True,
        skip_card_open=False,
    )
    cli_claims = cli_step is not None

    assert builtin_claims is expected_auto
    assert cli_claims is expected_auto


def test_deck_header_surfaces_upgraded_count_on_full_unchanged_and_delta() -> None:
    base = _base_run_payload(
        objects={
            "card-2": {
                "kind": "card",
                "definition_id": "CARD.BASH",
                "name": "Bash",
                "upgrades": 1,
                "card_type": "attack",
                "card_pool": "ironclad",
                "rarity": "basic",
                "is_upgradable": False,
                "is_removable": True,
                "keywords": [],
                "should_retain_this_turn": False,
                "exhaust_on_next_play": False,
                "has_turn_end_in_hand_effect": False,
                "enchantment": None,
                "affliction": None,
                "cost": {"energy": 2},
            }
        },
        descriptions={"card-2": "Deal 10 damage. Apply 3 Vulnerable."},
    )
    state = cast(JsonObj, base["state"])
    state["deck"] = ["card-1", "card-2"]

    cache: JsonObj = {}
    first = _render_reply(base, cache, full=True)
    assert "DECK (2, 1/2 upgraded):" in first

    second = _render_reply(base, cache, full=False)
    assert "DECK: unchanged (2 cards, 1/2 upgraded)" in second

    upgraded_strike = json.loads(json.dumps(base))
    upgraded_strike["objects"]["card-1"]["upgrades"] = 1
    third = _render_reply(upgraded_strike, cache, full=False)
    assert "DECK (2 cards, 2/2 upgraded, delta):" in third


def test_combat_end_turn_preview_renders_diffs_resets_and_clears() -> None:
    cache: JsonObj = {}
    payload = _combat_payload()
    state = cast(JsonObj, payload["state"])
    state["end_turn_preview"] = {
        "certainty": "exact",
        "incoming_attack_damage": 12,
        "block_before_enemies": 5,
        "hand_self_damage": 0,
        "other_self_damage": 0,
        "osty_hp_loss": 0,
        "player_hp_loss": 7,
        "player_hp_after": 58,
        "retained_block": 0,
        "lethal": False,
        "uncertain_factors": [],
    }

    first = _render_reply(payload, cache)
    assert (
        "END_TURN: exact incoming=12 block_before_enemies=5 hp_loss=7 hp_after=58 lethal=false"
        in first
    )

    # Same turn & unchanged preview -> compact unchanged marker.
    second = _render_reply(payload, cache)
    assert "END_TURN: unchanged" in second

    # Updated preview on same turn prints new summary with optional fields and factors.
    player = cast(JsonObj, state["player"])
    player["block"] = 14
    player["facing"] = "left"
    state["end_turn_preview"] = {
        "certainty": "partial",
        "incoming_attack_damage": 24,
        "block_before_enemies": 14,
        "hand_self_damage": 2,
        "other_self_damage": 3,
        "osty_hp_loss": 4,
        "player_hp_loss": 10,
        "player_hp_after": 55,
        "retained_block": 0,
        "lethal": None,
        "uncertain_factors": ["hidden or unknown enemy intent"],
    }
    third = _render_reply(payload, cache)
    assert "block=14 facing=left" in third
    assert (
        "END_TURN: partial incoming=24 block_before_enemies=14 hand_self=2 other_self=3 "
        "osty_loss=4 hp_loss=10 hp_after=55 uncertain=[hidden or unknown enemy intent]"
    ) in third
    assert "lethal=" not in [line for line in third.splitlines() if line.startswith("END_TURN:")][0]

    # Same preview on a new turn -> resets delta and prints full line again.
    state["turn"] = 2
    fourth = _render_reply(payload, cache)
    assert "END_TURN: partial incoming=24 block_before_enemies=14" in fourth
    assert "END_TURN: unchanged" not in fourth

    # --full always prints the full line even on same turn.
    fifth = _render_reply(payload, cache, full=True)
    assert "END_TURN: partial incoming=24 block_before_enemies=14" in fifth
    assert "END_TURN: unchanged" not in fifth

    # Clearing end_turn_preview on same turn prints END_TURN: none once, then stays silent.
    del state["end_turn_preview"]
    sixth = _render_reply(payload, cache)
    assert "END_TURN: none" in sixth
    seventh = _render_reply(payload, cache)
    assert "END_TURN:" not in seventh

    # Node change resets tracking so entering a new combat node prints fresh preview.
    state["end_turn_preview"] = {
        "certainty": "exact",
        "incoming_attack_damage": 10,
        "block_before_enemies": 15,
        "hand_self_damage": 0,
        "other_self_damage": 0,
        "osty_hp_loss": 0,
        "player_hp_loss": 0,
        "player_hp_after": 65,
        "retained_block": 5,
        "lethal": False,
        "uncertain_factors": [],
    }
    _render_reply(payload, cache)
    location = cast(JsonObj, payload["location"])
    location["node_id"] = "node-3"
    new_node = _render_reply(payload, cache)
    assert (
        "END_TURN: exact incoming=10 block_before_enemies=15 hp_loss=0 hp_after=65 "
        "retained_block=5 lethal=false" in new_node
    )


def test_active_selection_renders_before_blocked_actions_and_hides_open_offer_interact() -> None:
    card_a: JsonObj = {
        "kind": "card",
        "definition_id": "CARD.POMMEL_STRIKE",
        "name": "Pommel Strike",
        "upgrades": 0,
        "card_type": "attack",
        "card_pool": "ironclad",
        "rarity": "common",
        "is_upgradable": True,
        "is_removable": True,
        "keywords": [],
        "should_retain_this_turn": False,
        "exhaust_on_next_play": False,
        "has_turn_end_in_hand_effect": False,
        "enchantment": None,
        "affliction": None,
        "cost": {"energy": 1},
    }
    payload = _base_run_payload(
        offers=[
            {
                "ref": "offer-card-1",
                "kind": "card",
                "contents": ["card-opt-1"],
                "actions": ["act-open-card"],
                "requires_selection": True,
                "can_reroll": True,
            }
        ],
        actions=[
            {
                "ref": "act-open-card",
                "label": "Choose a Card",
                "enabled": True,
                "subject": "offer-card-1",
            },
            {
                "ref": "act-proceed",
                "label": "Proceed",
                "enabled": True,
                "operation": "proceed",
            },
        ],
        selection={
            "prompt": "Choose a card",
            "source": None,
            "min": 0,
            "max": 1,
            "candidates": ["card-opt-1"],
            "selected": [],
            "offer_ref": "offer-card-1",
        },
        objects={"card-opt-1": card_a},
        descriptions={"card-opt-1": "Deal 9 damage. Draw 1 card."},
    )

    rendered = _render_reply(payload, {})
    assert "[OPEN IN SELECTION]" in rendered
    assert "actions=act-open-card" not in rendered
    assert "act-open-card |" not in rendered
    assert (
        'SELECTION ACTIVE (use {"kind":"select","refs":[...]} or '
        '{"kind":"select","refs":[]} to skip/close or '
        '{"kind":"reroll_card_reward"} to reroll): min=0 max=1'
    ) in rendered
    assert "ACTIONS (blocked until SELECTION resolves):" in rendered
    assert rendered.index("SELECTION ACTIVE") < rendered.index("ACTIONS (blocked")
    # Candidate is shown once under SELECTION ACTIVE, not duplicated under OFFERS.
    assert rendered.count("card-opt-1 | Pommel Strike") == 1

    # With --full, open offer action is kept while ACTIONS stays clearly labeled as blocked.
    rendered_full = _render_reply(payload, {}, full=True)
    assert "actions=act-open-card" in rendered_full
    assert "act-open-card |" in rendered_full
    assert "ACTIONS (blocked until SELECTION resolves):" in rendered_full

    # Mandatory selection (min=1) without reroll omits skip/reroll hints and empty ACTIONS.
    mandatory = _base_run_payload(
        offers=[
            {
                "ref": "offer-card-1",
                "kind": "card",
                "contents": ["card-opt-1"],
                "actions": ["act-open-card"],
                "requires_selection": True,
            }
        ],
        actions=[
            {
                "ref": "act-open-card",
                "label": "Choose a Card",
                "enabled": True,
                "subject": "offer-card-1",
            }
        ],
        selection={
            "prompt": "Choose 1 card",
            "source": None,
            "min": 1,
            "max": 1,
            "candidates": ["card-opt-1"],
            "selected": [],
            "offer_ref": "offer-card-1",
        },
        objects={"card-opt-1": card_a},
        descriptions={"card-opt-1": "Deal 9 damage. Draw 1 card."},
    )
    rendered_mand = _render_reply(mandatory, {})
    assert 'SELECTION ACTIVE (use {"kind":"select","refs":[...]}): min=1 max=1' in rendered_mand
    assert "to skip/close" not in rendered_mand
    assert "reroll_card_reward" not in rendered_mand
    assert "ACTIONS" not in rendered_mand

    # Non-matching offer_ref or mismatched candidates must not tag an unrelated can_reroll offer,
    # and a missing min must not advertise select [].
    unrelated_by_ref = _base_run_payload(
        offers=[
            {
                "ref": "offer-card-1",
                "kind": "card",
                "contents": ["card-opt-1"],
                "actions": ["act-open-card"],
                "requires_selection": True,
                "can_reroll": True,
            }
        ],
        actions=[
            {
                "ref": "act-open-card",
                "label": "Choose a Card",
                "enabled": True,
                "subject": "offer-card-1",
            }
        ],
        selection={
            "prompt": "Choose a deck card to upgrade",
            "source": None,
            "max": 1,
            "candidates": ["card-1"],
            "selected": [],
            "offer_ref": "offer-other",
        },
        objects={"card-opt-1": card_a},
        descriptions={"card-opt-1": "Deal 9 damage. Draw 1 card."},
    )
    rendered_unrelated_ref = _render_reply(unrelated_by_ref, {})
    assert "[OPEN IN SELECTION]" not in rendered_unrelated_ref
    assert "reroll_card_reward" not in rendered_unrelated_ref
    assert "to skip/close" not in rendered_unrelated_ref
    assert "act-open-card |" in rendered_unrelated_ref

    mismatched_cands = _base_run_payload(
        offers=[
            {
                "ref": "offer-card-1",
                "kind": "card",
                "contents": ["card-opt-1"],
                "actions": ["act-open-card"],
                "requires_selection": True,
                "can_reroll": True,
            }
        ],
        actions=[
            {
                "ref": "act-open-card",
                "label": "Choose a Card",
                "enabled": True,
                "subject": "offer-card-1",
            }
        ],
        selection={
            "prompt": "Choose a deck card to remove",
            "source": None,
            "min": None,
            "max": 1,
            "candidates": ["card-1"],
            "selected": [],
        },
        objects={"card-opt-1": card_a},
        descriptions={"card-opt-1": "Deal 9 damage. Draw 1 card."},
    )
    rendered_mismatched = _render_reply(mismatched_cands, {})
    assert "[OPEN IN SELECTION]" not in rendered_mismatched
    assert "reroll_card_reward" not in rendered_mismatched
    assert "to skip/close" not in rendered_mismatched
    assert "act-open-card |" in rendered_mismatched


def test_paused_control_unavailable_and_non_ready_control_visibility() -> None:
    paused = _base_run_payload(
        outcome={
            "status": "rejected",
            "reason": {
                "code": "control_unavailable",
                "message": "The game is paused. Use in-game Start first.",
            },
            "suggested_actions": [{"message": "Inspect the current state before deciding again."}],
        }
    )
    out_paused = _render_reply(paused, {})
    assert "CONTROL: PAUSED" in out_paused
    assert "in-game Start" in out_paused
    state_line = next(line for line in out_paused.splitlines() if line.startswith("STATE:"))
    assert "control=ready" in state_line
    assert "paused=true" in state_line

    unavail = _base_run_payload(
        outcome={
            "status": "rejected",
            "reason": {
                "code": "control_unavailable",
                "message": "Control is currently unavailable.",
            },
        }
    )
    out_unavail = _render_reply(unavail, {})
    assert "CONTROL: UNAVAILABLE" in out_unavail
    assert "paused=true" not in out_unavail

    busy_payload = _base_run_payload()
    cast(JsonObj, busy_payload["state"])["control"] = "busy"
    out_busy = _render_reply(busy_payload, {})
    assert "CONTROL: state.control=busy" in out_busy


def test_terminal_state_renders_exact_fields_without_control_warning() -> None:
    terminal_payload: JsonObj = {
        "outcome": {"status": "completed"},
        "location": {
            "game_instance_id": "game-1",
            "run_id": "run-1",
            "node_id": "node-boss",
            "owner": "run",
        },
        "state": {
            "phase": "terminal",
            "screen": "run_complete",
            "control": "unavailable",
            "result": "victory",
            "last_observed_turn": 7,
            "progress": {
                "acts": 3,
                "act": 3,
                "floor": 51,
                "position": "boss",
                "room_type": "boss",
                "bosses_left": 0,
            },
            "player": {
                "name": "Ironclad",
                "definition_id": "CHARACTER.IRONCLAD",
                "hp": 42,
                "max_hp": 80,
                "gold": 120,
                "potion_slot_count": 3,
                "empty_potion_slot_count": 3,
            },
            "relics": [],
            "potions": [],
            "deck": ["card-1"],
            "actions": [],
            "selection": None,
            "enemies": [],
        },
        "objects": {
            "card-1": {
                "kind": "card",
                "definition_id": "CARD.STRIKE_IRONCLAD",
                "name": "Strike",
                "upgrades": 1,
                "card_type": "attack",
                "card_pool": "ironclad",
                "rarity": "basic",
                "is_upgradable": False,
                "is_removable": True,
                "keywords": [],
                "should_retain_this_turn": False,
                "exhaust_on_next_play": False,
                "has_turn_end_in_hand_effect": False,
                "enchantment": None,
                "affliction": None,
                "cost": {"energy": 1},
            }
        },
        "descriptions": {"card-1": "Deal 9 damage."},
        "modifier_descriptions": {},
        "upgrades": {},
        "generated": {},
        "mechanisms": [],
    }
    rendered = _render_reply(terminal_payload, {})
    state_line = next(line for line in rendered.splitlines() if line.startswith("STATE:"))
    assert "phase=terminal" in state_line
    assert "control=unavailable" in state_line
    assert "screen=run_complete" in state_line
    assert "result=victory" in state_line
    assert "last_turn=7" in state_line
    assert "CONTROL:" not in rendered
    assert "Strike+1 (CARD.STRIKE_IRONCLAD)" in rendered


def test_actionable_sections_render_before_mechanisms_and_no_mechanisms_preserves_unseen(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = _base_run_payload(
        screen="shop",
        room_type="shop",
        offers=[
            {
                "ref": "offer-1",
                "kind": "card",
                "price": 75,
                "contents": ["card-1"],
                "actions": ["act-buy"],
            }
        ],
        actions=[
            {"ref": "act-buy", "label": "Buy Strike", "enabled": True, "subject": "offer-1"},
            {"ref": "act-leave", "label": "Leave", "enabled": True, "operation": "leave_shop"},
        ],
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "EVENT.SHOP_RULE",
                "name": "Shop Rule",
                "text": "Very long shop rule text " * 20,
                "owner": "event",
            }
        ],
    )
    payload["map"] = {
        "bosses": [{"name": "Act Boss", "definition_id": "ENCOUNTER.BOSS_LONG"}],
        "nodes": [{"position": "map:1:0", "room_type": "shop", "children": ["map:2:0"]}],
        "legal_destinations": ["map:2:0"],
    }
    cache: JsonObj = {}
    rendered = _render_reply(payload, cache, full=True)
    assert rendered.index("OFFERS:") < rendered.index("ACTIONS:")
    assert rendered.index("ACTIONS:") < rendered.index("Map:")
    assert rendered.index("Map:") < rendered.index("DECK (")
    assert rendered.index("DECK (") < rendered.index("MECHANISMS (new):")

    # --no-mechanisms omits MECHANISMS without marking them seen in session cache.
    server, url, _requests_log = _start_fake_server([payload, payload])

    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)
    try:
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "nomech", "--no-mechanisms", "state", "run"],
        )
        assert _cli_main() == 0
        out1 = capsys.readouterr().out
        assert "MECHANISMS: omitted (1 new;" in out1
        assert "Very long shop rule text" not in out1
        assert "ACTIONS:" in out1

        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "nomech", "state", "run"],
        )
        assert _cli_main() == 0
        out2 = capsys.readouterr().out
        assert "MECHANISMS (new):" in out2
        assert "Very long shop rule text" in out2
    finally:
        server.shutdown()


def test_auto_proceeds_after_explicit_card_reward_skip_with_strict_guardrails(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    card_offer: JsonObj = {
        "ref": "offer-card-1",
        "kind": "card",
        "requires_selection": True,
        "contents": ["card-1"],
        "actions": ["act-card-1"],
    }
    card_act: JsonObj = {
        "ref": "act-card-1",
        "label": "Choose a Card",
        "enabled": True,
        "subject": "offer-card-1",
    }
    proceed_act: JsonObj = {
        "ref": "act-proceed",
        "label": "Skip",
        "enabled": True,
        "operation": "proceed",
    }
    rewards_open_sel = _base_run_payload(
        offers=[card_offer],
        actions=[card_act, proceed_act],
        selection={
            "prompt": "Choose a card",
            "source": None,
            "min": 0,
            "max": 1,
            "candidates": ["card-1"],
            "selected": [],
            "offer_ref": "offer-card-1",
        },
    )
    rewards_after_skip = _base_run_payload(
        offers=[card_offer],
        actions=[card_act, proceed_act],
        selection=None,
    )
    map_after_proceed = _base_run_payload(
        screen="map",
        offers=[],
        actions=[
            {"ref": "m1", "label": "Left", "enabled": True, "destination": "map:2:0"},
            {"ref": "m2", "label": "Right", "enabled": True, "destination": "map:2:1"},
        ],
    )
    map_after_proceed["map"] = {
        "bosses": [],
        "nodes": [],
        "legal_destinations": ["map:2:0", "map:2:1"],
    }

    # 1. Open selection observed -> explicit select [] with --auto clicks proceed in same call.
    server, url, requests_log = _start_fake_server(
        [rewards_open_sel, rewards_after_skip, map_after_proceed]
    )
    try:
        assert (
            _cmd_call(
                url, "run_inspect", '{"area":"state"}', session="skip1", full=False, raw=False
            )
            == 0
        )
        capsys.readouterr()

        rc = _cmd_call(
            url,
            "run_act",
            '{"steps":[{"kind":"select","refs":[]}]}',
            session="skip1",
            full=False,
            raw=False,
            auto=True,
        )
        assert rc == 0
        out = capsys.readouterr().out
        assert "AUTO_ADVANCED:" in out
        assert "proceed after card skip: Skip" in out
        assert "screen=map" in out
        assert requests_log == [
            ("/tools/run_inspect", {"area": "state"}),
            ("/tools/run_act", {"steps": [{"kind": "select", "refs": []}]}),
            ("/tools/run_act", {"steps": [{"kind": "interact", "action": "act-proceed"}]}),
        ]
    finally:
        server.shutdown()

    # 2. Guardrail: NEVER auto-proceed when an unclaimed potion (e.g. full belt) remains.
    with_unclaimed_potion = _base_run_payload(
        empty_potions=0,
        offers=[
            card_offer,
            {
                "ref": "offer-pot",
                "kind": "potion",
                "contents": ["pot-1"],
                "actions": ["act-pot"],
            },
        ],
        actions=[
            card_act,
            {"ref": "act-pot", "label": "Potion", "enabled": True, "subject": "offer-pot"},
            proceed_act,
        ],
    )
    assert (
        _next_auto(
            with_unclaimed_potion,
            opened_shops=set(),
            opened_card_offers={"game-1:run-1:node-1:offer-card-1"},
            allow_stateful_auto=True,
            skip_card_open=True,
        )
        is None
    )

    # 3. Guardrail: NEVER auto-proceed when a second card reward (Prayer Wheel) remains—
    # even if BOTH card offers were previously opened in opened_card_offers!
    with_second_card = _base_run_payload(
        offers=[
            card_offer,
            {
                "ref": "offer-card-2",
                "kind": "card",
                "requires_selection": True,
                "contents": ["card-1"],
                "actions": ["act-card-2"],
            },
        ],
        actions=[
            card_act,
            {
                "ref": "act-card-2",
                "label": "Choose a Card",
                "enabled": True,
                "subject": "offer-card-2",
            },
            proceed_act,
        ],
    )
    assert (
        _next_auto(
            with_second_card,
            opened_shops=set(),
            opened_card_offers={"game-1:run-1:node-1:offer-card-1"},
            allow_stateful_auto=True,
            skip_card_open=True,
        )
        is None
    )
    assert (
        _next_auto(
            with_second_card,
            opened_shops=set(),
            opened_card_offers={
                "game-1:run-1:node-1:offer-card-1",
                "game-1:run-1:node-1:offer-card-2",
            },
            allow_stateful_auto=True,
            skip_card_open=True,
        )
        is None
    )

    # 3b. Guardrail: NEVER auto-proceed when an extra non-offer enabled action exists.
    with_extra_action = _base_run_payload(
        offers=[card_offer],
        actions=[
            card_act,
            {"ref": "act-extra", "label": "Special", "enabled": True},
            proceed_act,
        ],
    )
    assert (
        _next_auto(
            with_extra_action,
            opened_shops=set(),
            opened_card_offers={"game-1:run-1:node-1:offer-card-1"},
            allow_stateful_auto=True,
            skip_card_open=True,
        )
        is None
    )

    # 4. Guardrail: plain state inspect (skip_card_open=False) must not auto-proceed,
    # and combat_act with an empty select must not set skip_card_open for post-battle rewards.
    assert (
        _next_auto(
            rewards_after_skip,
            opened_shops=set(),
            opened_card_offers={"game-1:run-1:node-1:offer-card-1"},
            allow_stateful_auto=True,
            skip_card_open=False,
        )
        is None
    )
    parsed_flags = cast(Callable[..., tuple[bool, bool, set[str]]], _NS["_parsed_arg_flags"])
    assert parsed_flags("combat_act", '{"steps":[{"kind":"select","refs":[]}]}') == (
        False,
        False,
        set(),
    )
    assert parsed_flags("run_act", '{"steps":[{"kind":"select","refs":[]}]}') == (
        False,
        True,
        set(),
    )


def test_auto_advances_architect_single_option_epilogue_and_guards_real_events() -> None:
    def _event_payload(
        *,
        event_id: str,
        act: int = 3,
        bosses_left: int = 0,
        act_did: str | None = "ACT.GLORY",
        actions: Sequence[Mapping[str, object]],
    ) -> JsonObj:
        payload = _base_run_payload(
            act=act,
            floor=49,
            room_type="event",
            screen="event",
            actions=actions,
        )
        state = cast(JsonObj, payload["state"])
        prog = cast(JsonObj, state["progress"])
        prog["bosses_left"] = bosses_left
        if act_did is not None:
            prog["definition_id"] = act_did
        state["event"] = {
            "ref": "ev-1",
            "definition_id": event_id,
            "name": "The Architect" if event_id == "EVENT.THE_ARCHITECT" else "Real Event",
            "ancient": False,
        }
        return payload

    arch_page = _event_payload(
        event_id="EVENT.THE_ARCHITECT",
        actions=[{"ref": "act-cont", "label": "Continue", "enabled": True, "subject": "opt-1"}],
    )
    step = _next_auto(
        arch_page,
        opened_shops=set(),
        opened_card_offers=set(),
        allow_stateful_auto=True,
        skip_card_open=False,
    )
    assert step is not None
    assert step[0] == {"kind": "interact", "action": "act-cont"}
    assert "architect epilogue" in step[1]

    # Guardrail: normal gameplay event with 1 enabled option must NEVER auto-click.
    normal_event = _event_payload(
        event_id="EVENT.MYSTERIOUS_SHRINE",
        act=1,
        bosses_left=1,
        act_did="ACT.OVERGROWTH",
        actions=[{"ref": "act-only", "label": "Accept", "enabled": True, "subject": "opt-1"}],
    )
    assert (
        _next_auto(
            normal_event,
            opened_shops=set(),
            opened_card_offers=set(),
            allow_stateful_auto=True,
            skip_card_open=False,
        )
        is None
    )

    # Guardrail: Architect with >1 enabled option or non-zero bosses_left must NOT auto-click.
    arch_two_opts = _event_payload(
        event_id="EVENT.THE_ARCHITECT",
        actions=[
            {"ref": "act-1", "label": "A", "enabled": True},
            {"ref": "act-2", "label": "B", "enabled": True},
        ],
    )
    assert (
        _next_auto(
            arch_two_opts,
            opened_shops=set(),
            opened_card_offers=set(),
            allow_stateful_auto=True,
            skip_card_open=False,
        )
        is None
    )
    arch_boss_left = _event_payload(
        event_id="EVENT.THE_ARCHITECT",
        bosses_left=1,
        actions=[{"ref": "act-cont", "label": "Continue", "enabled": True}],
    )
    assert (
        _next_auto(
            arch_boss_left,
            opened_shops=set(),
            opened_card_offers=set(),
            allow_stateful_auto=True,
            skip_card_open=False,
        )
        is None
    )

    # Guardrail: Architect missing act definition_id, wrong act, or priced option must NOT click.
    for bad_arch in (
        _event_payload(
            event_id="EVENT.THE_ARCHITECT",
            act_did=None,
            actions=[{"ref": "act-cont", "label": "Continue", "enabled": True}],
        ),
        _event_payload(
            event_id="EVENT.THE_ARCHITECT",
            act=2,
            actions=[{"ref": "act-cont", "label": "Continue", "enabled": True}],
        ),
        _event_payload(
            event_id="EVENT.THE_ARCHITECT",
            actions=[
                {"ref": "act-cont", "label": "Pay", "enabled": True, "cost": {"gold": 50}},
            ],
        ),
    ):
        assert (
            _next_auto(
                bad_arch,
                opened_shops=set(),
                opened_card_offers=set(),
                allow_stateful_auto=True,
                skip_card_open=False,
            )
            is None
        )


def test_rotate_recommended_differentiates_combat_and_run_sessions() -> None:
    run_payload = _base_run_payload()
    combat_payload = _combat_payload()

    # Run session at 24 and 59 calls does NOT emit ROTATE_RECOMMENDED; at 60 it does.
    run_cache_24: JsonObj = {"calls": 23}
    out_run_24 = _render_reply(run_payload, run_cache_24, tool_name="run_act", handoff_trim=True)
    assert "session_calls=24" in out_run_24
    assert "ROTATE_RECOMMENDED" not in out_run_24

    run_cache_59: JsonObj = {"calls": 58}
    out_run_59 = _render_reply(
        run_payload, run_cache_59, tool_name="run_inspect", handoff_trim=True
    )
    assert "session_calls=59" in out_run_59
    assert "ROTATE_RECOMMENDED" not in out_run_59

    out_run_60 = _render_reply(run_payload, run_cache_59, tool_name="run_act", handoff_trim=True)
    assert "session_calls=60" in out_run_60
    assert "ROTATE_RECOMMENDED" in out_run_60

    # Combat session (including combat_act exiting to phase=run) emits ROTATE_RECOMMENDED at 48.
    combat_cache_47: JsonObj = {"calls": 46}
    out_combat_47 = _render_reply(
        combat_payload, combat_cache_47, tool_name="combat_act", handoff_trim=True
    )
    assert "session_calls=47" in out_combat_47
    assert "ROTATE_RECOMMENDED" not in out_combat_47

    combat_cache: JsonObj = {"calls": 47}
    out_combat_48 = _render_reply(
        combat_payload, combat_cache, tool_name="combat_act", handoff_trim=True
    )
    assert "session_calls=48" in out_combat_48
    assert "ROTATE_RECOMMENDED" in out_combat_48

    combat_exit_cache: JsonObj = {"calls": 47}
    out_combat_exit = _render_reply(
        run_payload, combat_exit_cache, tool_name="combat_act", handoff_trim=True
    )
    assert "session_calls=48" in out_combat_exit
    assert "ROTATE_RECOMMENDED" in out_combat_exit


def test_run_notes_local_prevalidation_rejects_before_http(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)
    ok_reply = _base_run_payload()
    server, url, requests_log = _start_fake_server([ok_reply, ok_reply])
    try:
        # Plan > 300 chars rejected locally with exact length message and zero HTTP calls.
        long_plan = "a" * 342
        rc = _cmd_call(
            url,
            "run_notes",
            json.dumps({"mode": "write", "plan": long_plan}),
            session="notes",
            full=False,
            raw=False,
        )
        assert rc == 2
        err = capsys.readouterr().err
        assert "run_notes rejected locally: plan is 342 chars (max 300)" in err
        assert requests_log == []

        # Core > 5 items, duplicates, summary, empty write, and run_act.notes all rejected locally.
        bad_cases = [
            (
                "run_notes",
                {"mode": "write", "core": [f"CARD.A{i}" for i in range(6)]},
                "core has 6 items (max 5)",
            ),
            (
                "run_notes",
                {"mode": "write", "core": ["CARD.A", "CARD.A"]},
                "core entries must be distinct",
            ),
            (
                "run_notes",
                {"mode": "write", "core": [""]},
                "core entries must be non-empty strings",
            ),
            (
                "run_notes",
                {"mode": "write", "plan": "ok", "summary": "nope"},
                "summary is not allowed in external mode",
            ),
            (
                "run_notes",
                {"mode": "write"},
                "supply at least one of core, plan, or other",
            ),
            (
                "run_act",
                {"steps": [{"kind": "interact", "action": "a1"}], "notes": {"plan": "x" * 301}},
                "plan is 301 chars (max 300)",
            ),
        ]
        for tool_name, body, expected_msg in bad_cases:
            rc_bad = _cmd_call(
                url,
                tool_name,
                json.dumps(body),
                session="notes",
                full=False,
                raw=False,
            )
            assert rc_bad == 2
            assert expected_msg in capsys.readouterr().err

        # Malformed JSON, duplicate keys, and non-object JSON also rejected locally for run_notes.
        for raw_bad, expected_err in (
            ('{"mode":"write","plan":"a","plan":"b"}', "duplicate JSON key"),
            ("{not-json", "invalid JSON"),
            ("[]", "payload must be a JSON object"),
        ):
            rc_raw_bad = _cmd_call(
                url,
                "run_notes",
                raw_bad,
                session="notes",
                full=False,
                raw=False,
            )
            assert rc_raw_bad == 2
            assert expected_err in capsys.readouterr().err
        assert requests_log == []

        # Valid write and read proceed normally over HTTP.
        rc_ok = _cmd_call(
            url,
            "run_notes",
            json.dumps({"mode": "write", "core": ["CARD.A"], "plan": "p" * 300}),
            session="notes",
            full=False,
            raw=False,
        )
        assert rc_ok == 0
        capsys.readouterr()
        rc_read = _cmd_call(
            url,
            "run_notes",
            '{"mode":"read"}',
            session="notes",
            full=False,
            raw=False,
        )
        assert rc_read == 0
        capsys.readouterr()
        assert len(requests_log) == 2
    finally:
        server.shutdown()


def test_render_reply_guidance_dedup_orbs_deck_stats_branches_and_shop_review() -> None:
    payload = _base_run_payload(
        screen="shop",
        outcome={
            "status": "rejected",
            "reason": {"code": "shop_review_required", "message": "Shop review."},
        },
        objects={
            "card-star": {
                "kind": "card",
                "definition_id": "CARD.GAMMA_BLAST",
                "name": "Gamma Blast",
                "upgrades": 0,
                "card_type": "attack",
                "card_pool": "regent",
                "rarity": "uncommon",
                "is_upgradable": True,
                "is_removable": True,
                "keywords": [],
                "should_retain_this_turn": False,
                "exhaust_on_next_play": False,
                "has_turn_end_in_hand_effect": False,
                "enchantment": None,
                "affliction": None,
                "cost": {"energy": 0, "stars": 3},
                "playable": True,
                "previews": [],
            },
            "card-zero": {
                "kind": "card",
                "definition_id": "CARD.ANGER",
                "name": "Anger",
                "upgrades": 0,
                "card_type": "attack",
                "card_pool": "ironclad",
                "rarity": "common",
                "is_upgradable": True,
                "is_removable": True,
                "keywords": [],
                "should_retain_this_turn": False,
                "exhaust_on_next_play": False,
                "has_turn_end_in_hand_effect": False,
                "enchantment": None,
                "affliction": None,
                "cost": {"energy": 0, "stars": "none"},
                "playable": True,
                "previews": [],
            },
        },
    )
    state = cast(JsonObj, payload["state"])
    state["deck"] = ["card-1", "card-star", "card-zero"]
    payload["run_rules"] = {"ascension": 10, "rules": []}
    payload["encounter"] = {"name": "The Kin", "definition_id": "ENCOUNTER.THE_KIN_BOSS"}
    payload["guidance"] = [
        {"id": "guides/boss/the-kin", "name": "ENCOUNTER.THE_KIN_BOSS", "body": "Kill leader fast."}
    ]
    payload["map"] = {
        "bosses": [{"name": "The Kin", "definition_id": "ENCOUNTER.THE_KIN_BOSS"}],
        "elite_pool": [],
        "legal_destinations": ["map:1:0", "map:1:1"],
        "nodes": [
            {"position": "map:1:0", "room_type": "restsite", "children": ["map:2:0"]},
            {"position": "map:2:0", "room_type": "elite", "children": []},
            {"position": "map:1:1", "room_type": "shop", "children": []},
        ],
    }
    payload["data"] = {
        "triggers": ["skipped_curse_removal"],
        "gold": 200,
        "gold_after": 140,
    }
    cache: JsonObj = {}
    first = _render_reply(payload, cache, full=False, tool_name="run_inspect")
    assert "asc=10" in first
    assert "encounter=The Kin(ENCOUNTER.THE_KIN_BOSS)" in first
    assert (
        "branch map:1:0 [restsite] -> elites=[1,1] rests=[1,1] shops=[0,0] "
        "rest_before_first_elite=true" in first
    )
    assert (
        "branch map:1:1 [shop] -> elites=[0,0] rests=[0,0] shops=[1,1] "
        "rest_before_first_elite=null" in first
    )
    assert "GUIDANCE (new):" in first
    assert "[guides/boss/the-kin] ENCOUNTER.THE_KIN_BOSS: Kill leader fast." in first
    assert "DECK_STATS: total=3 (A=3 S=0 P=0) avg_cost=0.33 zero_cost=1 first_pass=~0.6T" in first
    assert "SHOP_REVIEW: triggers=[skipped_curse_removal] gold=200->140" in first

    second = _render_reply(payload, cache, full=False, tool_name="run_inspect")
    assert "GUIDANCE (new):" not in second

    # Combat orbs summary projection (filled/empty/next_evoke/passive_totals)
    combat_payload: JsonObj = {
        "outcome": {"status": "completed"},
        "location": {
            "game_instance_id": "game-1",
            "run_id": "run-1",
            "node_id": "node-c1",
            "owner": "combat",
        },
        "state": {
            "phase": "combat",
            "screen": "combat",
            "control": "ready",
            "progress": {
                "acts": 3,
                "act": 1,
                "floor": 5,
                "position": "map:4:0",
                "room_type": "monster",
            },
            "player": {
                "name": "Defect",
                "definition_id": "CHARACTER.DEFECT",
                "hp": 60,
                "max_hp": 75,
                "gold": 50,
                "potion_slot_count": 2,
                "empty_potion_slot_count": 2,
                "block": 0,
                "resources": {"energy": 3},
                "powers": [],
            },
            "orbs": {
                "capacity": 2,
                "slots": [
                    {"name": "Frost", "definition_id": "ORB.FROST_ORB", "passive": 5, "evoke": 8},
                    {"name": "Frost", "definition_id": "ORB.FROST_ORB", "passive": 5, "evoke": 8},
                ],
            },
            "relics": [],
            "potions": [],
            "enemies": [],
            "piles": {"hand": [], "draw": [], "discard": [], "exhaust": []},
            "actions": [],
            "selection": None,
            "turn": 1,
        },
        "objects": {},
        "descriptions": {},
        "modifier_descriptions": {},
        "upgrades": {},
        "generated": {},
        "mechanisms": [],
    }
    rendered_combat = _render_reply(combat_payload, {}, full=True, tool_name="combat_inspect")
    assert (
        "filled=2/2, empty=0, next_evoke=Frost(ORB.FROST_ORB)(p=5,e=8), passive_totals=(Frost=10)"
        in rendered_combat
    )


def test_cli_act_steps_alias_notes_ref_typo_and_url_isolated_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    payload_a = _base_run_payload()
    payload_b = _base_run_payload()
    server, url, requests_log = _start_fake_server([payload_a, payload_a, payload_a])
    server_b, url_b, _reqs_b = _start_fake_server([payload_b, payload_b])
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    try:
        # 1) --steps alias + --notes works cleanly
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "act",
                "run",
                "--steps",
                '[{"kind":"interact","action":"act-1"}]',
                "--notes",
                '{"plan":"Beat boss"}',
                "--reason",
                "advance",
            ],
        )
        assert _cli_main() == 0
        capsys.readouterr()
        assert requests_log == [
            (
                "/tools/run_act",
                {
                    "steps": [{"kind": "interact", "action": "act-1"}],
                    "reason": "advance",
                    "notes": {"plan": "Beat boss"},
                },
            )
        ]

        # 2) Common typo "ref" instead of "card" fails locally with actionable hint
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "act",
                "combat",
                '[{"kind":"play_card","ref":"c1"}]',
            ],
        )
        assert _cli_main() == 2
        assert 'use "card" instead of "ref"' in capsys.readouterr().err

        # 3) Two concurrent HTTP backends sharing the same --session keep isolated caches
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "shared-game", "state", "run"],
        )
        assert _cli_main() == 0
        out_a1 = capsys.readouterr().out
        assert "session_calls=1" in out_a1
        assert "RELICS:" in out_a1

        # Second call to server A increments session_calls to 2 and deduplicates relics.
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "shared-game", "state", "run"],
        )
        assert _cli_main() == 0
        out_a2 = capsys.readouterr().out
        assert "session_calls=2" in out_a2
        assert "RELICS: unchanged" in out_a2

        # First call to server B with the SAME --session starts fresh at session_calls=1!
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url_b, "--session", "shared-game", "state", "run"],
        )
        assert _cli_main() == 0
        out_b1 = capsys.readouterr().out
        assert "session_calls=1" in out_b1
        assert "RELICS:" in out_b1
        assert "RELICS: unchanged" not in out_b1
    finally:
        server.shutdown()
        server_b.shutdown()


def test_handoff_cross_phase_preserves_relic_and_potion_baselines() -> None:
    # Combat session: Fight 1 has used_this_combat=True; combat_exit (phase=run) has False;
    # Fight 2 Turn 1 has used_this_combat=True again -> MUST NOT spam RELICS (updated).
    fight1 = _combat_payload()
    cast(JsonObj, cast(JsonObj, fight1["objects"])["relic-1"])["used_this_combat"] = True
    cast(JsonObj, fight1["state"])["potions"] = ["pot-1"]
    cast(JsonObj, fight1["objects"])["pot-1"] = {
        "kind": "potion",
        "definition_id": "POTION.FIRE_POTION",
        "name": "Fire Potion",
        "usable": True,
        "needs_target": True,
        "target_type": "any_enemy",
        "usage": "combat_only",
    }
    cast(JsonObj, fight1["descriptions"])["pot-1"] = "Deal 20 damage."

    exit_run = _base_run_payload()
    cast(JsonObj, cast(JsonObj, exit_run["objects"])["relic-1"])["used_this_combat"] = False
    cast(JsonObj, exit_run["state"])["potions"] = ["pot-1"]
    cast(JsonObj, exit_run["objects"])["pot-1"] = {
        "kind": "potion",
        "definition_id": "POTION.FIRE_POTION",
        "name": "Fire Potion",
        "usable": False,
        "needs_target": True,
        "target_type": "any_enemy",
        "usage": "combat_only",
    }
    cast(JsonObj, exit_run["descriptions"])["pot-1"] = "Deal 20 damage."

    combat_cache: JsonObj = {}
    out_f1 = _render_reply(fight1, combat_cache, tool_name="combat_inspect", handoff_trim=True)
    assert "RELICS:" in out_f1
    relics_snapshot = json.dumps(combat_cache["relics"], sort_keys=True)

    out_exit = _render_reply(exit_run, combat_cache, tool_name="combat_act", handoff_trim=True)
    assert "RELICS: 1 (handoff trimmed)" in out_exit
    assert "RELICS (updated" not in out_exit
    assert "POTIONS: [pot-1=Fire Potion]" in out_exit
    assert json.dumps(combat_cache["relics"], sort_keys=True) == relics_snapshot

    out_f2 = _render_reply(fight1, combat_cache, tool_name="combat_inspect", handoff_trim=True)
    assert "RELICS: unchanged (1)" in out_f2
    assert "RELICS (updated" not in out_f2

    # Mirror for Run session entering combat and resuming Run afterward.
    run_cache: JsonObj = {}
    _render_reply(exit_run, run_cache, tool_name="run_inspect", handoff_trim=True)
    run_relics_snapshot = json.dumps(run_cache["relics"], sort_keys=True)
    out_enter = _render_reply(fight1, run_cache, tool_name="run_act", handoff_trim=True)
    assert "RELICS: 1 (handoff trimmed)" in out_enter
    assert "COMBAT_ENTERED:" in out_enter
    assert json.dumps(run_cache["relics"], sort_keys=True) == run_relics_snapshot
    out_resume = _render_reply(exit_run, run_cache, tool_name="run_inspect", handoff_trim=True)
    assert "RELICS: unchanged (1)" in out_resume


def test_slimming_trims_hand_dedup_piles_orbs_map_intents_mechanisms_and_costs() -> None:
    combat = _combat_payload(
        mechanisms=[
            {
                "kind": "relic",
                "definition_id": "RELIC.BURNING_BLOOD",
                "name": "Burning Blood",
                "text": "At the end of combat, heal 6 HP.",
                "owner": "relic-1",
            },
            {
                "kind": "other",
                "definition_id": "RELIC.BURNING_BLOOD",
                "name": "Burning Blood",
                "text": "Mechanical breakdown: heals after victory.",
                "owner": "relic-1",
            },
            {
                "kind": "other",
                "definition_id": "MONSTER.CULTIST",
                "name": "Cultist",
                "text": "First move: INCANTATION",
                "owner": "enemy-1",
            },
        ]
    )
    state = cast(JsonObj, combat["state"])
    objects = cast(JsonObj, combat["objects"])
    descriptions = cast(JsonObj, combat["descriptions"])
    # 1. Duplicate cards in HAND (strike-1, strike-2) + star-cost card + 3x in PILE.DRAW
    objects["card-2"] = dict(cast(JsonObj, objects["card-1"]))
    objects["card-star"] = {
        **cast(JsonObj, objects["card-1"]),
        "definition_id": "CARD.STAR_STRIKE",
        "name": "Star Strike",
        "cost": {"energy": 1, "stars": 2},
    }
    objects["card-d1"] = dict(cast(JsonObj, objects["card-1"]))
    objects["card-d2"] = dict(cast(JsonObj, objects["card-1"]))
    objects["card-d3"] = dict(cast(JsonObj, objects["card-1"]))
    descriptions["card-2"] = "Deal 6 damage."
    descriptions["card-star"] = "Deal 12 damage."
    descriptions["card-d1"] = "Deal 6 damage."
    descriptions["card-d2"] = "Deal 6 damage."
    descriptions["card-d3"] = "Deal 6 damage."
    state["piles"] = {
        "hand": ["card-1", "card-2", "card-star"],
        "draw": ["card-d1", "card-d2", "card-d3"],
        "discard": [],
        "exhaust": [],
        "other": [],
    }
    # 2. ORBS with cap=0 and empty slots -> omitted
    state["orbs"] = {"capacity": 0, "slots": []}
    # 3. MAP attached during combat -> omitted on normal state render, kept on force_map_topology
    combat["map"] = {
        "bosses": [{"name": "Boss", "definition_id": "ENCOUNTER.BOSS"}],
        "nodes": [{"position": "map:0:0", "room_type": "monster", "children": []}],
        "legal_destinations": [],
    }
    # 4. Enemy intents: standard attack/defend/stun/sleep omit boilerplate; buff/debuff keep desc.
    state["enemies"] = [
        {
            "ref": "enemy-1",
            "name": "Cultist",
            "definition_id": "MONSTER.CULTIST",
            "hp": 48,
            "max_hp": 48,
            "block": 0,
            "hp_display": "numeric",
            "powers": [],
            "intents": [
                {
                    "type": "attack",
                    "damage_per_hit": 6,
                    "hits": 2,
                    "description": "This enemy intends to attack for 6x2 damage.",
                },
                {
                    "type": "defend",
                    "description": "This enemy intends to block.",
                },
                {
                    "type": "buff",
                    "description": "Gains 3 Ritual.",
                },
            ],
        }
    ]

    cache: JsonObj = {}
    out = _render_reply(combat, cache, tool_name="combat_inspect")
    hand_section = out[out.index("HAND (") : out.index("PILE.DRAW")]
    # Duplicate hand card omits repeated text; distinct star card shows 1E,2S and its text.
    assert hand_section.count('"Deal 6 damage."') == 1
    assert "card-1 | Strike (CARD.STRIKE_IRONCLAD) [attack 1E]" in hand_section
    assert "card-star | Star Strike (CARD.STAR_STRIKE) [attack 1E,2S]" in hand_section
    # Same combat next turn omits verbatim-identical hand text, but re-emits when live text changes.
    out_next = _render_reply(combat, cache, tool_name="combat_act")
    hand_section_next = out_next[out_next.index("HAND (") : out_next.index("PILE.DRAW")]
    assert hand_section_next.count('"Deal 6 damage."') == 0
    combat_buffed = json.loads(json.dumps(combat))
    combat_buffed["descriptions"]["card-1"] = "Deal 9 damage."
    combat_buffed["descriptions"]["card-2"] = "Deal 9 damage."
    out_buffed = _render_reply(combat_buffed, cache, tool_name="combat_act")
    hand_section_buffed = out_buffed[out_buffed.index("HAND (") : out_buffed.index("PILE.DRAW")]
    assert hand_section_buffed.count('"Deal 9 damage."') == 1
    # PILE.DRAW uses 3x count without [card-d1,card-d2,card-d3].
    assert "PILE.DRAW (3): 3x Strike(1E)" in out
    assert "card-d1" not in out
    # ORBS omitted when cap=0 & empty.
    assert "ORBS" not in out
    # MAP omitted in combat unless forced.
    assert "Map:" not in out
    assert "MAP:" not in out
    out_map = _render_reply(combat, {}, tool_name="combat_inspect", force_map_topology=True)
    assert "Map: bosses=[Boss(ENCOUNTER.BOSS)]" in out_map
    # Standard intents omit boilerplate, buff keeps description.
    assert 'intent=[attack 6x2; defend; buff "Gains 3 Ritual."]' in out
    # Exact tooltip duplicate [relic] Burning Blood is skipped; distinct Mod-extracted [other]
    # rule and active enemy MONSTER mechanism are kept.
    assert "[relic] Burning Blood" not in out
    assert "[other] Burning Blood(RELIC.BURNING_BLOOD)" in out
    assert "Mechanical breakdown: heals after victory." in out
    assert "[other] Cultist(MONSTER.CULTIST)" in out

    # 5. Map topo_hash ignores dynamic odds and emits 1-line unknown_odds when odds change.
    run_map = _base_run_payload()
    run_map["map"] = {
        "bosses": [{"name": "Boss", "definition_id": "ENCOUNTER.BOSS"}],
        "nodes": [
            {
                "position": "map:1:0",
                "room_type": "unknown",
                "children": ["map:2:0"],
                "odds": {"monster": 0.1, "shop": 0.03},
            }
        ],
        "legal_destinations": ["map:1:0"],
    }
    map_cache: JsonObj = {}
    m1 = _render_reply(run_map, map_cache, tool_name="run_inspect")
    assert "nodes: map:1:0:unknown->[map:2:0]" in m1
    assert "unknown_odds={mon:0.1,shop:0.03}" in m1

    run_map2 = json.loads(json.dumps(run_map))
    run_map2["map"]["nodes"][0]["odds"] = {"monster": 0.2, "shop": 0.06}
    m2 = _render_reply(run_map2, map_cache, tool_name="run_act")
    assert "MAP: unchanged topology;" in m2
    assert "nodes:" not in m2
    assert "unknown_odds={mon:0.2,shop:0.06}" in m2

    # Unchanged odds on next call does not repeat unknown_odds line.
    m3 = _render_reply(run_map2, map_cache, tool_name="run_act")
    assert "MAP: unchanged topology;" in m3
    assert "unknown_odds=" not in m3


def test_atomic_cache_auto_guidance_act_change_and_relay_calls(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # 1. Atomic cache write leaves no temporary files behind.
    save_cache = cast(Callable[..., None], _NS["_save_cache"])
    save_cache("atomic", {"calls": 3})
    assert json.loads((tmp_path / "atomic.json").read_text(encoding="utf-8")) == {"calls": 3}
    assert [p.name for p in tmp_path.iterdir()] == ["atomic.json"]

    # 2. Intermediate --auto steps send ?guidance=0, final settled step omits it.
    rewards_two = _base_run_payload(
        offers=[
            {"ref": "o-gold", "kind": "gold", "actions": ["a-gold"], "contents": []},
            {
                "ref": "o-card",
                "kind": "card",
                "requires_selection": True,
                "actions": ["a-card"],
                "contents": ["card-1"],
            },
        ],
        actions=[
            {"ref": "a-gold", "label": "Gold", "enabled": True, "subject": "o-gold"},
            {"ref": "a-card", "label": "Card", "enabled": True, "subject": "o-card"},
        ],
    )
    rewards_one_card = _base_run_payload(
        offers=[
            {
                "ref": "o-card",
                "kind": "card",
                "requires_selection": True,
                "actions": ["a-card"],
                "contents": ["card-1"],
            }
        ],
        actions=[{"ref": "a-card", "label": "Card", "enabled": True, "subject": "o-card"}],
    )
    card_sel_open = _base_run_payload(
        offers=[
            {
                "ref": "o-card",
                "kind": "card",
                "requires_selection": True,
                "actions": ["a-card"],
                "contents": ["card-1"],
            }
        ],
        actions=[{"ref": "a-card", "label": "Card", "enabled": True, "subject": "o-card"}],
        selection={
            "prompt": "Choose a card",
            "source": None,
            "min": 0,
            "max": 1,
            "candidates": ["card-1"],
            "selected": [],
            "offer_ref": "o-card",
        },
    )
    server, url, reqs = _start_fake_server([rewards_two, rewards_one_card, card_sel_open])
    try:
        rc = _cmd_call(
            url,
            "run_inspect",
            '{"area":"state"}',
            session="autoguidance",
            full=False,
            raw=False,
            auto=True,
        )
        assert rc == 0
        capsys.readouterr()
        assert [p for p, _ in reqs] == [
            "/tools/run_inspect",
            "/tools/run_act?guidance=0",
            "/tools/run_act",
        ]
    finally:
        server.shutdown()

    # 3. ACT_CHANGED emitted on act increment, and --stop-on-act-change halts --auto at Act 2.
    act1_proceed = _base_run_payload(
        act=1,
        floor=17,
        screen="rewards",
        actions=[{"ref": "a-proc", "label": "Proceed", "enabled": True, "operation": "proceed"}],
    )
    act2_sole_path = _base_run_payload(
        act=2,
        floor=18,
        screen="map",
        actions=[{"ref": "m-act2", "label": "Enter", "enabled": True, "destination": "map:0:0"}],
    )
    act2_sole_path["map"] = {
        "bosses": [],
        "nodes": [],
        "legal_destinations": ["map:0:0"],
    }
    act2_after = _base_run_payload(act=2, floor=19, screen="event")
    server2, url2, reqs2 = _start_fake_server([act1_proceed, act2_sole_path, act2_after])
    try:
        rc2 = _cmd_call(
            url2,
            "run_inspect",
            '{"area":"state"}',
            session="actrelay",
            full=False,
            raw=False,
            auto=True,
            stop_on_act_change=True,
        )
        assert rc2 == 0
        out2 = capsys.readouterr().out
        assert "ACT_CHANGED: 1 -> 2" in out2
        assert "act changed (1 -> 2)" in out2
        # Stopped right after entering Act 2 without taking Act 2's sole map path.
        assert len(reqs2) == 2
    finally:
        server2.shutdown()

    # 4. --relay-calls emits RELAY_RECOMMENDED only on phase=run with selection=None and calls>=N.
    run_plain = _base_run_payload()
    run_sel = _base_run_payload(
        selection={
            "prompt": "Pick",
            "source": None,
            "min": 1,
            "max": 1,
            "candidates": ["card-1"],
            "selected": [],
        }
    )
    combat = _combat_payload()
    assert "RELAY_RECOMMENDED" not in _render_reply(run_plain, {"calls": 33}, relay_calls=35)
    assert "RELAY_RECOMMENDED" in _render_reply(run_plain, {"calls": 34}, relay_calls=35)
    assert "RELAY_RECOMMENDED" not in _render_reply(run_sel, {"calls": 40}, relay_calls=35)
    assert "RELAY_RECOMMENDED" not in _render_reply(combat, {"calls": 40}, relay_calls=35)

    # CLI rejects non-positive --relay-calls.
    monkeypatch.setattr("sys.argv", ["sts2_cli.py", "--relay-calls", "0", "tools"])
    assert _cli_main() == 2
    assert "--relay-calls must be a positive integer" in capsys.readouterr().err


def test_handoff_guidance_mode_auto_fallback_orbs_drop_and_save_cache_cleanup(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # 1. --handoff sends ?guidance=same_role; direct single-agent sends no ?guidance param.
    plain = _base_run_payload()
    server, url, reqs = _start_fake_server([plain, plain])
    try:
        assert (
            _cmd_call(
                url,
                "run_inspect",
                '{"area":"state"}',
                session="hmode",
                full=False,
                raw=False,
                handoff_trim=True,
            )
            == 0
        )
        capsys.readouterr()
        assert (
            _cmd_call(
                url,
                "run_inspect",
                '{"area":"state"}',
                session="dmode",
                full=False,
                raw=False,
                handoff_trim=False,
            )
            == 0
        )
        capsys.readouterr()
        assert [p for p, _ in reqs] == [
            "/tools/run_inspect?guidance=same_role",
            "/tools/run_inspect",
        ]
    finally:
        server.shutdown()

    # 2. _is_intermediate_auto_step narrows out open chest / claim relic / claim chest relic.
    is_inter = cast(Callable[..., bool], _NS["_is_intermediate_auto_step"])
    assert not is_inter(
        plain,
        {"kind": "interact", "action": "a-chest"},
        "open chest: Open",
        opened_card_offers=set(),
        allow_stateful_auto=True,
        skip_card_open=False,
    )
    assert not is_inter(
        plain,
        {"kind": "interact", "action": "a-rel"},
        "claim relic: Relic",
        opened_card_offers=set(),
        allow_stateful_auto=True,
        skip_card_open=False,
    )
    assert not is_inter(
        plain,
        {"kind": "interact", "action": "a-crel"},
        "claim chest relic: Relic",
        opened_card_offers=set(),
        allow_stateful_auto=True,
        skip_card_open=False,
    )

    # 3. Fallback run_inspect merges guidance while preserving outcome if a ?guidance=0 step
    # unexpectedly settles on a completed non-terminal screen.
    gold_and_card = _base_run_payload(
        offers=[
            {"ref": "o-gold", "kind": "gold", "actions": ["a-gold"], "contents": []},
            {
                "ref": "o-card",
                "kind": "card",
                "requires_selection": True,
                "actions": ["a-card"],
                "contents": ["card-1"],
            },
        ],
        actions=[
            {"ref": "a-gold", "label": "Gold", "enabled": True, "subject": "o-gold"},
            {"ref": "a-card", "label": "Card", "enabled": True, "subject": "o-card"},
        ],
    )
    # After claiming gold with ?guidance=0, server unexpectedly settles on a decision selection.
    unexpected_sel = _base_run_payload(
        outcome={"status": "completed", "completed_steps": 1},
        offers=[],
        actions=[],
        selection={
            "prompt": "Choose a card",
            "source": None,
            "min": 1,
            "max": 1,
            "candidates": ["card-1"],
            "selected": [],
        },
    )
    inspect_with_guidance = json.loads(json.dumps(unexpected_sel))
    inspect_with_guidance["outcome"] = {"status": "completed"}
    inspect_with_guidance["guidance"] = [
        {"id": "guides/card/strike", "name": "Strike", "body": "Keep early damage."}
    ]
    server2, url2, reqs2 = _start_fake_server(
        [gold_and_card, unexpected_sel, inspect_with_guidance]
    )
    try:
        rc2 = _cmd_call(
            url2,
            "run_inspect",
            '{"area":"state"}',
            session="fallback",
            full=False,
            raw=False,
            auto=True,
        )
        assert rc2 == 0
        out2 = capsys.readouterr().out
        assert [p for p, _ in reqs2] == [
            "/tools/run_inspect",
            "/tools/run_act?guidance=0",
            "/tools/run_inspect",
        ]
        assert "completed_steps=1" in out2
        assert "GUIDANCE (new):" in out2
        assert "[guides/card/strike] Strike: Keep early damage." in out2
    finally:
        server2.shutdown()

    # 4. ORBS: none (cap=0) emits once when cap drops from >0 to 0 mid-combat, then suppresses.
    orbs_combat = _combat_payload()
    cast(JsonObj, orbs_combat["state"])["orbs"] = {
        "capacity": 2,
        "slots": [
            {
                "name": "Lightning",
                "definition_id": "ORB.LIGHTNING",
                "passive": 3,
                "evoke": 8,
            }
        ],
    }
    orbs_cache: JsonObj = {}
    o1 = _render_reply(orbs_combat, orbs_cache, tool_name="combat_inspect")
    assert "ORBS (cap=2, filled=1/2, empty=1" in o1
    orbs_zero = json.loads(json.dumps(orbs_combat))
    orbs_zero["state"]["orbs"] = {"capacity": 0, "slots": []}
    o2 = _render_reply(orbs_zero, orbs_cache, tool_name="combat_act")
    assert "ORBS: none (cap=0)" in o2
    o3 = _render_reply(orbs_zero, orbs_cache, tool_name="combat_act")
    assert "ORBS" not in o3

    # 5. _save_cache cleans up temp file in finally even on non-OSError serialization failure.
    save_cache = cast(Callable[..., None], _NS["_save_cache"])
    before = {p.name for p in tmp_path.iterdir()}
    with pytest.raises(TypeError):
        save_cache("badjson", {"bad": object()})
    after = {p.name for p in tmp_path.iterdir()}
    assert after == before


def test_map_branches_next_rest_distinguishes_mid_act_from_pre_boss_campfire() -> None:
    payload = _base_run_payload(position="map:6:0", floor=7, screen="map")
    payload["map"] = {
        "bosses": [{"name": "Act Boss", "definition_id": "ENCOUNTER.ACT_BOSS"}],
        "elite_pool": [],
        "legal_destinations": ["map:7:0", "map:7:1", "map:7:2", "map:7:3"],
        "nodes": [
            {"position": "map:7:0", "room_type": "elite", "children": ["map:8:0"]},
            {"position": "map:7:1", "room_type": "restsite", "children": ["map:8:0"]},
            {"position": "map:7:2", "room_type": "monster", "children": ["map:8:2"]},
            {"position": "map:7:3", "room_type": "shop", "children": []},
            {"position": "map:8:0", "room_type": "unknown", "children": ["map:9:0"]},
            {"position": "map:8:2", "room_type": "restsite", "children": ["map:9:0"]},
            {"position": "map:9:0", "room_type": "treasure", "children": ["map:10:0"]},
            {"position": "map:10:0", "room_type": "monster", "children": ["map:11:0"]},
            {"position": "map:11:0", "room_type": "monster", "children": ["map:12:0"]},
            {"position": "map:12:0", "room_type": "unknown", "children": ["map:13:0"]},
            {"position": "map:13:0", "room_type": "monster", "children": ["map:14:0"]},
            {"position": "map:14:0", "room_type": "monster", "children": ["map:15:0"]},
            {"position": "map:15:0", "room_type": "restsite", "children": ["map:16:3"]},
            {"position": "map:16:3", "room_type": "boss", "children": []},
        ],
    }
    rendered = _render_reply(payload, {}, full=True, tool_name="run_inspect")
    assert (
        "branch map:7:0 [elite] -> elites=[1,1] rests=[1,1] shops=[0,0] "
        "rest_before_first_elite=false next_rest=8 (pre_boss_only)"
    ) in rendered
    assert (
        "branch map:7:1 [restsite] -> elites=[0,0] rests=[2,2] shops=[0,0] "
        "rest_before_first_elite=null next_rest=0"
    ) in rendered
    assert (
        "branch map:7:1 [restsite] -> elites=[0,0] rests=[2,2] shops=[0,0] "
        "rest_before_first_elite=null next_rest=0 (pre_boss_only)"
    ) not in rendered
    assert (
        "branch map:7:2 [monster] -> elites=[0,0] rests=[2,2] shops=[0,0] "
        "rest_before_first_elite=null next_rest=1"
    ) in rendered
    assert "next_rest=1 (pre_boss_only)" not in rendered
    assert (
        "branch map:7:3 [shop] -> elites=[0,0] rests=[0,0] shops=[1,1] "
        "rest_before_first_elite=null next_rest=none"
    ) in rendered


def test_segment_start_resets_calls_renders_compact_live_state_and_persists_seen(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # Validation: cannot combine --segment-start with --full or non-state commands.
    monkeypatch.setattr("sys.argv", ["sts2_cli.py", "--segment-start", "--full", "state", "run"])
    assert _cli_main() == 2
    assert "cannot be combined with --full" in capsys.readouterr().err

    monkeypatch.setattr("sys.argv", ["sts2_cli.py", "--segment-start", "tools"])
    assert _cli_main() == 2
    assert "only supported for 'state'" in capsys.readouterr().err

    def _run_seg_payload(*, extra_guidance: bool, extra_mech: bool) -> JsonObj:
        p = _base_run_payload(
            screen="rewards",
            offers=[
                {
                    "ref": "offer-1",
                    "kind": "gold",
                    "amount": 25,
                    "contents": [],
                    "actions": ["act-gold"],
                }
            ],
            actions=[
                {"ref": "act-gold", "label": "25 Gold", "enabled": True, "subject": "offer-1"}
            ],
            objects={
                "relic-2": {
                    "kind": "relic",
                    "definition_id": "RELIC.PEN_NIB",
                    "name": "Pen Nib",
                    "counter": 3,
                    "status": "normal",
                    "is_used_up": False,
                    "is_melted": False,
                    "stack_count": 1,
                },
                "pot-1": {
                    "kind": "potion",
                    "definition_id": "POTION.FIRE_POTION",
                    "name": "Fire Potion",
                    "usable": False,
                    "needs_target": True,
                    "target_type": "any_enemy",
                    "usage": "combat_only",
                },
            },
            descriptions={
                "relic-2": "Every 10th Attack deals double damage.",
                "pot-1": "Deal 20 damage.",
            },
            mechanisms=[
                {
                    "kind": "other",
                    "definition_id": "ENCOUNTER.BOSS_A",
                    "name": "Act Boss",
                    "text": "First move: SLAM",
                    "owner": "act",
                },
                {
                    "kind": "keyword",
                    "definition_id": None,
                    "name": "Innate",
                    "text": "Start each combat with this card in your hand.",
                    "owner": "card-1",
                },
                *(
                    [
                        {
                            "kind": "other",
                            "definition_id": "EVENT.NEW_RULE",
                            "name": "New Event Rule",
                            "text": "Grants extra reward.",
                            "owner": "event",
                        }
                    ]
                    if extra_mech
                    else []
                ),
            ],
        )
        st = cast(JsonObj, p["state"])
        st["relics"] = ["relic-1", "relic-2"]
        st["potions"] = ["pot-1"]
        p["map"] = {
            "bosses": [{"name": "Act Boss", "definition_id": "ENCOUNTER.BOSS_A"}],
            "elite_pool": [],
            "legal_destinations": ["map:2:0"],
            "nodes": [
                {"position": "map:1:0", "room_type": "monster", "children": ["map:2:0"]},
                {"position": "map:2:0", "room_type": "restsite", "children": []},
            ],
        }
        p["guidance"] = [
            {
                "id": "guides/character/ironclad",
                "name": "CHARACTER.IRONCLAD",
                "body": "Long character guide text.",
            },
            {
                "id": "guides/relic/burning-blood",
                "name": "RELIC.BURNING_BLOOD",
                "body": "Passive owned relic guide.",
            },
            *(
                [
                    {
                        "id": "guides/card/shrug",
                        "name": "Shrug It Off",
                        "body": "Solid block and draw.",
                    }
                ]
                if extra_guidance
                else []
            ),
        ]
        return p

    seg1_payload = _run_seg_payload(extra_guidance=False, extra_mech=False)
    seg2_payload = _run_seg_payload(extra_guidance=True, extra_mech=True)
    notes_reply: JsonObj = {
        "outcome": {"status": "completed"},
        "state": seg2_payload["state"],
        "data": {
            "notes": {
                "core": ["CARD.STRIKE_IRONCLAD"],
                "plan": "Take Act 1 elites safely.",
                "other": "Save Fire Potion for elite.",
            }
        },
    }
    combat_seg = _combat_payload(
        mechanisms=[
            {
                "kind": "keyword",
                "definition_id": None,
                "name": "Exhaust",
                "text": "Removed until end of combat.",
                "owner": "card-1",
            },
            {
                "kind": "other",
                "definition_id": "MONSTER.CULTIST",
                "name": "Cultist",
                "text": "First move: INCANTATION",
                "owner": "enemy-1",
            },
        ]
    )
    cast(JsonObj, combat_seg["state"])["end_turn_preview"] = {
        "certainty": "exact",
        "incoming_attack_damage": 6,
        "block_before_enemies": 0,
        "player_hp_loss": 6,
        "player_hp_after": 59,
        "lethal": False,
        "uncertain_factors": [],
    }
    combat_notes_reply: JsonObj = {
        "outcome": {"status": "completed"},
        "state": combat_seg["state"],
        "data": {"notes": {"core": [], "plan": "Kill Cultist fast.", "other": ""}},
    }

    server, url, reqs = _start_fake_server(
        [
            seg1_payload,
            seg2_payload,
            notes_reply,
            seg2_payload,
            combat_seg,
            combat_seg,
            combat_notes_reply,
        ]
    )
    try:
        # Segment 1 populates session cache (guidance, mechs, defs, relics, map, deck) and calls=1..
        assert (
            _cmd_call(
                url, "run_inspect", '{"area":"state"}', session="run-shared", full=False, raw=False
            )
            == 0
        )
        out_seg1 = capsys.readouterr().out
        assert "Long character guide text." in out_seg1
        assert "At the end of combat, heal 6 HP." in out_seg1

        # Simulate 29 prior calls in Segment 1.
        saved = cast(JsonObj, json.loads(cache_path("run-shared").read_text(encoding="utf-8")))
        saved["calls"] = 29
        cache_path("run-shared").write_text(json.dumps(saved), encoding="utf-8")

        # Segment 2 starts via `state run --segment-start` sharing the same --session.
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "run-shared",
                "state",
                "run",
                "--segment-start",
            ],
        )
        assert _cli_main() == 0
        out_seg2 = capsys.readouterr().out
        assert "session_calls=1" in out_seg2
        assert "POTIONS:" in out_seg2
        assert "POTIONS: unchanged" not in out_seg2
        assert "Fire Potion (POTION.FIRE_POTION)" in out_seg2
        assert "RELICS (2):" in out_seg2
        assert (
            '  Burning Blood(RELIC.BURNING_BLOOD): "At the end of combat, heal 6 HP."' in out_seg2
        )
        assert (
            '  Pen Nib(RELIC.PEN_NIB)[counter=3]: "Every 10th Attack deals double damage."'
            in out_seg2
        )
        assert "NOTES:" in out_seg2
        assert "core: CARD.STRIKE_IRONCLAD" in out_seg2
        assert "plan: Take Act 1 elites safely." in out_seg2
        assert "other: Save Fire Potion for elite." in out_seg2
        assert "Map: bosses=[Act Boss(ENCOUNTER.BOSS_A)]" in out_seg2
        assert "branch map:2:0 [restsite] ->" in out_seg2
        assert "nodes: map:1:0:monster->[map:2:0]" not in out_seg2
        assert "nodes: map:2:0:restsite->[]" in out_seg2
        assert "DECK_STATS:" in out_seg2
        assert "DECK (1, 0/1 upgraded): Strike(CARD.STRIKE_IRONCLAD,1E,A)" in out_seg2
        assert "OFFERS:" in out_seg2
        assert "ACTIONS:" in out_seg2
        # Character, new guidance, and non-static non-act mechanisms (fresh conversation) are
        # emitted; static keyword mechanisms persist across --segment-start, and owned passive
        # relic guidance / owner=act mechanisms stay suppressed on run screens.
        assert "Long character guide text." in out_seg2
        assert "Passive owned relic guide." not in out_seg2
        assert "[guides/card/shrug] Shrug It Off: Solid block and draw." in out_seg2
        assert "Start each combat with this card in your hand." not in out_seg2
        assert "First move: SLAM" not in out_seg2
        assert "New Event Rule(EVENT.NEW_RULE)" in out_seg2

        # Follow-up delta turn in Segment 2 keeps updated baseline and increments calls cleanly.
        assert (
            _cmd_call(
                url, "run_inspect", '{"area":"state"}', session="run-shared", full=False, raw=False
            )
            == 0
        )
        out_seg2_next = capsys.readouterr().out
        assert "session_calls=2" in out_seg2_next
        assert "RELICS: unchanged (2)" in out_seg2_next

        # Combat segment start: conversation-local dedup resets so active enemy mech, keyword
        # mech, END_TURN, PILE.DRAW, and NOTES all render cleanly for the fresh conversation.
        assert (
            _cmd_call(
                url,
                "combat_inspect",
                '{"area":"state"}',
                session="run-shared",
                full=False,
                raw=False,
            )
            == 0
        )
        capsys.readouterr()
        assert (
            _cmd_call(
                url,
                "combat_inspect",
                '{"area":"state"}',
                session="run-shared",
                full=False,
                raw=False,
                segment_start=True,
            )
            == 0
        )
        out_cseg = capsys.readouterr().out
        assert "session_calls=1" in out_cseg
        assert "END_TURN: exact incoming=6" in out_cseg
        assert "END_TURN: unchanged" not in out_cseg
        assert "PILE.DRAW (0): empty" in out_cseg
        assert "PILE.DRAW: unchanged" not in out_cseg
        assert "NOTES:" in out_cseg
        assert "plan: Kill Cultist fast." in out_cseg
        assert "Cultist(MONSTER.CULTIST)" in out_cseg
        assert "Removed until end of combat." not in out_cseg
        assert [p for p, _ in reqs] == [
            "/tools/run_inspect",
            "/tools/run_inspect",
            "/tools/run_notes",
            "/tools/run_inspect",
            "/tools/combat_inspect",
            "/tools/combat_inspect",
            "/tools/run_notes",
        ]
    finally:
        server.shutdown()


def test_tailguard_and_stop_before_boss2_scheduling(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # 1. Near-hard-boundary suppression only suppresses final-act rows [boss_row-3, boss_row-1)
    #    and boss rooms when stop_on_act_change/stop_before_boss2 is active; Act 1/2 pre-boss
    #    rows and final-act pre-boss Rest still relay cleanly.
    def _map_at(
        pos: str,
        *,
        act: int = 3,
        room_type: str = "monster",
        double_boss: bool = False,
    ) -> JsonObj:
        p = _base_run_payload(act=act, position=pos, room_type=room_type, screen="map")
        nodes: list[JsonObj] = [
            {"position": f"map:{r}:0", "room_type": "monster", "children": [f"map:{r + 1}:0"]}
            for r in range(12, 15)
        ]
        nodes.append({"position": "map:15:0", "room_type": "restsite", "children": ["map:16:3"]})
        if double_boss:
            nodes.append({"position": "map:16:3", "room_type": "boss", "children": ["map:17:3"]})
            nodes.append({"position": "map:17:3", "room_type": "boss", "children": []})
        else:
            nodes.append({"position": "map:16:3", "room_type": "boss", "children": []})
        p["map"] = {"bosses": [], "nodes": nodes, "legal_destinations": []}
        return p

    # Final act row 12 (boss_row - 4) -> RELAY_RECOMMENDED fires.
    assert "RELAY_RECOMMENDED" in _render_reply(
        _map_at("map:12:0", act=3), {"calls": 24}, relay_calls=25, stop_on_act_change=True
    )
    # Final act rows 13 and 14 (boss_row - 3, boss_row - 2) -> suppressed (single and double boss).
    assert "RELAY_RECOMMENDED" not in _render_reply(
        _map_at("map:13:0", act=3), {"calls": 24}, relay_calls=25, stop_on_act_change=True
    )
    assert "RELAY_RECOMMENDED" not in _render_reply(
        _map_at("map:14:0", act=3, double_boss=True),
        {"calls": 24},
        relay_calls=25,
        stop_before_boss2=True,
    )
    # Final act pre-boss campfire (row 15 = boss_row - 1) and Act 1 pre-boss rows -> relay cleanly.
    assert "RELAY_RECOMMENDED" in _render_reply(
        _map_at("map:15:0", act=3), {"calls": 24}, relay_calls=25, stop_on_act_change=True
    )
    assert "RELAY_RECOMMENDED" in _render_reply(
        _map_at("map:14:0", act=1), {"calls": 24}, relay_calls=25, stop_on_act_change=True
    )
    assert "RELAY_RECOMMENDED" in _render_reply(
        _map_at("map:15:0", act=1), {"calls": 24}, relay_calls=25, stop_on_act_change=True
    )
    # Post-boss reward screen (room_type="boss"), even without map -> suppressed when stopping.
    boss_rewards = _base_run_payload(act=1, room_type="boss", screen="rewards")
    assert "RELAY_RECOMMENDED" not in _render_reply(
        boss_rewards, {"calls": 30}, relay_calls=25, stop_on_act_change=True
    )
    # Without stop_on_act_change / stop_before_boss2, suppression does not apply.
    assert "RELAY_RECOMMENDED" in _render_reply(
        _map_at("map:14:0", act=3), {"calls": 24}, relay_calls=25
    )

    # 2. --stop-before-boss2 emits BOSS2_NEXT: bosses_left=1, proceeds out of Boss 1 rewards,
    #    and halts BEFORE traveling sole path into Boss 2.
    boss1_combat = _combat_payload()
    cast(JsonObj, cast(JsonObj, boss1_combat["state"])["progress"]).update(
        {"act": 3, "floor": 48, "position": "map:16:3", "room_type": "boss", "bosses_left": 2}
    )
    after_boss1_rewards = _base_run_payload(
        act=3,
        floor=48,
        position="map:16:3",
        room_type="boss",
        screen="rewards",
        actions=[{"ref": "a-proc", "label": "Proceed", "enabled": True, "operation": "proceed"}],
    )
    cast(JsonObj, cast(JsonObj, after_boss1_rewards["state"])["progress"])["bosses_left"] = 1
    boss2_map = _base_run_payload(
        act=3,
        floor=48,
        position="map:16:3",
        room_type="boss",
        screen="map",
        actions=[{"ref": "m-b2", "label": "Boss 2", "enabled": True, "destination": "map:17:3"}],
    )
    cast(JsonObj, cast(JsonObj, boss2_map["state"])["progress"])["bosses_left"] = 1
    boss2_map["map"] = {
        "bosses": [
            {"name": "Boss 1", "definition_id": "ENCOUNTER.BOSS_1"},
            {"name": "Boss 2", "definition_id": "ENCOUNTER.BOSS_2"},
        ],
        "nodes": [
            {"position": "map:16:3", "room_type": "boss", "children": ["map:17:3"]},
            {"position": "map:17:3", "room_type": "boss", "children": []},
        ],
        "legal_destinations": ["map:17:3"],
    }
    boss2_combat = _combat_payload()
    cast(JsonObj, cast(JsonObj, boss2_combat["state"])["progress"]).update(
        {"act": 3, "floor": 49, "position": "map:17:3", "room_type": "boss", "bosses_left": 1}
    )

    server, url, reqs = _start_fake_server(
        [boss1_combat, after_boss1_rewards, boss2_map, boss2_combat]
    )
    try:
        assert (
            _cmd_call(
                url,
                "combat_inspect",
                '{"area":"state"}',
                session="b2stop",
                full=False,
                raw=False,
            )
            == 0
        )
        capsys.readouterr()

        assert (
            _cmd_call(
                url,
                "combat_act",
                '{"steps":[{"kind":"play_card","card":"card-1"}]}',
                session="b2stop",
                full=False,
                raw=False,
                auto=True,
                stop_before_boss2=True,
            )
            == 0
        )
        out = capsys.readouterr().out
        assert "BOSS2_NEXT: bosses_left=1" in out
        assert "proceed: Proceed" in out
        assert "stopped before boss 2" in out
        assert "screen=map" in out
        # Only 3 calls: combat_inspect, combat_act, and proceed (did NOT travel into Boss 2).
        assert len(reqs) == 3
        saved = cast(JsonObj, json.loads(cache_path("b2stop").read_text(encoding="utf-8")))
        assert saved["last_bosses_left"] == 1
        # Next render with bosses_left=1 does NOT repeat BOSS2_NEXT.
        out_again = _render_reply(boss2_map, saved)
        assert "BOSS2_NEXT" not in out_again
    finally:
        server.shutdown()

    # 3. Normal Act 1 pre-boss campfire -> Boss 1 (bosses_left stays 1) is NOT blocked.
    act1_campfire_map = _base_run_payload(
        act=1,
        floor=16,
        position="map:15:0",
        room_type="restsite",
        screen="map",
        actions=[{"ref": "m-b1", "label": "Boss", "enabled": True, "destination": "map:16:3"}],
    )
    act1_campfire_map["map"] = {
        "bosses": [{"name": "Act 1 Boss", "definition_id": "ENCOUNTER.A1_BOSS"}],
        "nodes": [
            {"position": "map:15:0", "room_type": "restsite", "children": ["map:16:3"]},
            {"position": "map:16:3", "room_type": "boss", "children": []},
        ],
        "legal_destinations": ["map:16:3"],
    }
    act1_boss_combat = _combat_payload()
    server2, url2, reqs2 = _start_fake_server([act1_campfire_map, act1_boss_combat])
    try:
        assert (
            _cmd_call(
                url2,
                "run_inspect",
                '{"area":"state"}',
                session="a1boss",
                full=False,
                raw=False,
                auto=True,
                stop_before_boss2=True,
            )
            == 0
        )
        out2 = capsys.readouterr().out
        assert "travel sole path -> map:16:3" in out2
        assert "stopped before boss 2" not in out2
        assert len(reqs2) == 2
    finally:
        server2.shutdown()


def test_env_defaults_and_opt_in_clip_notes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)
    build_parser = cast(Callable[[], argparse.ArgumentParser], _NS["_build_parser"])

    # 1. Env vars populate defaults and explicit CLI flags override them.
    monkeypatch.setenv("STS2_AUTO", "1")
    monkeypatch.setenv("STS2_RELAY_CALLS", "25")
    monkeypatch.setenv("STS2_STOP_ON_ACT_CHANGE", "1")
    monkeypatch.setenv("STS2_STOP_BEFORE_BOSS2", "1")
    monkeypatch.setenv("STS2_CLIP_NOTES", "1")

    parser = build_parser()
    env_args = vars(parser.parse_args(["state", "run"]))
    assert env_args["auto"] is True
    assert env_args["relay_calls"] == 25
    assert env_args["stop_on_act_change"] is True
    assert env_args["stop_before_boss2"] is True
    assert env_args["clip_notes"] is True

    overridden = vars(
        parser.parse_args(
            [
                "state",
                "run",
                "--no-auto",
                "--relay-calls",
                "40",
                "--no-stop-on-act-change",
                "--no-stop-before-boss2",
                "--no-clip-notes",
            ]
        )
    )
    assert overridden["auto"] is False
    assert overridden["relay_calls"] == 40
    assert overridden["stop_on_act_change"] is False
    assert overridden["stop_before_boss2"] is False
    assert overridden["clip_notes"] is False

    # Invalid STS2_RELAY_CALLS fails with exit code 2.
    monkeypatch.setenv("STS2_RELAY_CALLS", "notanint")
    monkeypatch.setattr("sys.argv", ["sts2_cli.py", "tools"])
    assert _cli_main() == 2
    assert "--relay-calls must be a positive integer" in capsys.readouterr().err
    monkeypatch.delenv("STS2_RELAY_CALLS", raising=False)

    # 2. --clip-notes trims overlong plan cleanly at word/sentence boundary and prepends tail to
    #    other while default (without --clip-notes) stays strict exit code 2.
    ok_reply = _base_run_payload()
    long_plan = (
        "Prioritize frontload damage and frost orb generation through Act 1. "
        "Avoid taking early Elites below 50 HP unless a campfire is immediately reachable. "
        "Keep Energy Potion for hard-pool hallways and Boss scaling turns. "
        "Upgrade Coolheaded first, then Defragment or Loop. "
        "Extra tail detail about Act 2 shop removals and relic priorities."
    )
    assert len(long_plan) > 300

    server_notes_read: JsonObj = {
        "outcome": {"status": "completed"},
        "state": ok_reply["state"],
        "data": {"notes": {"core": [], "plan": "Old", "other": "Server kept note."}},
    }
    failed_notes_read: JsonObj = {
        "outcome": {"status": "failed", "reason": {"code": "query_failed", "message": "Busy"}},
        "state": None,
    }
    server, url, reqs = _start_fake_server(
        [ok_reply, server_notes_read, ok_reply, failed_notes_read, ok_reply]
    )
    try:
        # Strict default rejects without HTTP call.
        monkeypatch.delenv("STS2_CLIP_NOTES", raising=False)
        rc_strict = _cmd_call(
            url,
            "run_notes",
            json.dumps({"mode": "write", "plan": long_plan, "other": "Existing note."}),
            session="clip",
            full=False,
            raw=False,
            clip_notes=False,
        )
        assert rc_strict == 2
        assert "run_notes rejected locally: plan is" in capsys.readouterr().err
        assert reqs == []

        # With --clip-notes on `notes write` when caller supplies `other`, no extra read is made;
        # plan is clipped <= 300 ending in "..." and tail is prepended to caller's `other`.
        rc_clip_notes = _cmd_call(
            url,
            "run_notes",
            json.dumps({"mode": "write", "plan": long_plan, "other": "Existing note."}),
            session="clip",
            full=False,
            raw=False,
            clip_notes=True,
        )
        assert rc_clip_notes == 0
        out_notes = capsys.readouterr().out
        assert "NOTE_CLIPPED: plan trimmed" in out_notes
        sent_notes = reqs[0][1]
        sent_plan = cast(str, sent_notes["plan"])
        sent_other = cast(str, sent_notes["other"])
        assert len(sent_plan) <= 300
        assert sent_plan.endswith("...")
        assert sent_other.endswith("Existing note.")
        assert "Act 2 shop removals" in sent_other
        # Reassembling head (minus "...") + tail preserves 100% of words.
        head_text = sent_plan[:-3]
        tail_text = sent_other.removesuffix("\nExisting note.")
        assert f"{head_text} {tail_text}" == long_plan or f"{head_text}{tail_text}" == long_plan

        # Via STS2_CLIP_NOTES=1 on `act run --notes` when caller omits `other`: reads existing
        # server `notes.other` first and prepends clipped tail to preserve server content.
        monkeypatch.setenv("STS2_CLIP_NOTES", "1")
        monkeypatch.setenv("STS2_AUTO", "0")
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "clip",
                "act",
                "run",
                '[{"kind":"interact","action":"a1"}]',
                "--notes",
                json.dumps({"plan": long_plan}),
            ],
        )
        assert _cli_main() == 0
        out_act = capsys.readouterr().out
        assert "NOTE_CLIPPED: plan trimmed" in out_act
        assert reqs[1] == ("/tools/run_notes", {"mode": "read"})
        sent_act_notes = cast(JsonObj, reqs[2][1]["notes"])
        assert len(cast(str, sent_act_notes["plan"])) <= 300
        assert cast(str, sent_act_notes["plan"]).endswith("...")
        assert "Act 2 shop removals" in cast(str, sent_act_notes["other"])
        assert cast(str, sent_act_notes["other"]).endswith("\nServer kept note.")

        # If server `run_notes` read fails, gracefully degrades and still submits clipped notes.
        rc_degrade = _cmd_call(
            url,
            "run_notes",
            json.dumps({"mode": "write", "plan": long_plan}),
            session="clip",
            full=False,
            raw=False,
            clip_notes=True,
        )
        assert rc_degrade == 0
        capsys.readouterr()
        assert reqs[3] == ("/tools/run_notes", {"mode": "read"})
        assert "Act 2 shop removals" in cast(str, reqs[4][1]["other"])

        # Non-plan schema violations fail locally with ZERO extra HTTP calls even with --clip-notes.
        reqs_before_bad = len(reqs)
        rc_bad_core = _cmd_call(
            url,
            "run_notes",
            json.dumps({"mode": "write", "core": [f"C{i}" for i in range(6)], "plan": long_plan}),
            session="clip",
            full=False,
            raw=False,
            clip_notes=True,
        )
        assert rc_bad_core == 2
        assert "core has 6 items" in capsys.readouterr().err
        assert len(reqs) == reqs_before_bad
    finally:
        server.shutdown()


def test_combat_hand_deduplicates_card_text_printed_in_selection_active() -> None:
    combat = _combat_payload()
    state = cast(JsonObj, combat["state"])
    objects = cast(JsonObj, combat["objects"])
    descriptions = cast(JsonObj, combat["descriptions"])
    objects["card-def"] = {
        **cast(JsonObj, objects["card-1"]),
        "definition_id": "CARD.DEFEND_IRONCLAD",
        "name": "Defend",
        "card_type": "skill",
    }
    objects["card-str2"] = {
        **cast(JsonObj, objects["card-1"]),
        "upgrades": 1,
    }
    descriptions["card-def"] = "Gain 5 Block."
    descriptions["card-str2"] = "Deal 9 damage."
    state["piles"] = {
        "hand": ["card-1", "card-def", "card-str2"],
        "draw": [],
        "discard": [],
        "exhaust": [],
        "other": [],
    }
    state["selection"] = {
        "prompt": "Choose a card to discard",
        "source": None,
        "min": 1,
        "max": 1,
        "candidates": ["card-1"],
        "selected": [],
    }

    rendered = _render_reply(combat, {}, tool_name="combat_act")
    hand_block = rendered[rendered.index("HAND (") : rendered.index("PILE.DRAW")]
    sel_block = rendered[rendered.index("SELECTION ACTIVE") :]
    # card-1 text appears in HAND and is NOT duplicated in SELECTION ACTIVE.
    assert 'card-1 | Strike (CARD.STRIKE_IRONCLAD) [attack 1E] "Deal 6 damage."' in hand_block
    assert "card-1 | Strike (CARD.STRIKE_IRONCLAD) [attack 1E]" in sel_block
    assert '"Deal 6 damage."' not in sel_block
    assert rendered.count('"Deal 6 damage."') == 1
    # Unselected hand cards still print their full descriptions in HAND.
    assert '"Gain 5 Block."' in hand_block
    assert '"Deal 9 damage."' in hand_block


def test_segment_start_new_act_guidance_act_mechs_readonly_auto_and_map_boss_row_fallback(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # 1. P0: Act 2 guidance + act-scoped mechanisms cached on Segment 1's ACT_CHANGED call are
    #    re-emitted on Segment 2's first --segment-start in Act 2, while Act 1 guidance and
    #    non-act mechanisms remain deduplicated; Segment 3 in the same Act 2 does NOT re-emit
    #    Act 2 guidance again, while still emitting act-scoped Boss/Elite mechanisms.
    act1 = _base_run_payload(
        act=1,
        floor=1,
        mechanisms=[
            {
                "kind": "keyword",
                "definition_id": None,
                "name": "Retain",
                "text": "Not discarded at end of turn.",
                "owner": "card-1",
            },
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A1_BOSS",
                "name": "Act 1 Boss",
                "text": "A1 boss rule.",
                "owner": "act",
            },
        ],
    )
    act1["guidance"] = [
        {
            "id": "guides/character/ironclad",
            "name": "Ironclad",
            "body": "Act 1 character guide.",
        }
    ]
    act2 = _base_run_payload(
        act=2,
        floor=18,
        mechanisms=[
            {
                "kind": "keyword",
                "definition_id": None,
                "name": "Retain",
                "text": "Not discarded at end of turn.",
                "owner": "card-1",
            },
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A2_BOSS",
                "name": "Act 2 Boss",
                "text": "A2 boss rule.",
                "owner": "act",
            },
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A2_ELITE",
                "name": "Act 2 Elite",
                "text": "A2 elite rule.",
                "owner": "act:elite",
            },
        ],
    )
    act2["guidance"] = [
        {
            "id": "guides/character/ironclad",
            "name": "Ironclad",
            "body": "Act 1 character guide.",
        },
        {
            "id": "guides/boss/a2-boss",
            "name": "Act 2 Boss",
            "body": "Act 2 boss strategy.",
        },
    ]

    cache: JsonObj = {}
    out_a1 = _render_reply(act1, cache, tool_name="run_inspect")
    assert "Act 1 character guide." in out_a1
    assert cache["last_segment_start_act"] == 1

    # Closing call of Segment 1 transitions to Act 2 and caches Act 2 guidance & mechanisms.
    out_transition = _render_reply(act2, cache, tool_name="run_act")
    assert "ACT_CHANGED: 1 -> 2" in out_transition
    assert "Act 2 boss strategy." in out_transition
    assert cache["last_segment_start_act"] == 1
    assert cast(dict[str, int], cache["guidance_first_act"])["guides/character/ironclad"] == 1
    assert cast(dict[str, int], cache["guidance_first_act"])["guides/boss/a2-boss"] == 2

    # First --segment-start in Act 2 re-emits character + Act 2 guidance while keeping
    # static keyword mechanisms deduplicated and owner=act/act:* suppressed on run screens.
    out_seg2 = _render_reply(act2, cache, segment_start=True, tool_name="run_inspect")
    assert "Act 2 boss strategy." in out_seg2
    assert "Act 1 character guide." in out_seg2
    assert "A2 boss rule." not in out_seg2
    assert "A2 elite rule." not in out_seg2
    assert "Not discarded at end of turn." not in out_seg2
    assert cache["last_segment_start_act"] == 2

    # Explicit include_act_mechanisms=True still allows inspecting act-scoped mechanisms on run.
    out_seg2_act = _render_reply(
        act2, cache, segment_start=True, tool_name="run_inspect", include_act_mechanisms=True
    )
    assert "A2 boss rule." in out_seg2_act
    assert "A2 elite rule." in out_seg2_act

    # Mid-act --segment-start still in Act 2 re-emits character + non-owned boss guidance,
    # and suppresses act-scoped mechanisms on run screens.
    out_seg3 = _render_reply(act2, cache, segment_start=True, tool_name="run_inspect")
    assert "Act 1 character guide." in out_seg3
    assert "Act 2 boss strategy." in out_seg3
    assert "A2 boss rule." not in out_seg3
    assert "A2 elite rule." not in out_seg3

    # BOSS2_NEXT relay (phase=run, bosses_left=1, room=boss): owner=act stays suppressed on run.
    boss2_wait = _base_run_payload(
        act=3,
        floor=48,
        position="map:16:3",
        room_type="boss",
        screen="map",
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.BOSS_2",
                "name": "Final Boss 2",
                "text": "Boss 2 phase rule.",
                "owner": "act",
            }
        ],
    )
    cast(JsonObj, cast(JsonObj, boss2_wait["state"])["progress"])["bosses_left"] = 1
    _render_reply(boss2_wait, cache, tool_name="run_act")
    out_b2_seg = _render_reply(boss2_wait, cache, segment_start=True, tool_name="run_inspect")
    assert "Boss 2 phase rule." not in out_b2_seg

    # 2. P1: STS2_AUTO=1 (and explicit --auto) must NOT mutate state on `state run --segment-start`.
    claimable_gold = _base_run_payload(
        screen="rewards",
        offers=[{"ref": "o-gold", "kind": "gold", "contents": [], "actions": ["a-gold"]}],
        actions=[{"ref": "a-gold", "label": "30 Gold", "enabled": True, "subject": "o-gold"}],
    )
    notes_empty: JsonObj = {
        "outcome": {"status": "completed"},
        "state": claimable_gold["state"],
        "data": {"notes": {"core": [], "plan": "", "other": ""}},
    }
    server, url, reqs = _start_fake_server([claimable_gold, notes_empty])
    try:
        monkeypatch.setenv("STS2_AUTO", "1")
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "ro-seg",
                "--auto",
                "state",
                "run",
                "--segment-start",
            ],
        )
        assert _cli_main() == 0
        out_ro = capsys.readouterr().out
        assert "AUTO_ADVANCED:" not in out_ro
        assert [p for p, _ in reqs] == ["/tools/run_inspect", "/tools/run_notes"]
    finally:
        server.shutdown()

    # 3. P2: Near-hard-boundary guard falls back to act-scoped cached map_boss_row when
    #    payload omits `map`.
    tg_cache: JsonObj = {}
    act3_with_map = _base_run_payload(act=3, position="map:10:0", screen="map")
    act3_with_map["map"] = {
        "bosses": [],
        "nodes": [
            {"position": "map:10:0", "room_type": "monster", "children": ["map:15:0"]},
            {"position": "map:15:0", "room_type": "restsite", "children": ["map:16:3"]},
            {"position": "map:16:3", "room_type": "boss", "children": []},
        ],
        "legal_destinations": [],
    }
    _render_reply(act3_with_map, tg_cache)
    assert tg_cache["map_boss_row"] == {"act": 3, "row": 16}

    # Same final act without `map`: rows 13 and 14 suppress; row 12 and row 15 emit.
    tg_cache["calls"] = 24
    act3_no_map_near = _base_run_payload(act=3, position="map:13:0", screen="rewards")
    assert "RELAY_RECOMMENDED" not in _render_reply(
        act3_no_map_near, tg_cache, relay_calls=25, stop_on_act_change=True
    )
    tg_cache["calls"] = 24
    act3_no_map_far = _base_run_payload(act=3, position="map:12:0", screen="rewards")
    assert "RELAY_RECOMMENDED" in _render_reply(
        act3_no_map_far, tg_cache, relay_calls=25, stop_on_act_change=True
    )
    tg_cache["calls"] = 24
    act3_no_map_rest = _base_run_payload(act=3, position="map:15:0", screen="rewards")
    assert "RELAY_RECOMMENDED" in _render_reply(
        act3_no_map_rest, tg_cache, relay_calls=25, stop_on_act_change=True
    )

    # Cached map_boss_row from Act 1 does NOT leak to Act 3 without `map`.
    act1_cache: JsonObj = {"map_boss_row": {"act": 1, "row": 16}, "calls": 24, "last_act": 3}
    act3_no_map_stale = _base_run_payload(act=3, position="map:14:0", screen="rewards")
    assert "RELAY_RECOMMENDED" in _render_reply(
        act3_no_map_stale, act1_cache, relay_calls=25, stop_on_act_change=True
    )


def test_relay_stop_turns_defer_guidance_and_act_change_defers_mechs_and_map(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # 1. RELAY_RECOMMENDED stop turn defers GUIDANCE without marking it seen;
    #    the next segment's --segment-start receives that exact screen's guidance intact.
    event_reward = _base_run_payload(
        act=3,
        floor=44,
        position="map:10:0",
        room_type="event",
        screen="event",
    )
    cast(JsonObj, event_reward["state"])["event"] = {
        "ref": "ev-1",
        "name": "Hungry for Mushrooms",
        "definition_id": "EVENT.HUNGRY_FOR_MUSHROOMS",
        "ancient": False,
    }
    event_reward["guidance"] = [
        {
            "id": "guides/event/hungry-for-mushrooms",
            "name": "EVENT.HUNGRY_FOR_MUSHROOMS",
            "body": "Prefer BIG_MUSHROOM over FRAGRANT_MUSHROOM.",
        }
    ]
    relay_cache: JsonObj = {"calls": 24, "last_act": 3, "last_segment_start_act": 3}
    out_stop = _render_reply(event_reward, relay_cache, relay_calls=25, tool_name="run_act")
    assert "RELAY_RECOMMENDED" in out_stop
    assert "GUIDANCE (new):" not in out_stop
    assert "Prefer BIG_MUSHROOM" not in out_stop
    assert "guides/event/hungry-for-mushrooms" not in cast(JsonObj, relay_cache["guidance"])

    out_next_seg = _render_reply(
        event_reward, relay_cache, segment_start=True, relay_calls=25, tool_name="run_inspect"
    )
    assert "GUIDANCE (new):" in out_next_seg
    assert "Prefer BIG_MUSHROOM over FRAGRANT_MUSHROOM." in out_next_seg

    # 2. ACT_CHANGED with stop_on_act_change=True defers new-Act GUIDANCE, MECHANISMS, and MAP
    #    on the dying segment without marking them seen; Act 2 --segment-start renders all three.
    act1_end = _base_run_payload(act=1, floor=17, position="map:16:3", room_type="boss")
    act1_end["map"] = {
        "bosses": [{"name": "Act 1 Boss", "definition_id": "ENCOUNTER.A1_BOSS"}],
        "elite_pool": [],
        "legal_destinations": [],
        "nodes": [{"position": "map:16:3", "room_type": "boss", "children": []}],
    }
    act2_start = _base_run_payload(
        act=2,
        floor=18,
        position="map:0:0",
        room_type="event",
        screen="event",
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A2_BOSS",
                "name": "Act 2 Boss",
                "text": "Act 2 boss heavy mechanic text.",
                "owner": "act",
            },
            {
                "kind": "other",
                "definition_id": "EVENT.A2_ANCIENT",
                "name": "Act 2 Ancient",
                "text": "Act 2 ancient event mechanic text.",
                "owner": "event",
            },
        ],
    )
    act2_start["map"] = {
        "bosses": [{"name": "Act 2 Boss", "definition_id": "ENCOUNTER.A2_BOSS"}],
        "elite_pool": [{"name": "Act 2 Elite", "definition_id": "ENCOUNTER.A2_ELITE"}],
        "legal_destinations": ["map:1:0"],
        "nodes": [
            {"position": "map:0:0", "room_type": "event", "children": ["map:1:0"]},
            {"position": "map:1:0", "room_type": "monster", "children": []},
        ],
    }
    act2_start["guidance"] = [
        {
            "id": "guides/boss/a2-boss",
            "name": "ENCOUNTER.A2_BOSS",
            "body": "Act 2 boss guide body.",
        }
    ]
    notes_reply: JsonObj = {
        "outcome": {"status": "completed"},
        "state": act2_start["state"],
        "data": {"notes": {"core": [], "plan": "Scale for Act 2.", "other": ""}},
    }
    server, url, _reqs = _start_fake_server([act1_end, act2_start, act2_start, notes_reply])
    try:
        assert (
            _cmd_call(
                url,
                "run_inspect",
                '{"area":"state"}',
                session="actstop",
                full=False,
                raw=False,
                stop_on_act_change=True,
            )
            == 0
        )
        capsys.readouterr()
        saved_after_a1 = cast(JsonObj, json.loads(cache_path("actstop").read_text("utf-8")))
        a1_mechs = list(_string_list(saved_after_a1["mechs"]))
        a1_map_hash = saved_after_a1["map_topo_hash"]

        assert (
            _cmd_call(
                url,
                "run_act",
                '{"steps":[{"kind":"interact","action":"a-proc"}]}',
                session="actstop",
                full=False,
                raw=False,
                stop_on_act_change=True,
            )
            == 0
        )
        out_act_stop = capsys.readouterr().out
        assert "ACT_CHANGED: 1 -> 2" in out_act_stop
        assert "GUIDANCE (new):" not in out_act_stop
        assert "Act 2 boss guide body." not in out_act_stop
        assert "MECHANISMS (new):" not in out_act_stop
        assert "Act 2 boss heavy mechanic text." not in out_act_stop
        assert "nodes: map:0:0:event->[map:1:0]" not in out_act_stop
        assert "Map: bosses=[Act 2 Boss" not in out_act_stop

        saved_after_stop = cast(JsonObj, json.loads(cache_path("actstop").read_text("utf-8")))
        assert saved_after_stop["mechs"] == a1_mechs
        assert saved_after_stop["map_topo_hash"] == a1_map_hash
        assert "guides/boss/a2-boss" not in cast(JsonObj, saved_after_stop["guidance"])

        assert (
            _cmd_call(
                url,
                "run_inspect",
                '{"area":"state"}',
                session="actstop",
                full=False,
                raw=False,
                segment_start=True,
                stop_on_act_change=True,
            )
            == 0
        )
        out_a2_seg = capsys.readouterr().out
        assert "Act 2 boss guide body." in out_a2_seg
        assert "Act 2 ancient event mechanic text." in out_a2_seg
        assert "Act 2 boss heavy mechanic text." not in out_a2_seg
        assert "nodes: map:0:0:event->[map:1:0]" in out_a2_seg
    finally:
        server.shutdown()

    # 3. BOSS2_NEXT with stop_before_boss2=True defers GUIDANCE without marking it seen.
    b2_cache: JsonObj = {
        "last_act": 3,
        "last_segment_start_act": 3,
        "last_bosses_left": 2,
    }
    boss2_payload = _base_run_payload(
        act=3,
        floor=48,
        position="map:16:3",
        room_type="boss",
        screen="map",
    )
    cast(JsonObj, cast(JsonObj, boss2_payload["state"])["progress"])["bosses_left"] = 1
    boss2_payload["guidance"] = [
        {
            "id": "guides/boss/boss-2",
            "name": "ENCOUNTER.BOSS_2",
            "body": "Final Boss 2 guidance body.",
        }
    ]
    out_b2_stop = _render_reply(
        boss2_payload, b2_cache, stop_before_boss2=True, tool_name="combat_act"
    )
    assert "BOSS2_NEXT: bosses_left=1" in out_b2_stop
    assert "GUIDANCE (new):" not in out_b2_stop
    assert "Final Boss 2 guidance body." not in out_b2_stop
    assert "guides/boss/boss-2" not in cast(JsonObj, b2_cache["guidance"])

    out_b2_next = _render_reply(
        boss2_payload, b2_cache, segment_start=True, stop_before_boss2=True, tool_name="run_inspect"
    )
    assert "Final Boss 2 guidance body." in out_b2_next


def test_segment_start_smart_guidance_continuity_and_pruning() -> None:
    def _build_payload(
        *,
        screen: str = "rewards",
        offer_card_id: str | None = None,
        offer_card_name: str = "Spectrum Shift",
        event_id: str | None = None,
        extra_guidance: Sequence[Mapping[str, object]] = (),
    ) -> JsonObj:
        extra_objects: dict[str, object] = {}
        offers: list[JsonObj] = []
        if offer_card_id is not None:
            extra_objects["card-offer"] = {
                "kind": "card",
                "definition_id": offer_card_id,
                "name": offer_card_name,
                "upgrades": 0,
                "card_type": "power",
                "rarity": "uncommon",
                "cost": {"energy": 2},
                "keywords": [],
            }
            offers.append(
                {
                    "ref": "offer-card",
                    "kind": "card",
                    "contents": ["card-offer"],
                    "actions": ["act-card"],
                }
            )
        p = _base_run_payload(
            act=2,
            floor=20,
            screen=screen,
            offers=offers,
            objects=extra_objects,
        )
        if event_id is not None:
            cast(JsonObj, p["state"])["event"] = {
                "ref": "ev-1",
                "name": "Test Event",
                "definition_id": event_id,
                "ancient": False,
            }
        p["map"] = {
            "bosses": [{"name": "Knowledge Demon", "definition_id": "ENCOUNTER.KNOWLEDGE_DEMON"}],
            "elite_pool": [{"name": "Decimillipede", "definition_id": "ENCOUNTER.DECIMILLIPEDE"}],
            "legal_destinations": ["map:2:0"],
            "nodes": [
                {"position": "map:1:0", "room_type": "monster", "children": ["map:2:0"]},
                {"position": "map:2:0", "room_type": "elite", "children": []},
            ],
        }
        p["guidance"] = [
            {
                "id": "guides/character/ironclad",
                "name": "CHARACTER.IRONCLAD",
                "body": "Character skip-trap guide.",
            },
            {
                "id": "guides/card/strike",
                "name": "CARD.STRIKE_IRONCLAD",
                "body": "Owned passive deck card guide.",
            },
            {
                "id": "guides/relic/burning-blood",
                "name": "Burning Blood",
                "subjects": [{"category": "relic", "definition_id": "RELIC.BURNING_BLOOD"}],
                "body": "Owned passive relic guide.",
            },
            *[dict(item) for item in extra_guidance],
        ]
        return p

    cache: JsonObj = {}
    # Segment 1 sees character, owned card/relic, shop card (NOT bought), and Act 2 elite/boss.
    seg1_shop = _build_payload(
        screen="shop",
        offer_card_id="CARD.SPECTRUM_SHIFT",
        extra_guidance=[
            {
                "id": "guides/card/spectrum-shift",
                "name": "CARD.SPECTRUM_SHIFT",
                "body": "Standalone scaling power.",
            },
            {
                "id": "guides/elite/decimillipede",
                "name": "ENCOUNTER.DECIMILLIPEDE",
                "body": "Kill all segments together.",
            },
            {
                "id": "guides/boss/knowledge-demon",
                "name": "ENCOUNTER.KNOWLEDGE_DEMON",
                "body": "Avoid Sloth curse.",
            },
        ],
    )
    out_s1 = _render_reply(seg1_shop, cache, tool_name="run_inspect")
    assert "Character skip-trap guide." in out_s1
    assert "Owned passive deck card guide." in out_s1
    assert "Owned passive relic guide." in out_s1
    assert "Standalone scaling power." in out_s1
    assert "Avoid Sloth curse." in out_s1
    # Elite pool guidance is deferred from run screens to Combat Turn 1 and not cached as seen.
    assert "Kill all segments together." not in out_s1
    assert "guides/elite/decimillipede" not in cast(JsonObj, cache["guidance"])

    # Segment 2 starts on an Event screen (without Spectrum Shift or Decimillipede in guidance):
    # - character/* and active Event MUST appear;
    # - already-seen owned passive deck card & relic MUST stay suppressed;
    # - non-owned shop card & boss guides MUST be pruned from cache["guidance"].
    seg2_event = _build_payload(
        screen="event",
        event_id="EVENT.TEST_EVENT",
        extra_guidance=[
            {
                "id": "guides/event/test-event",
                "name": "EVENT.TEST_EVENT",
                "body": "Event option advice.",
            }
        ],
    )
    out_s2 = _render_reply(seg2_event, cache, segment_start=True, tool_name="run_inspect")
    assert "Character skip-trap guide." in out_s2
    assert "Event option advice." in out_s2
    assert "Owned passive deck card guide." not in out_s2
    assert "Owned passive relic guide." not in out_s2
    seen_after_s2 = cast(JsonObj, cache["guidance"])
    assert "guides/card/strike" in seen_after_s2
    assert "guides/relic/burning-blood" in seen_after_s2
    assert "guides/card/spectrum-shift" not in seen_after_s2
    assert "guides/elite/decimillipede" not in seen_after_s2
    assert "guides/boss/knowledge-demon" not in seen_after_s2

    # Later turn in Segment 2: character guide stays deduplicated within same segment,
    # non-owned Spectrum Shift emits fresh, while elite_pool Decimillipede stays deferred on run.
    seg2_later = _build_payload(
        screen="rewards",
        offer_card_id="CARD.SPECTRUM_SHIFT",
        extra_guidance=[
            {
                "id": "guides/card/spectrum-shift",
                "name": "CARD.SPECTRUM_SHIFT",
                "body": "Standalone scaling power.",
            },
            {
                "id": "guides/elite/decimillipede",
                "name": "ENCOUNTER.DECIMILLIPEDE",
                "body": "Kill all segments together.",
            },
        ],
    )
    out_s2_later = _render_reply(seg2_later, cache, tool_name="run_act")
    assert "Character skip-trap guide." not in out_s2_later
    assert "Owned passive deck card guide." not in out_s2_later
    assert "Standalone scaling power." in out_s2_later
    assert "Kill all segments together." not in out_s2_later

    # Entering that Elite's combat (phase=combat Turn 1) emits the deferred elite guide fresh!
    elite_combat = _combat_payload()
    cast(JsonObj, elite_combat["location"])["node_id"] = "node-elite-1"
    elite_combat["encounter"] = {
        "name": "Decimillipede",
        "definition_id": "ENCOUNTER.DECIMILLIPEDE",
    }
    elite_combat["guidance"] = [
        {
            "id": "guides/elite/decimillipede",
            "name": "ENCOUNTER.DECIMILLIPEDE",
            "body": "Kill all segments together.",
        }
    ]
    out_elite_t1 = _render_reply(elite_combat, cache, tool_name="combat_inspect")
    assert "Kill all segments together." in out_elite_t1

    # Segment 3 starts when an already-owned card (CARD.STRIKE_IRONCLAD) is ALSO offered on screen:
    # because it is in active_screen_ids, its guide MUST be emitted rather than suppressed.
    seg3_dup_offer = _build_payload(
        screen="rewards",
        offer_card_id="CARD.STRIKE_IRONCLAD",
        offer_card_name="Strike",
    )
    out_s3 = _render_reply(seg3_dup_offer, cache, segment_start=True, tool_name="run_inspect")
    assert "Owned passive deck card guide." in out_s3
    assert "Owned passive relic guide." not in out_s3


def test_mid_act_segment_start_compact_under_10kb_vs_new_act_and_boss2() -> None:
    # Build a heavy realistic mid-act Act 2 payload: 28 cards (CN names + upgrades), 10 relics,
    # 16-row map, and ~9KB of Act mechanisms.
    objects: dict[str, object] = {}
    descriptions: dict[str, object] = {}
    deck_refs: list[str] = []
    for idx in range(4):
        ref = f"c-strike-{idx}"
        deck_refs.append(ref)
        objects[ref] = {
            "kind": "card",
            "definition_id": "CARD.STRIKE_IRONCLAD",
            "name": "打击",
            "upgrades": 0,
            "card_type": "attack",
            "rarity": "basic",
            "cost": {"energy": 1},
            "keywords": [],
        }
        descriptions[ref] = "造成6点伤害。"
    for idx in range(4):
        ref = f"c-defend-{idx}"
        deck_refs.append(ref)
        objects[ref] = {
            "kind": "card",
            "definition_id": "CARD.DEFEND_IRONCLAD",
            "name": "防御",
            "upgrades": 0,
            "card_type": "skill",
            "rarity": "basic",
            "cost": {"energy": 1},
            "keywords": [],
        }
        descriptions[ref] = "获得5点格挡。"
    for idx in range(20):
        ref = f"c-extra-{idx}"
        deck_refs.append(ref)
        objects[ref] = {
            "kind": "card",
            "definition_id": f"CARD.EXTRA_{idx}",
            "name": f"战术牌{idx}",
            "upgrades": 1 if idx < 6 else 0,
            "card_type": "attack" if idx % 2 == 0 else "skill",
            "rarity": "uncommon",
            "cost": {"energy": 1},
            "keywords": [],
        }
        descriptions[ref] = f"详细卡牌效果描述第{idx}号，造成大量伤害并抽牌。"
    relic_refs: list[str] = ["relic-1"]
    for idx in range(9):
        rref = f"r-extra-{idx}"
        relic_refs.append(rref)
        objects[rref] = {
            "kind": "relic",
            "definition_id": f"RELIC.EXTRA_{idx}",
            "name": f"遗物{idx}",
            "status": "normal",
            "is_used_up": False,
            "is_melted": False,
            "stack_count": 1,
        }
        descriptions[rref] = f"遗物{idx}详细说明文本。"

    map_nodes: list[JsonObj] = []
    for row in range(16):
        for col in range(3):
            next_row = [f"map:{row + 1}:{c}" for c in range(3)] if row < 15 else ["map:16:1"]
            rt = "restsite" if row in (8, 15) else ("elite" if row in (6, 11) else "monster")
            map_nodes.append(
                {"position": f"map:{row}:{col}", "room_type": rt, "children": next_row}
            )
    map_nodes.append({"position": "map:16:1", "room_type": "boss", "children": []})

    heavy_act_mechs: list[JsonObj] = [
        {
            "kind": "other",
            "definition_id": f"ENCOUNTER.A2_MECH_{idx}",
            "name": f"Act2Mech{idx}",
            "text": ("Enemy move pattern rule text " * 30).strip(),
            "owner": "act" if idx % 2 == 0 else "act:elite",
        }
        for idx in range(10)
    ]

    act2_payload = _base_run_payload(
        act=2,
        floor=24,
        position="map:6:0",
        room_type="monster",
        screen="map",
        objects=objects,
        descriptions=descriptions,
        mechanisms=heavy_act_mechs,
    )
    st = cast(JsonObj, act2_payload["state"])
    st["deck"] = deck_refs
    st["relics"] = relic_refs
    act2_payload["map"] = {
        "bosses": [{"name": "Act 2 Boss", "definition_id": "ENCOUNTER.A2_BOSS"}],
        "elite_pool": [{"name": "Act 2 Elite", "definition_id": "ENCOUNTER.A2_ELITE"}],
        "legal_destinations": ["map:7:0", "map:7:1"],
        "nodes": map_nodes,
    }
    act2_payload["guidance"] = [
        {
            "id": "guides/character/ironclad",
            "name": "CHARACTER.IRONCLAD",
            "body": "Character guidance summary. " * 40,
        },
        {
            "id": "guides/card/extra-0",
            "name": "CARD.EXTRA_0",
            "body": "Owned passive card guide text. " * 20,
        },
    ]

    cache: JsonObj = {}
    out_seg1 = _render_reply(act2_payload, cache, full=True, tool_name="run_inspect")
    assert "MECHANISMS (new):" not in out_seg1
    assert "Act2Mech0" not in out_seg1
    assert cache["mechs"] == []
    assert "nodes: map:0:0:" in out_seg1

    # Mid-act --segment-start (cur_act == last_segment_start_act == 2):
    # suppresses act MECHANISMS, emits ONLY reachable map subgraph `nodes: map:7:0:...`,
    # includes destination room type in branch summaries, uses compact 1-line DECK,
    # preserves DECK_STATS and legal_destinations, and stays well under 9,400 bytes.
    out_mid = _render_reply(
        act2_payload,
        cache,
        segment_start=True,
        tool_name="run_inspect",
        notes={"core": ["CARD.EXTRA_0"], "plan": "Take elites safely.", "other": ""},
    )
    assert "MECHANISMS (new):" not in out_mid
    assert "Act2Mech0" not in out_mid
    assert "nodes: map:0:0:" not in out_mid
    assert "nodes: map:7:0:monster->" in out_mid
    assert 'legal_destinations=["map:7:0", "map:7:1"]' in out_mid
    assert "branch map:7:0 [monster] ->" in out_mid
    assert "next_rest=" in out_mid
    assert "DECK_STATS: total=28" in out_mid
    assert (
        "DECK (28, 6/28 upgraded): 4x 打击(CARD.STRIKE_IRONCLAD,1E,A), "
        "4x 防御(CARD.DEFEND_IRONCLAD,1E,S), 战术牌0+1(CARD.EXTRA_0,1E,A)"
    ) in out_mid
    assert '  遗物0(RELIC.EXTRA_0): "遗物0详细说明文本。"' in out_mid
    assert "详细卡牌效果描述" not in out_mid
    assert len(out_mid.encode("utf-8")) <= 9400

    # New-Act --segment-start (cur_act=3 > last_segment_start_act=2) emits full map `nodes:`
    # while keeping owner=act mechanisms suppressed on run unless include_act_mechanisms=True.
    act3_payload = _base_run_payload(
        act=3,
        floor=34,
        position="map:0:0",
        room_type="event",
        screen="event",
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A3_BOSS",
                "name": "Act 3 Boss",
                "text": "Act 3 boss rule.",
                "owner": "act",
            }
        ],
    )
    act3_payload["map"] = {
        "bosses": [{"name": "Act 3 Boss", "definition_id": "ENCOUNTER.A3_BOSS"}],
        "elite_pool": [],
        "legal_destinations": ["map:1:0"],
        "nodes": [
            {"position": "map:0:0", "room_type": "event", "children": ["map:1:0"]},
            {"position": "map:1:0", "room_type": "monster", "children": []},
        ],
    }
    _render_reply(act3_payload, cache, tool_name="run_act")
    out_a3_seg = _render_reply(act3_payload, cache, segment_start=True, tool_name="run_inspect")
    assert "Act 3 boss rule." not in out_a3_seg
    assert "nodes: map:0:0:event->[map:1:0]" in out_a3_seg
    out_a3_act = _render_reply(
        act3_payload,
        cache,
        segment_start=True,
        tool_name="run_inspect",
        include_act_mechanisms=True,
    )
    assert "Act 3 boss rule." in out_a3_act

    # Mid-Act-3 BOSS2_NEXT --segment-start keeps owner=act suppressed on run screen.
    boss2_payload = _base_run_payload(
        act=3,
        floor=48,
        position="map:16:1",
        room_type="boss",
        screen="map",
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A3_BOSS_2",
                "name": "Act 3 Boss 2",
                "text": "Boss 2 special mechanic.",
                "owner": "act",
            }
        ],
    )
    cast(JsonObj, cast(JsonObj, boss2_payload["state"])["progress"])["bosses_left"] = 1
    _render_reply(boss2_payload, cache, tool_name="run_act")
    assert cache["last_segment_start_act"] == 3
    out_b2_seg = _render_reply(boss2_payload, cache, segment_start=True, tool_name="run_inspect")
    assert "Boss 2 special mechanic." not in out_b2_seg


def test_tailguard_caps_suppression_at_relay_calls_plus_8() -> None:
    near_final_rest = _base_run_payload(act=3, floor=45, position="map:13:0", screen="rewards")
    near_final_rest["map"] = {
        "bosses": [{"name": "Act 3 Boss", "definition_id": "ENCOUNTER.A3_BOSS"}],
        "elite_pool": [],
        "legal_destinations": ["map:14:0"],
        "nodes": [
            {"position": "map:13:0", "room_type": "monster", "children": ["map:14:0"]},
            {"position": "map:14:0", "room_type": "monster", "children": ["map:15:0"]},
            {"position": "map:15:0", "room_type": "restsite", "children": ["map:16:1"]},
            {"position": "map:16:1", "room_type": "boss", "children": []},
        ],
    }
    # At calls=32 (< 25 + 8 = 33), near-hard-boundary guard still suppresses on Act 3 row 13.
    assert "RELAY_RECOMMENDED" not in _render_reply(
        near_final_rest, {"calls": 31}, relay_calls=25, stop_on_act_change=True
    )
    # At calls=33 (>= 25 + 8 = 33), hard cap ends suppression and emits RELAY_RECOMMENDED.
    assert "RELAY_RECOMMENDED" in _render_reply(
        near_final_rest, {"calls": 32}, relay_calls=25, stop_on_act_change=True
    )

    # Same +8 cap applies on boss room screens for any act.
    boss_room = _base_run_payload(act=2, floor=33, position="map:16:1", room_type="boss")
    assert "RELAY_RECOMMENDED" not in _render_reply(
        boss_room, {"calls": 31}, relay_calls=25, stop_on_act_change=True
    )
    assert "RELAY_RECOMMENDED" in _render_reply(
        boss_room, {"calls": 32}, relay_calls=25, stop_on_act_change=True
    )


def test_run_notes_and_boss2_stop_defer_map_guidance_mechs_and_generated(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # 1. Intervening `run_notes` write between ACT_CHANGED and Act 2 --segment-start must NOT
    #    render or mark-seen Act 2 map, guidance, act/non-act mechanisms, or generated previews.
    act1_end = _base_run_payload(act=1, floor=17, position="map:16:3", room_type="boss")
    act1_end["map"] = {
        "bosses": [{"name": "Act 1 Boss", "definition_id": "ENCOUNTER.A1_BOSS"}],
        "elite_pool": [],
        "legal_destinations": [],
        "nodes": [{"position": "map:16:3", "room_type": "boss", "children": []}],
    }
    act2_state = _base_run_payload(
        act=2,
        floor=18,
        position="map:0:0",
        room_type="event",
        screen="event",
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A2_BOSS",
                "name": "Act 2 Boss",
                "text": "Act 2 boss heavy mechanic text.",
                "owner": "act",
            },
            {
                "kind": "keyword",
                "definition_id": None,
                "name": "Sly",
                "text": "Played automatically when discarded.",
                "owner": "card-1",
            },
        ],
    )
    act2_state["map"] = {
        "bosses": [{"name": "Act 2 Boss", "definition_id": "ENCOUNTER.A2_BOSS"}],
        "elite_pool": [{"name": "Act 2 Elite", "definition_id": "ENCOUNTER.A2_ELITE"}],
        "legal_destinations": ["map:1:0"],
        "nodes": [
            {
                "position": "map:0:0",
                "room_type": "event",
                "children": ["map:1:0"],
                "odds": {"monster": 0.5, "event": 0.5},
            },
            {"position": "map:1:0", "room_type": "monster", "children": []},
        ],
    }
    act2_state["guidance"] = [
        {
            "id": "guides/boss/a2-boss",
            "name": "ENCOUNTER.A2_BOSS",
            "body": "Act 2 boss guide body.",
        },
        {
            "id": "guides/card/strike",
            "name": "CARD.STRIKE_IRONCLAD",
            "body": "Owned card guide first seen in Act 2.",
        },
    ]
    act2_state["generated"] = {
        "card-1": [
            {
                "card": {
                    "name": "Miracle",
                    "definition_id": "CARD.MIRACLE",
                    "upgrades": 0,
                    "card_type": "skill",
                    "cost": {"energy": 0},
                    "keywords": ["retain", "exhaust"],
                    "text": "Gain 1 Energy.",
                }
            }
        ]
    }
    act2_notes_write: JsonObj = {
        **act2_state,
        "data": {"notes": {"core": [], "plan": "Prepare for Act 2 elites.", "other": ""}},
    }
    notes_read_reply: JsonObj = {
        "outcome": {"status": "completed"},
        "state": act2_state["state"],
        "data": {"notes": {"core": [], "plan": "Prepare for Act 2 elites.", "other": ""}},
    }

    server, url, _reqs = _start_fake_server(
        [act1_end, act2_state, act2_notes_write, act2_state, notes_read_reply]
    )
    try:
        assert (
            _cmd_call(
                url,
                "run_inspect",
                '{"area":"state"}',
                session="notesdefer",
                full=False,
                raw=False,
                stop_on_act_change=True,
            )
            == 0
        )
        capsys.readouterr()
        saved_a1 = cast(JsonObj, json.loads(cache_path("notesdefer").read_text("utf-8")))

        # Dying turn transitions Act 1 -> Act 2: defers map, guidance, mechs, and generated.
        assert (
            _cmd_call(
                url,
                "run_act",
                '{"steps":[{"kind":"interact","action":"a-proc"}]}',
                session="notesdefer",
                full=False,
                raw=False,
                stop_on_act_change=True,
            )
            == 0
        )
        out_act_stop = capsys.readouterr().out
        assert "ACT_CHANGED: 1 -> 2" in out_act_stop
        assert "GENERATED (new):" not in out_act_stop
        assert "Miracle" not in out_act_stop
        assert "MECHANISMS (new):" not in out_act_stop
        assert "GUIDANCE (new):" not in out_act_stop
        assert "Map: bosses=[Act 2 Boss" not in out_act_stop

        # Dying segment writes notes before exiting: must stay compact and NOT pollute cache.
        assert (
            _cmd_call(
                url,
                "run_notes",
                '{"mode":"write","plan":"Prepare for Act 2 elites."}',
                session="notesdefer",
                full=False,
                raw=False,
                stop_on_act_change=True,
            )
            == 0
        )
        out_notes = capsys.readouterr().out
        assert "OUTCOME: status=completed" in out_notes
        assert "Map: bosses=[Act 2 Boss" not in out_notes
        assert "nodes: map:0:0:" not in out_notes
        assert "GUIDANCE (new):" not in out_notes
        assert "Act 2 boss guide body." not in out_notes
        assert "MECHANISMS (new):" not in out_notes
        assert "Act 2 boss heavy mechanic text." not in out_notes
        assert "Played automatically when discarded." not in out_notes
        assert "GENERATED (new):" not in out_notes
        assert "Miracle" not in out_notes

        saved_after_notes = cast(JsonObj, json.loads(cache_path("notesdefer").read_text("utf-8")))
        assert saved_after_notes["map_topo_hash"] == saved_a1["map_topo_hash"]
        assert saved_after_notes["map_odds"] == saved_a1["map_odds"]
        assert saved_after_notes["mechs"] == saved_a1["mechs"]
        assert saved_after_notes["gen"] == saved_a1["gen"]
        assert saved_after_notes["guidance"] == saved_a1["guidance"]
        assert saved_after_notes["guidance_first_act"] == saved_a1["guidance_first_act"]
        assert saved_after_notes["guidance_subjects"] == saved_a1["guidance_subjects"]

        # Act 2 --segment-start receives ALL of Act 2 map, guidance, act+non-act mechs, and gen!
        assert (
            _cmd_call(
                url,
                "run_inspect",
                '{"area":"state"}',
                session="notesdefer",
                full=False,
                raw=False,
                segment_start=True,
                stop_on_act_change=True,
            )
            == 0
        )
        out_a2_seg = capsys.readouterr().out
        assert "Map: bosses=[Act 2 Boss(ENCOUNTER.A2_BOSS)]" in out_a2_seg
        assert "nodes: map:0:0:event->[map:1:0]" in out_a2_seg
        assert "Act 2 boss guide body." in out_a2_seg
        assert "Owned card guide first seen in Act 2." in out_a2_seg
        assert "Act 2 boss heavy mechanic text." not in out_a2_seg
        assert "Played automatically when discarded." in out_a2_seg
        assert "GENERATED (new):" in out_a2_seg
        assert "Miracle (CARD.MIRACLE)" in out_a2_seg
    finally:
        server.shutdown()

    # 2. BOSS2_NEXT with stop_before_boss2=True also defers MECHANISMS and GENERATED without
    #    marking them seen, so Boss 2 --segment-start receives both intact.
    b2_cache: JsonObj = {
        "last_act": 3,
        "last_segment_start_act": 3,
        "last_bosses_left": 2,
    }
    b2_payload = _base_run_payload(
        act=3,
        floor=48,
        position="map:16:3",
        room_type="boss",
        screen="map",
        mechanisms=[
            {
                "kind": "keyword",
                "definition_id": None,
                "name": "Wither",
                "text": "Card decays after play.",
                "owner": "card-1",
            }
        ],
    )
    cast(JsonObj, cast(JsonObj, b2_payload["state"])["progress"])["bosses_left"] = 1
    b2_payload["generated"] = {
        "card-1": [
            {
                "card": {
                    "name": "Shiv",
                    "definition_id": "CARD.SHIV",
                    "upgrades": 0,
                    "card_type": "attack",
                    "cost": {"energy": 0},
                    "keywords": ["exhaust"],
                    "text": "Deal 4 damage.",
                }
            }
        ]
    }
    out_b2_stop = _render_reply(
        b2_payload, b2_cache, stop_before_boss2=True, tool_name="combat_act"
    )
    assert "BOSS2_NEXT: bosses_left=1" in out_b2_stop
    assert "MECHANISMS (new):" not in out_b2_stop
    assert "Card decays after play." not in out_b2_stop
    assert "GENERATED (new):" not in out_b2_stop
    assert "Shiv" not in out_b2_stop
    assert b2_cache["mechs"] == []
    assert b2_cache["gen"] == []

    out_b2_seg = _render_reply(
        b2_payload, b2_cache, segment_start=True, stop_before_boss2=True, tool_name="run_inspect"
    )
    assert "Card decays after play." in out_b2_seg
    assert "Shiv (CARD.SHIV)" in out_b2_seg


def _make_full_act_map_nodes(rows: int = 16, cols: int = 3) -> list[JsonObj]:
    nodes: list[JsonObj] = []
    for row in range(rows):
        for col in range(cols):
            if row < rows - 1:
                next_cols = [c for c in (col, (col + 1) % cols) if c < cols]
                children = [f"map:{row + 1}:{c}" for c in dict.fromkeys(next_cols)]
            else:
                children = [f"map:{rows}:1"]
            if row == 0:
                rt = "event"
            elif row in (8, rows - 1):
                rt = "restsite"
            elif row in (6, 11):
                rt = "elite"
            elif row in (5, 10):
                rt = "shop"
            else:
                rt = "monster"
            nodes.append({"position": f"map:{row}:{col}", "room_type": rt, "children": children})
    nodes.append({"position": f"map:{rows}:1", "room_type": "boss", "children": []})
    return nodes


def _make_heavy_deck_and_relics(
    *,
    deck_size: int = 30,
    relic_count: int = 15,
) -> tuple[list[str], list[str], dict[str, object], dict[str, object]]:
    objects: dict[str, object] = {}
    descriptions: dict[str, object] = {}
    deck_refs: list[str] = []
    for idx in range(deck_size):
        ref = f"c-deck-{idx}"
        deck_refs.append(ref)
        objects[ref] = {
            "kind": "card",
            "definition_id": f"CARD.DECK_CARD_{idx % 18}",
            "name": f"CardName{idx % 18}",
            "upgrades": 1 if idx < 10 else 0,
            "card_type": "attack" if idx % 3 == 0 else ("skill" if idx % 3 == 1 else "power"),
            "rarity": "uncommon" if idx % 2 == 0 else "common",
            "cost": {"energy": 1 if idx % 4 != 0 else 0},
            "keywords": [],
        }
        descriptions[ref] = f"Detailed card rule text for card {idx % 18} with scaling effect."
    relic_refs: list[str] = ["relic-1"]
    for idx in range(max(0, relic_count - 1)):
        rref = f"r-owned-{idx}"
        relic_refs.append(rref)
        objects[rref] = {
            "kind": "relic",
            "definition_id": f"RELIC.OWNED_{idx}",
            "name": f"OwnedRelic{idx}",
            "status": "normal",
            "is_used_up": False,
            "is_melted": False,
            "stack_count": 1,
        }
        descriptions[rref] = f"Owned relic {idx} passive trigger description."
    return deck_refs, relic_refs, objects, descriptions


def test_f1_full_budget_keeps_neow_and_defers_character_boss_until_step2() -> None:
    objects: dict[str, object] = {}
    descriptions: dict[str, object] = {}
    actions: list[JsonObj] = []
    for idx in range(3):
        oref = f"opt-relic-{idx}"
        objects[oref] = {
            "kind": "option",
            "definition_id": f"RELIC.NEOW_OPT_{idx}",
            "name": f"NeowRelic{idx}",
        }
        descriptions[oref] = f"Receive NeowRelic{idx} with strong Act 1 blessing effect."
        actions.append(
            {
                "ref": f"act-neow-{idx}",
                "label": f"Blessing {idx}",
                "enabled": True,
                "subject": oref,
            }
        )
    f1 = _base_run_payload(
        act=1,
        floor=1,
        position="map:0:0",
        room_type="event",
        screen="event",
        actions=actions,
        objects=objects,
        descriptions=descriptions,
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A1_BOSS",
                "name": "Act 1 Boss",
                "text": "Raw boss move table. " * 120,
                "owner": "act",
            },
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A1_ELITE_0",
                "name": "Act 1 Elite 0",
                "text": "Raw elite move table. " * 120,
                "owner": "act:elite",
            },
        ],
    )
    cast(JsonObj, f1["state"])["event"] = {
        "ref": "ev-neow",
        "name": "Neow",
        "definition_id": "EVENT.NEOW",
        "ancient": True,
    }
    cast(JsonObj, f1["descriptions"])["ev-neow"] = "Choose a blessing to begin the run."
    f1["map"] = {
        "bosses": [{"name": "Act 1 Boss", "definition_id": "ENCOUNTER.A1_BOSS"}],
        "elite_pool": [
            {"name": "Act 1 Elite 0", "definition_id": "ENCOUNTER.A1_ELITE_0"},
            {"name": "Act 1 Elite 1", "definition_id": "ENCOUNTER.A1_ELITE_1"},
        ],
        "legal_destinations": ["map:1:0", "map:1:1", "map:1:2"],
        "nodes": _make_full_act_map_nodes(rows=16, cols=3),
    }
    # Server sends character & boss & elite_pool guides BEFORE neow/relic guides;
    # priority ordering must keep neow + offered relics (P0), exclude elite_pool,
    # and defer character (P2) / boss (P1) cleanly to <= 9,400 bytes!
    f1["guidance"] = [
        {
            "id": "guides/character/ironclad",
            "name": "CHARACTER.IRONCLAD",
            "body": "Character comprehensive strategy guide. " * 90,
        },
        {
            "id": "guides/boss/a1-boss",
            "name": "ENCOUNTER.A1_BOSS",
            "body": "Act 1 Boss scaling and threshold plan. " * 70,
        },
        {
            "id": "guides/elite/a1-elite-0",
            "name": "ENCOUNTER.A1_ELITE_0",
            "body": "Act 1 Elite 0 fight breakdown. " * 60,
        },
        {
            "id": "guides/event/neow",
            "name": "EVENT.NEOW",
            "body": "Neow opening blessing tier list and HP tradeoff.",
        },
        {
            "id": "guides/relic/neow-opt-0",
            "name": "RELIC.NEOW_OPT_0",
            "body": "NeowRelic0 evaluation for Act 1 elites.",
        },
        {
            "id": "guides/relic/neow-opt-1",
            "name": "RELIC.NEOW_OPT_1",
            "body": "NeowRelic1 evaluation for scaling.",
        },
    ]

    cache: JsonObj = {}
    out_f1 = _render_reply(f1, cache, full=True, tool_name="run_inspect")
    assert len(out_f1.encode("utf-8")) <= 9400
    assert "EVENT: ev-neow | Neow (EVENT.NEOW) [ancient]" in out_f1
    assert "ACTIONS:" in out_f1
    assert "Neow opening blessing tier list" in out_f1
    assert "NeowRelic0 evaluation for Act 1 elites." in out_f1
    assert "NeowRelic1 evaluation for scaling." in out_f1
    # owner=act / act:elite mechanisms and elite_pool guides excluded on phase=run
    assert "Raw boss move table." not in out_f1
    assert "Raw elite move table." not in out_f1
    assert "Act 1 Elite 0 fight breakdown." not in out_f1
    assert cache["mechs"] == []
    assert "guides/elite/a1-elite-0" not in cast(JsonObj, cache["guidance"])
    # Character guide deferred on F1 due to byte budget and rolled back from seen_guidance
    assert "OVERFLOW: deferred " in out_f1
    assert "sts2_cli overflow" in out_f1
    assert "Character comprehensive strategy guide." not in out_f1
    assert "guides/character/ironclad" not in cast(JsonObj, cache["guidance"])

    # Step 2 (non-crowded map screen): deferred character/boss guides auto-emit automatically!
    step2 = _base_run_payload(act=1, floor=1, position="map:0:0", room_type="event", screen="map")
    step2["map"] = f1["map"]
    step2["guidance"] = f1["guidance"]
    out_step2 = _render_reply(step2, cache, tool_name="run_act")
    assert len(out_step2.encode("utf-8")) <= 9400
    assert "Character comprehensive strategy guide." in out_step2
    assert "Act 1 Elite 0 fight breakdown." not in out_step2
    assert "OVERFLOW:" not in out_step2


def test_act3_entry_segment_start_under_budget_preserves_actions_map_deck_and_ancient() -> None:
    deck_refs, relic_refs, objects, descriptions = _make_heavy_deck_and_relics(
        deck_size=30, relic_count=15
    )
    actions: list[JsonObj] = []
    for idx in range(3):
        oref = f"a3-opt-{idx}"
        objects[oref] = {
            "kind": "option",
            "definition_id": f"RELIC.A3_ANC_{idx}",
            "name": f"AncientRelic{idx}",
        }
        descriptions[oref] = f"Ancient relic {idx} permanent run modifier."
        actions.append(
            {
                "ref": f"act-a3-{idx}",
                "label": f"Take AncientRelic{idx}",
                "enabled": True,
                "subject": oref,
            }
        )

    act3 = _base_run_payload(
        act=3,
        floor=35,
        position="map:0:0",
        room_type="event",
        screen="event",
        actions=actions,
        objects=objects,
        descriptions=descriptions,
        mechanisms=[
            {
                "kind": "other",
                "definition_id": f"ENCOUNTER.A3_BOSS_{i}",
                "name": f"Act3Boss{i}",
                "text": "Heavy boss move logic. " * 100,
                "owner": "act",
            }
            for i in range(2)
        ]
        + [
            {
                "kind": "other",
                "definition_id": f"ENCOUNTER.A3_ELITE_{i}",
                "name": f"Act3Elite{i}",
                "text": "Heavy elite move logic. " * 80,
                "owner": "act:elite",
            }
            for i in range(3)
        ],
    )
    st = cast(JsonObj, act3["state"])
    st["deck"] = deck_refs
    st["relics"] = relic_refs
    cast(JsonObj, st["progress"])["bosses_left"] = 2
    st["event"] = {
        "ref": "ev-a3-anc",
        "name": "Act 3 Ancient",
        "definition_id": "EVENT.A3_ANCIENT",
        "ancient": True,
    }
    cast(JsonObj, act3["descriptions"])["ev-a3-anc"] = "Choose one of three ancient relics."
    act3["map"] = {
        "bosses": [
            {"name": "Act3Boss0", "definition_id": "ENCOUNTER.A3_BOSS_0"},
            {"name": "Act3Boss1", "definition_id": "ENCOUNTER.A3_BOSS_1"},
        ],
        "elite_pool": [
            {"name": "Act3Elite0", "definition_id": "ENCOUNTER.A3_ELITE_0"},
            {"name": "Act3Elite1", "definition_id": "ENCOUNTER.A3_ELITE_1"},
            {"name": "Act3Elite2", "definition_id": "ENCOUNTER.A3_ELITE_2"},
        ],
        "legal_destinations": ["map:1:0", "map:1:1", "map:1:2"],
        "nodes": _make_full_act_map_nodes(rows=16, cols=3),
    }
    act3["guidance"] = [
        {
            "id": "guides/character/ironclad",
            "name": "CHARACTER.IRONCLAD",
            "body": "Act 3 character guide details. " * 70,
        },
        {
            "id": "guides/boss/a3-boss-0",
            "name": "ENCOUNTER.A3_BOSS_0",
            "body": "Act3Boss0 mechanic preparation guide. " * 45,
        },
        {
            "id": "guides/boss/a3-boss-1",
            "name": "ENCOUNTER.A3_BOSS_1",
            "body": "Act3Boss1 mechanic preparation guide. " * 45,
        },
        {
            "id": "guides/elite/a3-elite-0",
            "name": "ENCOUNTER.A3_ELITE_0",
            "body": "Act3Elite0 fight tips. " * 40,
        },
        {
            "id": "guides/event/a3-ancient",
            "name": "EVENT.A3_ANCIENT",
            "body": "Act 3 Ancient priority ranking and synergy notes.",
        },
        {
            "id": "guides/relic/a3-anc-0",
            "name": "RELIC.A3_ANC_0",
            "body": "AncientRelic0 evaluation for double boss.",
        },
    ]

    # Pre-seed cache from Act 2 so this is a genuine new-Act --segment-start.
    cache: JsonObj = {
        "game_instance_id": "game-1",
        "run_id": "run-1",
        "last_act": 2,
        "last_segment_start_act": 2,
        "defs": {f"REL:RELIC.OWNED_{i}": descriptions[f"r-owned-{i}"] for i in range(14)}
        | {"REL:RELIC.BURNING_BLOOD": "At the end of combat, heal 6 HP."},
    }
    out = _render_reply(
        act3,
        cache,
        segment_start=True,
        tool_name="run_inspect",
        notes={"core": ["CARD.DECK_CARD_0"], "plan": "Prep for double boss.", "other": ""},
    )
    assert len(out.encode("utf-8")) <= 9400
    assert "ACTIONS:" in out
    assert "act-a3-0" in out
    assert "act-a3-2" in out
    assert "Map: bosses=[Act3Boss0(ENCOUNTER.A3_BOSS_0), Act3Boss1(ENCOUNTER.A3_BOSS_1)]" in out
    assert "nodes: map:0:0:event->" in out
    assert "DECK_STATS: total=30" in out
    assert "DECK (30, 10/30 upgraded):" in out
    assert "Act 3 Ancient priority ranking and synergy notes." in out
    assert "AncientRelic0 evaluation for double boss." in out
    assert "Heavy boss move logic." not in out
    assert "Heavy elite move logic." not in out
    assert "Act3Elite0 fight tips." not in out


def test_boss2_segment_start_and_combat_turn1_always_emit_boss2_guide_and_mech() -> None:
    deck_refs, relic_refs, objects, descriptions = _make_heavy_deck_and_relics(
        deck_size=30, relic_count=15
    )
    boss2_run = _base_run_payload(
        act=3,
        floor=50,
        position="map:16:1",
        room_type="boss",
        screen="map",
        actions=[
            {
                "ref": "act-enter-boss2",
                "label": "Enter Boss 2",
                "enabled": True,
                "destination": "map:17:1",
            }
        ],
        objects=objects,
        descriptions=descriptions,
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A3_BOSS_2",
                "name": "Final Boss 2",
                "text": "Boss 2 phase transition rule.",
                "owner": "act",
            },
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.DEAD_ELITE_1",
                "name": "Dead Elite 1",
                "text": "Dead Act 3 elite move list. " * 100,
                "owner": "act:elite",
            },
        ],
    )
    st = cast(JsonObj, boss2_run["state"])
    st["deck"] = deck_refs
    st["relics"] = relic_refs
    cast(JsonObj, st["progress"])["bosses_left"] = 1
    boss2_run["map"] = {
        "bosses": [{"name": "Final Boss 2", "definition_id": "ENCOUNTER.A3_BOSS_2"}],
        "elite_pool": [{"name": "Dead Elite 1", "definition_id": "ENCOUNTER.DEAD_ELITE_1"}],
        "legal_destinations": ["map:17:1"],
        "nodes": [
            {"position": "map:16:1", "room_type": "boss", "children": ["map:17:1"]},
            {"position": "map:17:1", "room_type": "boss", "children": []},
        ],
    }
    boss2_run["guidance"] = [
        {
            "id": "guides/boss/a3-boss-2",
            "name": "ENCOUNTER.A3_BOSS_2",
            "body": "Final Boss 2 kill order and phase-2 survival guide.",
        },
        {
            "id": "guides/elite/dead-elite-1",
            "name": "ENCOUNTER.DEAD_ELITE_1",
            "body": "Dead Act 3 elite guide.",
        },
    ]

    cache: JsonObj = {
        "game_instance_id": "game-1",
        "run_id": "run-1",
        "last_act": 3,
        "last_segment_start_act": 3,
        "defs": {f"REL:RELIC.OWNED_{i}": descriptions[f"r-owned-{i}"] for i in range(14)}
        | {"REL:RELIC.BURNING_BLOOD": "At the end of combat, heal 6 HP."},
    }
    out_run = _render_reply(boss2_run, cache, segment_start=True, tool_name="run_inspect")
    assert len(out_run.encode("utf-8")) <= 9400
    assert "Dead Act 3 elite move list." not in out_run
    assert "Dead Act 3 elite guide." not in out_run
    assert "Boss 2 phase transition rule." not in out_run
    assert "Final Boss 2 kill order and phase-2 survival guide." in out_run
    # Confirm Boss 2 guidance IS now cached in seen_guidance before combat entry!
    assert "guides/boss/a3-boss-2" in cast(JsonObj, cache["guidance"])

    # Now enter Boss 2 Combat Turn 1 (phase="combat", NOT segment_start, NOT full):
    # Even though seen_guidance ALREADY cached Boss 2's guide on the Run screen,
    # Combat Turn 1 MUST emit both active Boss 2 guidance AND Boss 2 mechanism!
    boss2_combat = _combat_payload(
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A3_BOSS_2",
                "name": "Final Boss 2",
                "text": "Boss 2 phase transition rule.",
                "owner": "encounter",
            }
        ]
    )
    cast(JsonObj, boss2_combat["location"])["node_id"] = "node-boss-2"
    cast(JsonObj, boss2_combat["state"])["progress"] = {
        "acts": 3,
        "act": 3,
        "floor": 51,
        "position": "map:17:1",
        "room_type": "boss",
        "bosses_left": 1,
    }
    cast(JsonObj, boss2_combat["state"])["enemies"] = [
        {
            "ref": "enemy-boss2",
            "name": "Final Boss 2",
            "definition_id": "MONSTER.A3_BOSS_2",
            "hp": 450,
            "max_hp": 450,
            "block": 0,
            "intents": [{"type": "attack", "damage_per_hit": 20, "hits": 2}],
            "powers": [],
        }
    ]
    boss2_combat["encounter"] = {
        "name": "Final Boss 2",
        "definition_id": "ENCOUNTER.A3_BOSS_2",
    }
    boss2_combat["guidance"] = [
        {
            "id": "guides/boss/a3-boss-2",
            "name": "ENCOUNTER.A3_BOSS_2",
            "body": "Final Boss 2 kill order and phase-2 survival guide.",
        }
    ]
    out_t1 = _render_reply(boss2_combat, cache, tool_name="combat_inspect")
    assert len(out_t1.encode("utf-8")) <= 9400
    assert "Final Boss 2 kill order and phase-2 survival guide." in out_t1
    assert "Boss 2 phase transition rule." in out_t1

    # Turn 2 of the same Boss 2 combat deduplicates both cleanly.
    cast(JsonObj, boss2_combat["state"])["turn"] = 2
    out_t2 = _render_reply(boss2_combat, cache, tool_name="combat_act")
    assert "Final Boss 2 kill order and phase-2 survival guide." not in out_t2
    assert "Boss 2 phase transition rule." not in out_t2


def test_late_act_shop_segment_start_keeps_offers_actions_and_reachable_map() -> None:
    deck_refs, relic_refs, objects, descriptions = _make_heavy_deck_and_relics(
        deck_size=30, relic_count=15
    )
    offers: list[JsonObj] = []
    actions: list[JsonObj] = []
    # Build ~3.5KB of realistic shop offers (12 cards/relics/potions + card removal).
    for idx in range(12):
        cref = f"shop-item-{idx}"
        objects[cref] = {
            "kind": "card",
            "definition_id": f"CARD.SHOP_{idx}",
            "name": f"ShopCard{idx}",
            "upgrades": 0,
            "card_type": "attack" if idx % 2 == 0 else "skill",
            "rarity": "rare" if idx < 3 else "uncommon",
            "cost": {"energy": 1},
            "keywords": ["exhaust"] if idx % 4 == 0 else [],
        }
        descriptions[cref] = (
            f"ShopCard{idx} detailed effect description dealing damage, gaining block, "
            f"drawing cards, and applying status effects to enemies in combat ({idx})."
        )
        oref = f"shop-offer-{idx}"
        aref = f"act-buy-{idx}"
        offers.append(
            {
                "ref": oref,
                "kind": "card",
                "price": 65 + idx * 10,
                "contents": [cref],
                "actions": [aref],
            }
        )
        actions.append(
            {
                "ref": aref,
                "label": f"Buy ShopCard{idx}",
                "enabled": True,
                "subject": oref,
                "cost": {"gold": 65 + idx * 10},
            }
        )
    actions.append(
        {"ref": "act-leave", "label": "Leave Shop", "enabled": True, "operation": "leave_shop"}
    )

    shop = _base_run_payload(
        act=3,
        floor=45,
        position="map:10:0",
        room_type="shop",
        screen="shop",
        offers=offers,
        actions=actions,
        objects=objects,
        descriptions=descriptions,
        mechanisms=[],
    )
    st = cast(JsonObj, shop["state"])
    st["deck"] = deck_refs
    st["relics"] = relic_refs
    shop["map"] = {
        "bosses": [{"name": "Act3Boss0", "definition_id": "ENCOUNTER.A3_BOSS_0"}],
        "elite_pool": [],
        "legal_destinations": ["map:11:0", "map:11:1"],
        "nodes": _make_full_act_map_nodes(rows=16, cols=3),
    }
    shop["guidance"] = [
        {
            "id": "guides/character/ironclad",
            "name": "CHARACTER.IRONCLAD",
            "body": "Late game character deck building guide. " * 65,
        },
        {
            "id": "guides/boss/a3-boss-0",
            "name": "ENCOUNTER.A3_BOSS_0",
            "body": "Act 3 boss shop purchase priorities. " * 50,
        },
        {
            "id": "guides/card/shop-0",
            "name": "CARD.SHOP_0",
            "body": "ShopCard0 is premium late-act scaling.",
        },
    ]

    topo_hash_seed = _render_reply(shop, {}, full=True, tool_name="run_inspect")
    assert "nodes: map:0:0:event->" in topo_hash_seed

    cache: JsonObj = {}
    _render_reply(shop, cache, full=True, tool_name="run_inspect")
    out_shop = _render_reply(
        shop,
        cache,
        segment_start=True,
        tool_name="run_inspect",
        notes={"core": ["CARD.DECK_CARD_0"], "plan": "Spend gold before boss.", "other": ""},
    )
    assert len(out_shop.encode("utf-8")) <= 9400
    assert "OFFERS:" in out_shop
    assert "shop-offer-0" in out_shop
    assert "shop-offer-11" in out_shop
    assert "ACTIONS:" in out_shop
    assert "act-buy-11" in out_shop
    assert "act-leave" in out_shop
    assert "nodes: map:0:0:" not in out_shop
    assert "nodes: map:11:0:elite->" in out_shop
    assert "branch map:11:0 [elite] ->" in out_shop
    assert "DECK (30, 10/30 upgraded):" in out_shop
    assert "ShopCard0 is premium late-act scaling." in out_shop

    # Also verify live non-map Shop screen where Mod sets legal_destinations=None:
    # reachable_only seeds forward BFS from current_position's children (omitting rows 0..10)!
    shop_null_legal = dict(shop)
    shop_null_legal["state"] = {
        **cast(JsonObj, shop["state"]),
        "progress": {
            **cast(JsonObj, cast(JsonObj, shop["state"])["progress"]),
            "position": "map:10:1",
        },
    }
    shop_null_legal["map"] = {**cast(JsonObj, shop["map"]), "legal_destinations": None}
    out_shop_null = _render_reply(
        shop_null_legal,
        cache,
        segment_start=True,
        tool_name="run_inspect",
        notes={"core": ["CARD.DECK_CARD_0"], "plan": "Spend gold before boss.", "other": ""},
    )
    assert len((out_shop_null + "\n").encode("utf-8")) <= 9400
    assert "OFFERS:" in out_shop_null
    assert "ACTIONS:" in out_shop_null
    assert "map:0:0:event" not in out_shop_null
    assert "map:10:0:" not in out_shop_null
    assert "map:10:1:" not in out_shop_null
    assert "nodes: map:11:1:elite->" in out_shop_null
    assert "map:11:2:elite->" in out_shop_null
    assert "map:11:0:elite->" not in out_shop_null
    assert "ShopCard0 is premium late-act scaling." in out_shop_null


def test_mid_act_reachable_map_subgraph_and_branch_room_types() -> None:
    map_nodes: list[JsonObj] = [
        {"position": "map:0:0", "room_type": "event", "children": ["map:1:0", "map:1:1"]},
        {"position": "map:1:0", "room_type": "monster", "children": ["map:2:0"]},
        {"position": "map:1:1", "room_type": "shop", "children": ["map:2:1"]},
        {"position": "map:2:0", "room_type": "elite", "children": ["map:3:0"]},
        {"position": "map:2:1", "room_type": "restsite", "children": ["map:3:0"]},
        {"position": "map:3:0", "room_type": "boss", "children": []},
    ]
    payload = _base_run_payload(
        act=2, floor=20, position="map:1:0", room_type="monster", screen="map"
    )
    payload["map"] = {
        "bosses": [{"name": "Act2Boss", "definition_id": "ENCOUNTER.A2_BOSS"}],
        "elite_pool": [],
        "legal_destinations": ["map:2:0", "map:2:1"],
        "nodes": map_nodes,
    }
    cache: JsonObj = {}
    out_full = _render_reply(payload, cache, full=True, tool_name="run_inspect")
    assert "nodes: map:0:0:event->[map:1:0,map:1:1] | map:1:0:monster->[map:2:0]" in out_full
    assert "branch map:2:0 [elite] ->" in out_full
    assert "branch map:2:1 [restsite] ->" in out_full

    # Mid-act --segment-start emits ONLY forward-reachable nodes from legal_destinations.
    out_mid = _render_reply(payload, cache, segment_start=True, tool_name="run_inspect")
    assert "map:0:0:event" not in out_mid
    assert "map:1:0:monster" not in out_mid
    assert "map:1:1:shop" not in out_mid
    assert (
        "nodes: map:2:0:elite->[map:3:0] | map:2:1:restsite->[map:3:0] | map:3:0:boss->[]"
        in out_mid
    )
    assert "branch map:2:0 [elite] ->" in out_mid
    assert "branch map:2:1 [restsite] ->" in out_mid

    # Explicit map inspect (data={"map": ...}) emits full act nodes even on mid-act segment_start.
    map_inspect_payload = dict(payload)
    map_inspect_payload["data"] = {"map": payload["map"]}
    out_map_cmd = _render_reply(
        map_inspect_payload,
        cache,
        segment_start=True,
        force_map_topology=True,
        tool_name="run_inspect",
    )
    assert "nodes: map:0:0:event->[map:1:0,map:1:1]" in out_map_cmd

    # Non-map screen with legal_destinations=None seeds from current_position's children.
    null_legal_pos = dict(payload)
    null_legal_pos["map"] = {**cast(JsonObj, payload["map"]), "legal_destinations": None}
    out_from_pos = _render_reply(null_legal_pos, cache, segment_start=True, tool_name="run_inspect")
    assert "map:0:0:event" not in out_from_pos
    assert "map:1:0:monster" not in out_from_pos
    assert "map:2:1:restsite" not in out_from_pos
    assert "nodes: map:2:0:elite->[map:3:0] | map:3:0:boss->[]" in out_from_pos

    # Boss room (no children) with legal_destinations=None emits ONLY the boss node.
    boss_pos = _base_run_payload(
        act=2, floor=33, position="map:3:0", room_type="boss", screen="rewards"
    )
    boss_pos["map"] = {**cast(JsonObj, payload["map"]), "legal_destinations": None}
    out_boss_only = _render_reply(boss_pos, cache, segment_start=True, tool_name="run_inspect")
    assert "map:0:0:event" not in out_boss_only
    assert "nodes: map:3:0:boss->[]" in out_boss_only

    # Neither legal_destinations nor current_position resolves -> falls back to all nodes.
    unknown_pos = _base_run_payload(
        act=2, floor=20, position="map:99:9", room_type="event", screen="event"
    )
    unknown_pos["map"] = {**cast(JsonObj, payload["map"]), "legal_destinations": None}
    out_fallback = _render_reply(unknown_pos, cache, segment_start=True, tool_name="run_inspect")
    assert "nodes: map:0:0:event->[map:1:0,map:1:1]" in out_fallback


def test_combat_pile_rules_spillover_overflow_cmd_and_auto_reemit(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    combat = _combat_payload(mechanisms=[])
    st = cast(JsonObj, combat["state"])
    st["end_turn_preview"] = {
        "certainty": "exact",
        "incoming_attack_damage": 12,
        "block_before_enemies": 5,
        "player_hp_loss": 7,
        "player_hp_after": 58,
        "lethal": False,
        "uncertain_factors": [],
    }
    objs = cast(JsonObj, combat["objects"])
    descs = cast(JsonObj, combat["descriptions"])
    draw_refs: list[str] = []
    # Create 45 distinct hexed cards in draw pile -> >10KB of PILE_CARD_RULES (new)!
    for idx in range(45):
        ref = f"c-hex-{idx}"
        draw_refs.append(ref)
        objs[ref] = {
            "kind": "card",
            "definition_id": f"CARD.HEXED_{idx}",
            "name": f"HexedCard{idx}",
            "upgrades": 0,
            "card_type": "skill",
            "rarity": "uncommon",
            "cost": {"energy": 1},
            "keywords": ["ethereal"],
        }
        descs[ref] = (
            f"Hexed card {idx} long combat rule text: when played gain block, trigger hex "
            f"side effects, and exhaust at end of turn with detailed rider text #{idx}. " * 2
        ).strip()
    cast(JsonObj, st["piles"])["draw"] = draw_refs

    server, url, _reqs = _start_fake_server([combat, combat, combat, combat])
    try:
        # Path 1: Turn 1 overflows -> calling `sts2_cli overflow` prints deferred rules AND marks
        # them seen so Turn 2 does NOT re-emit them and a follow-up `overflow` reports none.
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "ovf-combat", "state", "combat"],
        )
        assert _cli_main() == 0
        out1 = capsys.readouterr().out
        assert len(out1.encode("utf-8")) <= 9400
        assert "HAND (" in out1
        assert "ENEMIES:" in out1
        assert "END_TURN:" in out1
        assert "PILE_CARD_RULES (new):" in out1
        assert "HexedCard0 (CARD.HEXED_0)" in out1
        assert "HexedCard44 (CARD.HEXED_44)" not in out1
        assert "OVERFLOW: deferred " in out1
        assert "pile_card_rules" in out1

        # `sts2_cli overflow` prints the full deferred PILE_CARD_RULES lines and marks them seen.
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "ovf-combat", "overflow"],
        )
        assert _cli_main() == 0
        out_ovf = capsys.readouterr().out
        assert "PILE_CARD_RULES (deferred):" in out_ovf
        assert "HexedCard44 (CARD.HEXED_44)" in out_ovf

        # Next call: deferred rules were already read via `sts2_cli overflow`, so no cascade.
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "ovf-combat", "state", "combat"],
        )
        assert _cli_main() == 0
        out2 = capsys.readouterr().out
        assert len(out2.encode("utf-8")) <= 9400
        assert "PILE_CARD_RULES (new):" not in out2
        assert "HexedCard44 (CARD.HEXED_44)" not in out2
        assert "OVERFLOW:" not in out2

        # After `sts2_cli overflow` consumed the deferred lines, `sts2_cli overflow` reports none.
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "ovf-combat", "overflow"],
        )
        assert _cli_main() == 0
        assert capsys.readouterr().out.strip() == "OVERFLOW: none"

        # Path 2: Without calling `sts2_cli overflow`, the next call auto-emits the deferred tail!
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "ovf-auto", "state", "combat"],
        )
        assert _cli_main() == 0
        out_auto1 = capsys.readouterr().out
        assert "OVERFLOW: deferred " in out_auto1
        assert "HexedCard44 (CARD.HEXED_44)" not in out_auto1

        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "ovf-auto", "state", "combat"],
        )
        assert _cli_main() == 0
        out_auto2 = capsys.readouterr().out
        assert len(out_auto2.encode("utf-8")) <= 9400
        assert "PILE_CARD_RULES (new):" in out_auto2
        assert "HexedCard44 (CARD.HEXED_44)" in out_auto2
        assert "HexedCard0 (CARD.HEXED_0)" not in out_auto2
        assert "OVERFLOW:" not in out_auto2
    finally:
        server.shutdown()

    # --no-budget / max_bytes=None disables spillover guard cleanly.
    out_unbounded = _render_reply(combat, {}, full=True, max_bytes=None, tool_name="combat_inspect")
    assert len(out_unbounded.encode("utf-8")) > 9400
    assert "HexedCard44 (CARD.HEXED_44)" in out_unbounded
    assert "OVERFLOW:" not in out_unbounded


def test_cli_flags_generated_mech_spillover_and_env_max_bytes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # Generated + Mechanisms spillover rollback and auto-reemit.
    payload = _base_run_payload(
        mechanisms=[
            {
                "kind": "other",
                "definition_id": f"EVENT.RULE_{i}",
                "name": f"EventRule{i}",
                "text": f"Detailed event mechanism rule #{i} " * 15,
                "owner": "event",
            }
            for i in range(6)
        ]
    )
    payload["generated"] = {
        "card-1": [
            {
                "card": {
                    "name": f"GenCard{i}",
                    "definition_id": f"CARD.GEN_{i}",
                    "upgrades": 0,
                    "card_type": "skill",
                    "cost": {"energy": 0},
                    "keywords": ["exhaust"],
                    "text": f"Generated preview text #{i} " * 12,
                }
            }
            for i in range(6)
        ]
    }
    cache: JsonObj = {}
    out1 = _render_reply(payload, cache, max_bytes=2000, tool_name="run_inspect")
    assert len(out1.encode("utf-8")) <= 2000
    assert "OVERFLOW: deferred " in out1
    assert "generated" in out1
    assert "mechanisms" in out1
    out2 = _render_reply(payload, cache, max_bytes=9400, tool_name="run_inspect")
    assert "GenCard5 (CARD.GEN_5)" in out2
    assert "EventRule5(EVENT.RULE_5)" in out2
    assert "OVERFLOW:" not in out2

    # CLI flags: --act-mechanisms, --no-budget, invalid --max-bytes, and STS2_MAX_BYTES=0.
    act_payload = _base_run_payload(
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.A1_BOSS",
                "name": "Act1Boss",
                "text": "Act boss raw combat rule.",
                "owner": "act",
            }
        ]
    )
    server, url, _reqs = _start_fake_server([act_payload, act_payload])
    try:
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "flags",
                "--act-mechanisms",
                "--no-budget",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        assert "Act boss raw combat rule." in capsys.readouterr().out

        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--max-bytes", "0", "tools"],
        )
        assert _cli_main() == 2
        assert "--max-bytes" in capsys.readouterr().err

        monkeypatch.setenv("STS2_MAX_BYTES", "0")
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "flags2", "state", "run"],
        )
        assert _cli_main() == 0
        assert "OUTCOME: status=completed" in capsys.readouterr().out
    finally:
        server.shutdown()


def test_spillover_preserves_p0_boss_guide_and_active_mech_before_pile_rules(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)
    # Combat Turn 1 vs Boss with active Boss guide (P0), untagged human-readable boss guide (P0),
    # active Boss mechanism (P0), generic keyword mechanism (P1), and 45 heavy PILE_CARD_RULES.
    combat = _combat_payload(
        mechanisms=[
            {
                "kind": "keyword",
                "definition_id": None,
                "name": "GenericKeyword",
                "text": "Generic keyword explanation text. " * 15,
                "owner": "card-1",
            },
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.FINAL_BOSS",
                "name": "Final Boss",
                "text": "Active boss phase transition rule: cleanse debuffs at half HP.",
                "owner": "encounter",
            },
        ]
    )
    cast(JsonObj, combat["location"])["node_id"] = "node-boss-p11"
    combat["encounter"] = {"name": "Final Boss", "definition_id": "ENCOUNTER.FINAL_BOSS"}
    combat["guidance"] = [
        {
            "id": "guides/character/ironclad",
            "name": "CHARACTER.IRONCLAD",
            "body": "Low priority character guide in combat. " * 35,
        },
        {
            "id": "guides/boss/final-boss",
            "name": "ENCOUNTER.FINAL_BOSS",
            "body": "Critical Boss Turn 1 survival and scaling checklist.",
        },
        {
            "id": "guides/boss/human-readable-boss",
            "name": "The Final Boss",
            "body": "Untagged human-readable boss guide must also stay P0 on Turn 1.",
        },
    ]
    st = cast(JsonObj, combat["state"])
    objs = cast(JsonObj, combat["objects"])
    descs = cast(JsonObj, combat["descriptions"])
    draw_refs: list[str] = []
    for idx in range(45):
        ref = f"c-p11-{idx}"
        draw_refs.append(ref)
        objs[ref] = {
            "kind": "card",
            "definition_id": f"CARD.P11_HEX_{idx}",
            "name": f"P11HexCard{idx}",
            "upgrades": 0,
            "card_type": "skill",
            "rarity": "uncommon",
            "cost": {"energy": 1},
            "keywords": ["ethereal"],
        }
        descs[ref] = (
            f"Heavy pile card rule {idx}: deal damage, gain block, and exhaust with long rider "
            f"explanation text #{idx}. " * 2
        ).strip()
    cast(JsonObj, st["piles"])["draw"] = draw_refs

    # Pre-seed seen_guidance with the human-readable boss guide so combat entry forces re-emit.
    cache: JsonObj = {
        "game_instance_id": "game-1",
        "run_id": "run-1",
        "guidance": {
            "guides/boss/human-readable-boss": cast(Callable[[object], str], _NS["_hash"])(
                "Untagged human-readable boss guide must also stay P0 on Turn 1."
            )
        },
    }
    cache_path("p0-boss-ovf").write_text(json.dumps(cache), encoding="utf-8")
    notes_run = _base_run_payload(act=1, floor=3, screen="rewards")
    server, url, _reqs = _start_fake_server([combat, notes_run, combat])
    try:
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "p0-boss-ovf", "state", "combat"],
        )
        assert _cli_main() == 0
        out = capsys.readouterr().out
        # Output + trailing newline strictly <= 9,400 bytes.
        assert len(out.encode("utf-8")) <= 9400
        # P0 boss guides AND active Boss mechanism STAY on stdout.
        assert "Critical Boss Turn 1 survival and scaling checklist." in out
        assert "Untagged human-readable boss guide must also stay P0 on Turn 1." in out
        assert "Active boss phase transition rule: cleanse debuffs at half HP." in out
        # Background keyword mechanism and tail PILE_CARD_RULES evict before GUIDANCE (new):
        # so character guidance fits alongside P0 boss guides and active Boss mechanism.
        assert "GenericKeyword" not in out
        assert "Low priority character guide in combat." in out
        assert "P11HexCard44 (CARD.P11_HEX_44)" not in out
        assert "OVERFLOW: deferred " in out

        # Intervening run_notes call must NOT wipe pending overflow entries.
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "p0-boss-ovf", "notes", "read"],
        )
        assert _cli_main() == 0
        capsys.readouterr()

        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "p0-boss-ovf", "overflow"],
        )
        assert _cli_main() == 0
        out_ovf = capsys.readouterr().out
        assert "GenericKeyword" in out_ovf
        assert "P11HexCard44 (CARD.P11_HEX_44)" in out_ovf

        # Re-entering combat after a non-combat phase still treats the fight as Turn 1.
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "p0-boss-ovf", "state", "combat"],
        )
        assert _cli_main() == 0
        out_reenter = capsys.readouterr().out
        assert "Active boss phase transition rule: cleanse debuffs at half HP." in out_reenter
    finally:
        server.shutdown()


def test_auto_stops_before_sole_path_when_relay_recommended(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    def _sole_map(*, act: int, floor: int, pos: str, dest: str, boss_row: int = 16) -> JsonObj:
        nodes: list[JsonObj] = [
            {"position": pos, "room_type": "monster", "children": [dest]},
            {"position": dest, "room_type": "monster", "children": [f"map:{boss_row - 1}:0"]},
            {
                "position": f"map:{boss_row - 1}:0",
                "room_type": "restsite",
                "children": [f"map:{boss_row}:3"],
            },
            {"position": f"map:{boss_row}:3", "room_type": "boss", "children": []},
        ]
        p = _base_run_payload(
            act=act,
            floor=floor,
            position=pos,
            room_type="monster",
            screen="map",
            actions=[{"ref": "m-sole", "label": "Next", "enabled": True, "destination": dest}],
        )
        p["map"] = {"bosses": [], "nodes": nodes, "legal_destinations": [dest]}
        p["guidance"] = [
            {
                "id": "guides/event/map-tip",
                "name": "MapTip",
                "body": "Map tip should defer on relay stop.",
            }
        ]
        return p

    # 1. Direct _next_auto_step check: stop_before_travel=True suppresses sole-path travel.
    map_mid = _sole_map(act=1, floor=5, pos="map:4:0", dest="map:5:0")
    assert (
        _next_auto(
            map_mid,
            opened_shops=set(),
            opened_card_offers=set(),
            allow_stateful_auto=True,
            skip_card_open=False,
            stop_before_travel=False,
        )
        is not None
    )
    assert (
        _next_auto(
            map_mid,
            opened_shops=set(),
            opened_card_offers=set(),
            allow_stateful_auto=True,
            skip_card_open=False,
            stop_before_travel=True,
        )
        is None
    )

    # 2. End-to-end: at session_calls >= relay_calls, --auto claims gold and proceeds to map,
    #    then HALTS before traveling the sole path so RELAY_RECOMMENDED fires on the map screen.
    rewards_gold = _base_run_payload(
        act=1,
        floor=5,
        position="map:4:0",
        room_type="monster",
        screen="rewards",
        offers=[{"ref": "o-gold", "kind": "gold", "contents": [], "actions": ["a-gold"]}],
        actions=[{"ref": "a-gold", "label": "25 Gold", "enabled": True, "subject": "o-gold"}],
    )
    rewards_proceed = _base_run_payload(
        act=1,
        floor=5,
        position="map:4:0",
        room_type="monster",
        screen="rewards",
        actions=[{"ref": "a-proc", "label": "Proceed", "enabled": True, "operation": "proceed"}],
    )
    next_combat = _combat_payload()

    cache_path("relay-auto").write_text(
        json.dumps(
            {
                "game_instance_id": "game-1",
                "run_id": "run-1",
                "last_act": 1,
                "last_floor": 5,
                "calls": 27,
            }
        ),
        encoding="utf-8",
    )
    server, url, reqs = _start_fake_server([rewards_gold, rewards_proceed, map_mid, next_combat])
    try:
        assert (
            _cmd_call(
                url,
                "combat_act",
                '{"steps":[{"kind":"end_turn"}]}',
                session="relay-auto",
                full=False,
                raw=False,
                auto=True,
                relay_calls=28,
                stop_on_act_change=True,
            )
            == 0
        )
        out = capsys.readouterr().out
        assert "claim gold: 25 Gold" in out
        assert "proceed: Proceed" in out
        assert "travel sole path" not in out
        assert "screen=map" in out
        assert "session_calls=28" in out
        assert "RELAY_RECOMMENDED" in out
        assert "Map tip should defer on relay stop." not in out
        # 3 requests: combat_act, claim gold, proceed (did NOT travel into next_combat).
        assert len(reqs) == 3
    finally:
        server.shutdown()

    # 3. Inside final-act near-boundary suppression (Act 3 row 13, calls < relay_calls + 8),
    #    RELAY_RECOMMENDED is suppressed so sole-path travel is NOT blocked.
    map_a3_near = _sole_map(act=3, floor=45, pos="map:13:0", dest="map:14:0")
    cache_path("relay-a3-suppressed").write_text(
        json.dumps(
            {
                "game_instance_id": "game-1",
                "run_id": "run-1",
                "last_act": 3,
                "last_floor": 45,
                "calls": 27,
            }
        ),
        encoding="utf-8",
    )
    server2, url2, reqs2 = _start_fake_server([map_a3_near, next_combat])
    try:
        assert (
            _cmd_call(
                url2,
                "run_inspect",
                '{"area":"state"}',
                session="relay-a3-suppressed",
                full=False,
                raw=False,
                auto=True,
                relay_calls=28,
                stop_on_act_change=True,
            )
            == 0
        )
        out2 = capsys.readouterr().out
        assert "travel sole path -> map:14:0" in out2
        assert "phase=combat" in out2
        assert "RELAY_RECOMMENDED" not in out2
        assert len(reqs2) == 2
    finally:
        server2.shutdown()

    # 4. At hard cap (calls == relay_calls + 8 = 36), suppression ends and --auto halts on map.
    cache_path("relay-a3-cap").write_text(
        json.dumps(
            {
                "game_instance_id": "game-1",
                "run_id": "run-1",
                "last_act": 3,
                "last_floor": 45,
                "calls": 35,
            }
        ),
        encoding="utf-8",
    )
    server3, url3, reqs3 = _start_fake_server([map_a3_near, next_combat])
    try:
        assert (
            _cmd_call(
                url3,
                "run_inspect",
                '{"area":"state"}',
                session="relay-a3-cap",
                full=False,
                raw=False,
                auto=True,
                relay_calls=28,
                stop_on_act_change=True,
            )
            == 0
        )
        out3 = capsys.readouterr().out
        assert "travel sole path" not in out3
        assert "screen=map" in out3
        assert "RELAY_RECOMMENDED" in out3
        assert len(reqs3) == 1
    finally:
        server3.shutdown()


def test_relay_soon_warning_and_exclusions() -> None:
    run_map = _base_run_payload(act=1, floor=8, position="map:7:0", screen="map")
    run_map["map"] = {
        "bosses": [],
        "nodes": [
            {"position": "map:7:0", "room_type": "monster", "children": ["map:15:0"]},
            {"position": "map:15:0", "room_type": "restsite", "children": ["map:16:3"]},
            {"position": "map:16:3", "room_type": "boss", "children": []},
        ],
        "legal_destinations": ["map:15:0"],
    }
    # 3 calls left -> no RELAY_SOON.
    out_3 = _render_reply(run_map, {"calls": 24}, relay_calls=28, stop_on_act_change=True)
    assert "RELAY_SOON" not in out_3
    assert "RELAY_RECOMMENDED" not in out_3
    # 2 calls left and 1 call left -> RELAY_SOON appears on OUTCOME.
    out_2 = _render_reply(run_map, {"calls": 25}, relay_calls=28, stop_on_act_change=True)
    assert "RELAY_SOON(left=2)" in out_2.splitlines()[0]
    assert "RELAY_RECOMMENDED" not in out_2
    out_1 = _render_reply(run_map, {"calls": 26}, relay_calls=28, stop_on_act_change=True)
    assert "RELAY_SOON(left=1)" in out_1.splitlines()[0]
    assert "RELAY_RECOMMENDED" not in out_1
    # Selection active on phase=run still gets RELAY_SOON so agent can bundle --notes on select.
    run_sel = _base_run_payload(
        act=1,
        floor=8,
        position="map:7:0",
        screen="rewards",
        selection={"min": 0, "max": 1, "selected": [], "prompt": "Pick card", "candidates": []},
    )
    out_sel = _render_reply(run_sel, {"calls": 26}, relay_calls=28, stop_on_act_change=True)
    assert "RELAY_SOON(left=1)" in out_sel.splitlines()[0]
    # Once RELAY_RECOMMENDED fires (calls == relay_calls), RELAY_SOON does NOT appear.
    out_0 = _render_reply(run_map, {"calls": 27}, relay_calls=28, stop_on_act_change=True)
    assert "RELAY_RECOMMENDED" in out_0.splitlines()[0]
    assert "RELAY_SOON" not in out_0
    # Never appears in combat or terminal phases.
    combat = _combat_payload()
    assert "RELAY_SOON" not in _render_reply(
        combat, {"calls": 26}, relay_calls=28, stop_on_act_change=True
    )
    terminal = _base_run_payload(act=3, floor=49, position="map:17:3", screen="terminal")
    cast(JsonObj, terminal["state"])["phase"] = "terminal"
    assert "RELAY_SOON" not in _render_reply(
        terminal, {"calls": 26}, relay_calls=28, stop_on_act_change=True
    )
    # Never appears on act_change_stopping or boss2_stopping turns.
    act2_start = _base_run_payload(act=2, floor=18, position="map:0:0", screen="event")
    assert "RELAY_SOON" not in _render_reply(
        act2_start,
        {"calls": 26, "last_act": 1},
        relay_calls=28,
        stop_on_act_change=True,
    )
    boss2_handoff = _base_run_payload(
        act=3, floor=48, position="map:16:3", room_type="boss", screen="map"
    )
    assert "RELAY_SOON" not in _render_reply(
        boss2_handoff,
        {"calls": 26, "last_act": 3, "last_bosses_left": 2},
        relay_calls=28,
        stop_before_boss2=True,
    )
    # Never appears when suppressed by near-hard-boundary guard (Act 3 row 13/14).
    a3_near = _base_run_payload(act=3, floor=45, position="map:13:0", screen="map")
    a3_near["map"] = run_map["map"]
    assert "RELAY_SOON" not in _render_reply(
        a3_near, {"calls": 26}, relay_calls=28, stop_on_act_change=True
    )
    # DOES appear on Act 1 pre-boss Rest (map:15:0) since Act 1 pre-boss Rest relays cleanly.
    a1_rest = _base_run_payload(
        act=1, floor=16, position="map:15:0", room_type="restsite", screen="rest"
    )
    a1_rest["map"] = run_map["map"]
    assert "RELAY_SOON(left=1)" in _render_reply(
        a1_rest, {"calls": 26}, relay_calls=28, stop_on_act_change=True
    )


def test_final_act_boss_only_endgame_skips_character_guide_only() -> None:
    def _make_endgame_payload(
        *,
        act: int,
        pos: str,
        include_map: bool = True,
    ) -> JsonObj:
        p = _base_run_payload(
            act=act,
            floor=47 if act == 3 else 16,
            position=pos,
            room_type="restsite",
            screen="rest",
            objects={
                "relic-1": {
                    "kind": "relic",
                    "definition_id": "RELIC.BURNING_BLOOD",
                    "name": "Burning Blood",
                    "status": "normal",
                    "is_used_up": False,
                    "is_melted": False,
                    "stack_count": 1,
                },
                "card-1": {
                    "kind": "card",
                    "definition_id": "CARD.STRIKE_IRONCLAD",
                    "name": "Strike",
                    "upgrades": 0,
                    "card_type": "attack",
                    "card_pool": "ironclad",
                    "rarity": "basic",
                    "is_upgradable": True,
                    "is_removable": True,
                    "keywords": [],
                    "cost": {"energy": 1},
                },
                "pot-1": {
                    "kind": "potion",
                    "definition_id": "POTION.TEST_POT",
                    "name": "Test Potion",
                    "usable": False,
                    "needs_target": False,
                    "usage": "combat_only",
                },
                "ev-rest": {
                    "kind": "event",
                    "definition_id": "EVENT.TEST_REST",
                    "name": "Rest Action",
                },
            },
            actions=[{"ref": "a-rest", "label": "Rest", "enabled": True, "subject": "ev-rest"}],
        )
        cast(JsonObj, p["state"])["potions"] = ["pot-1"]
        if include_map:
            p["map"] = {
                "bosses": [{"name": "Final Boss", "definition_id": "ENCOUNTER.FINAL_BOSS"}],
                "elite_pool": [],
                "legal_destinations": ["map:16:3"],
                "nodes": [
                    {"position": "map:14:0", "room_type": "monster", "children": ["map:15:0"]},
                    {"position": "map:15:0", "room_type": "restsite", "children": ["map:16:3"]},
                    {"position": "map:16:3", "room_type": "boss", "children": []},
                ],
            }
        p["guidance"] = [
            {
                "id": "guides/character/ironclad",
                "name": "CHARACTER.IRONCLAD",
                "body": "Long character drafting guide omitted on final boss endgame.",
            },
            {
                "id": "guides/boss/final-boss",
                "name": "ENCOUNTER.FINAL_BOSS",
                "body": "Final Boss phase plan must remain intact.",
            },
            {
                "id": "guides/potion/test-pot",
                "name": "POTION.TEST_POT",
                "body": "Test potion guidance must remain intact.",
            },
            {
                "id": "guides/relic/burning-blood",
                "name": "RELIC.BURNING_BLOOD",
                "body": "Relic guidance must remain intact.",
            },
            {
                "id": "guides/event/test-rest",
                "name": "EVENT.TEST_REST",
                "body": "Active screen guidance must remain intact.",
            },
        ]
        return p

    # 1. Final act at row 15 (boss_row - 1, F47 Rest) on --segment-start:
    #    skips guides/character/* without touching seen_guidance, keeps Boss/potion/relic/screen.
    cache_endgame: JsonObj = {"game_instance_id": "game-1", "run_id": "run-1", "last_act": 3}
    out_seg = _render_reply(
        _make_endgame_payload(act=3, pos="map:15:0"),
        cache_endgame,
        segment_start=True,
        tool_name="run_inspect",
    )
    assert "guides/character/ironclad" not in out_seg
    assert "Long character drafting guide" not in out_seg
    assert "guides/character/ironclad" not in cast(JsonObj, cache_endgame["guidance"])
    assert "Final Boss phase plan must remain intact." in out_seg
    assert "Test potion guidance must remain intact." in out_seg
    assert "Relic guidance must remain intact." in out_seg
    assert "Active screen guidance must remain intact." in out_seg

    # 2. Cached map_boss_row fallback when payload omits `map` on Act 3 row 16 (F48 Boss):
    #    still skips guides/character/* and leaves pre-existing seen_guidance untouched.
    cache_cached: JsonObj = {
        "game_instance_id": "game-1",
        "run_id": "run-1",
        "last_act": 3,
        "map_boss_row": {"act": 3, "row": 16},
        "guidance": {"guides/character/ironclad": "sentinel-hash"},
    }
    out_boss = _render_reply(
        _make_endgame_payload(act=3, pos="map:16:3", include_map=False),
        cache_cached,
        tool_name="run_act",
    )
    assert "guides/character/ironclad" not in out_boss
    assert cast(JsonObj, cache_cached["guidance"])["guides/character/ironclad"] == "sentinel-hash"
    assert "Final Boss phase plan must remain intact." in out_boss

    # 3. --full, Act 3 earlier row (map:14:0), and Act 1 pre-boss Rest (map:15:0) all keep it.
    out_full = _render_reply(
        _make_endgame_payload(act=3, pos="map:15:0"),
        {},
        full=True,
        tool_name="run_inspect",
    )
    assert "Long character drafting guide" in out_full

    out_a3_early = _render_reply(
        _make_endgame_payload(act=3, pos="map:14:0"),
        {"game_instance_id": "game-1", "run_id": "run-1", "last_act": 3},
        segment_start=True,
        tool_name="run_inspect",
    )
    assert "Long character drafting guide" in out_a3_early

    out_a1_rest = _render_reply(
        _make_endgame_payload(act=1, pos="map:15:0"),
        {"game_instance_id": "game-1", "run_id": "run-1", "last_act": 1},
        segment_start=True,
        tool_name="run_inspect",
    )
    assert "Long character drafting guide" in out_a1_rest

    # 4. Cold-cache room_type="boss" fallback without map also skips guides/character/*.
    boss_no_map = _make_endgame_payload(act=3, pos="map:16:3", include_map=False)
    cast(JsonObj, cast(JsonObj, boss_no_map["state"])["progress"])["room_type"] = "boss"
    out_boss_cold = _render_reply(
        boss_no_map,
        {"game_instance_id": "game-1", "run_id": "run-1", "last_act": 3},
        segment_start=True,
        tool_name="run_inspect",
    )
    assert "guides/character/ironclad" not in out_boss_cold
    assert "Final Boss phase plan must remain intact." in out_boss_cold


def test_relay_soon_fires_on_post_combat_selection_past_threshold() -> None:
    """Active selection on run at calls >= relay_calls emits RELAY_SOON(left=0)."""
    payload = _base_run_payload(
        act=1,
        floor=7,
        position="map:5:0",
        room_type="monster",
        screen="rewards",
    )
    cast(JsonObj, payload["state"])["selection"] = {
        "kind": "card_reward",
        "min": 0,
        "max": 1,
        "candidates": ["card-1"],
    }
    cache: JsonObj = {"game_instance_id": "game-1", "run_id": "run-1", "last_act": 1, "calls": 28}
    out = _render_reply(payload, cache, relay_calls=25, tool_name="combat_act")
    assert "RELAY_SOON(left=0)" in out
    assert "RELAY_RECOMMENDED" not in out


def test_segment_start_resets_conversation_dedup_state() -> None:
    """--segment-start resets all conversation-local dedup state while keeping run guards."""
    run_objects: dict[str, object] = {
        "relic-2": {
            "kind": "relic",
            "definition_id": "RELIC.PEN_NIB",
            "name": "Pen Nib",
            "counter": 4,
            "status": "normal",
            "is_used_up": False,
            "is_melted": False,
            "stack_count": 1,
        },
        "relic-nod": {
            "kind": "relic",
            "definition_id": "RELIC.SILENT_CHARM",
            "name": "Silent Charm",
            "status": "normal",
            "is_used_up": False,
            "is_melted": False,
            "stack_count": 1,
        },
        "pot-1": {
            "kind": "potion",
            "definition_id": "POTION.FIRE_POTION",
            "name": "Fire Potion",
            "usable": False,
            "needs_target": True,
            "target_type": "any_enemy",
            "usage": "combat_only",
        },
    }
    run_descs: dict[str, object] = {
        "relic-2": "Every 10th Attack deals double damage.",
        "pot-1": "Deal 20 damage to target enemy.",
    }
    run_payload = _base_run_payload(
        act=2,
        floor=22,
        position="map:5:0",
        room_type="event",
        screen="event",
        objects=run_objects,
        descriptions=run_descs,
        mechanisms=[
            {
                "kind": "relic",
                "definition_id": "RELIC.SILENT_CHARM",
                "name": "Silent Charm",
                "text": "Fallback relic mechanism when description is empty.",
                "owner": "relic-nod",
            },
            {
                "kind": "relic",
                "definition_id": "RELIC.PEN_NIB",
                "name": "Pen Nib",
                "text": "Every 10th Attack deals double damage.",
                "owner": "relic-2",
            },
        ],
    )
    run_st = cast(JsonObj, run_payload["state"])
    run_st["relics"] = ["relic-1", "relic-2", "relic-nod"]
    run_st["potions"] = ["pot-1"]
    run_st["event"] = {
        "ref": "ev-seg",
        "name": "Segment Event",
        "definition_id": "EVENT.SEGMENT_TEST",
        "ancient": False,
    }
    run_payload["map"] = {
        "bosses": [{"name": "Act 2 Boss", "definition_id": "ENCOUNTER.A2_BOSS"}],
        "elite_pool": [],
        "legal_destinations": ["map:6:0"],
        "nodes": [
            {"position": "map:5:0", "room_type": "event", "children": ["map:6:0"]},
            {"position": "map:6:0", "room_type": "monster", "children": []},
        ],
    }
    run_payload["guidance"] = [
        {
            "id": "guides/character/ironclad",
            "name": "CHARACTER.IRONCLAD",
            "body": "Character core strategy guide.",
        },
        {
            "id": "guides/card/strike",
            "name": "CARD.STRIKE_IRONCLAD",
            "body": "Owned passive card draft guide.",
        },
        {
            "id": "guides/relic/burning-blood",
            "name": "RELIC.BURNING_BLOOD",
            "body": "Owned passive relic draft guide.",
        },
        {
            "id": "guides/event/segment-test",
            "name": "EVENT.SEGMENT_TEST",
            "body": "Active event decision advice.",
        },
    ]

    combat_payload = _combat_payload(
        mechanisms=[
            {
                "kind": "keyword",
                "definition_id": None,
                "name": "Exhaust",
                "text": "Removed until end of combat.",
                "owner": "c-draw-1",
            },
            {
                "kind": "other",
                "definition_id": "MONSTER.JAW_WORM",
                "name": "Jaw Worm",
                "text": "Starts with Chomp, then cycles Thrash and Bellow.",
                "owner": "enemy-1",
            },
        ]
    )
    combat_st = cast(JsonObj, combat_payload["state"])
    cast(JsonObj, combat_payload["location"])["node_id"] = "node-combat-1"
    combat_st["progress"] = {
        "acts": 3,
        "act": 2,
        "floor": 23,
        "position": "map:6:0",
        "room_type": "monster",
    }
    cast(JsonObj, combat_payload["objects"])["c-draw-1"] = {
        "kind": "card",
        "definition_id": "CARD.POMMEL_STRIKE",
        "name": "Pommel Strike",
        "upgrades": 0,
        "card_type": "attack",
        "rarity": "common",
        "cost": {"energy": 1},
        "keywords": ["exhaust"],
    }
    cast(JsonObj, combat_payload["descriptions"])["c-draw-1"] = "Deal 9 damage. Draw 1 card."
    cast(JsonObj, combat_st["piles"])["draw"] = ["c-draw-1"]
    combat_payload["generated"] = {
        "c-draw-1": [
            {
                "card": {
                    "name": "Shiv",
                    "definition_id": "CARD.SHIV",
                    "upgrades": 0,
                    "card_type": "attack",
                    "cost": {"energy": 0},
                    "keywords": ["exhaust"],
                    "text": "Deal 4 damage.",
                }
            }
        ]
    }

    # Segment 1: populates run + combat dedup caches and run-level auto guards.
    cache: JsonObj = {
        "game_instance_id": "game-1",
        "run_id": "run-1",
        "last_act": 2,
        "last_floor": 22,
        "opened_shops": ["game-1:run-1:shop-node-1"],
        "opened_card_offers": ["game-1:run-1:reward-node-1:offer-1"],
    }
    out_s1_run = _render_reply(run_payload, cache, full=False, tool_name="run_inspect")
    assert "Owned passive card draft guide." in out_s1_run
    assert "Owned passive relic draft guide." in out_s1_run

    out_s1_combat = _render_reply(combat_payload, cache, tool_name="combat_inspect")
    assert "PILE_CARD_RULES (new):" in out_s1_combat
    assert "Deal 9 damage. Draw 1 card." in out_s1_combat
    assert "GENERATED (new):" in out_s1_combat
    assert "Shiv (CARD.SHIV)" in out_s1_combat
    assert "Removed until end of combat." in out_s1_combat
    assert "Starts with Chomp, then cycles Thrash and Bellow." in out_s1_combat
    assert "CARD.POMMEL_STRIKE" in cast(JsonObj, cache["defs"])
    assert len(cast(list[object], cache["mechs"])) >= 2
    assert len(cast(list[object], cache["gen"])) == 1

    # Segment 2 (--segment-start on Run screen):
    # - Full RELICS & POTIONS descriptions emitted cleanly;
    # - Silent Charm (no description) is NOT poisoned into seen_defs, so its mech still emits;
    # - Pen Nib's identical relic mechanism IS deduplicated because RELICS emitted its desc;
    # - Run-level opened_shops / opened_card_offers and owned_passive_gids pruning stay intact!
    run_st["progress"] = {
        "acts": 3,
        "act": 2,
        "floor": 24,
        "position": "map:5:0",
        "room_type": "event",
    }
    out_s2_run = _render_reply(run_payload, cache, segment_start=True, tool_name="run_inspect")
    assert "RELICS (3):" in out_s2_run
    assert '  Burning Blood(RELIC.BURNING_BLOOD): "At the end of combat, heal 6 HP."' in out_s2_run
    assert (
        '  Pen Nib(RELIC.PEN_NIB)[counter=4]: "Every 10th Attack deals double damage."'
        in out_s2_run
    )
    assert "  Silent Charm(RELIC.SILENT_CHARM)" in out_s2_run
    assert "Fallback relic mechanism when description is empty." in out_s2_run
    assert "  [relic] Pen Nib(RELIC.PEN_NIB)" not in out_s2_run
    assert "Fire Potion (POTION.FIRE_POTION)" in out_s2_run
    assert '"Deal 20 damage to target enemy."' in out_s2_run
    assert "Character core strategy guide." in out_s2_run
    assert "Active event decision advice." in out_s2_run
    assert "Owned passive card draft guide." not in out_s2_run
    assert "Owned passive relic draft guide." not in out_s2_run
    assert cache["opened_shops"] == ["game-1:run-1:shop-node-1"]
    assert cache["opened_card_offers"] == ["game-1:run-1:reward-node-1:offer-1"]
    assert "CARD.POMMEL_STRIKE" not in cast(JsonObj, cache["defs"])
    assert "REL:RELIC.SILENT_CHARM" not in cast(JsonObj, cache["defs"])
    assert cache["gen"] == []

    # Follow-up Run turn in Segment 2 resumes delta mode cleanly.
    out_s2_run_next = _render_reply(run_payload, cache, tool_name="run_act")
    assert "RELICS: unchanged (3)" in out_s2_run_next
    assert "POTIONS: unchanged (1)" in out_s2_run_next
    assert "DECK: unchanged (1 cards, 0/1 upgraded)" in out_s2_run_next

    # Segment 2's first Combat (NOT segment_start, NOT full):
    # PILE_CARD_RULES, GENERATED, and active enemy MECHANISMS emit cleanly, while the static
    # keyword mechanism persists across --segment-start until --full!
    cast(JsonObj, combat_payload["location"])["node_id"] = "node-combat-2"
    combat_st["progress"] = {
        "acts": 3,
        "act": 2,
        "floor": 25,
        "position": "map:6:0",
        "room_type": "monster",
    }
    out_s2_combat = _render_reply(combat_payload, cache, tool_name="combat_inspect")
    assert "PILE_CARD_RULES (new):" in out_s2_combat
    assert "Deal 9 damage. Draw 1 card." in out_s2_combat
    assert "GENERATED (new):" in out_s2_combat
    assert "Shiv (CARD.SHIV)" in out_s2_combat
    assert "MECHANISMS (new):" in out_s2_combat
    assert "Removed until end of combat." not in out_s2_combat
    assert "Starts with Chomp, then cycles Thrash and Bellow." in out_s2_combat

    # Turn 2 of that same Segment 2 combat deduplicates them cleanly.
    combat_st["turn"] = 2
    out_s2_combat_t2 = _render_reply(combat_payload, cache, tool_name="combat_act")
    assert "PILE_CARD_RULES (new):" not in out_s2_combat_t2
    assert "GENERATED (new):" not in out_s2_combat_t2
    assert "Removed until end of combat." not in out_s2_combat_t2
    assert "Starts with Chomp, then cycles Thrash and Bellow." not in out_s2_combat_t2


def test_segment_start_deck_includes_native_ids_cost_type_and_enchantment() -> None:
    """Compact DECK on --segment-start includes native CARD.* ID, +N, cost, 1-letter type, ench."""
    objects: dict[str, object] = {}
    descriptions: dict[str, object] = {}
    deck_refs: list[str] = []

    def _add_card(
        ref: str,
        did: str,
        name: str,
        card_type: str,
        cost: JsonObj,
        *,
        upgrades: int = 0,
        keywords: list[str] | None = None,
        enchantment: JsonObj | None = None,
    ) -> None:
        deck_refs.append(ref)
        objects[ref] = {
            "kind": "card",
            "definition_id": did,
            "name": name,
            "upgrades": upgrades,
            "card_type": card_type,
            "rarity": "common",
            "cost": cost,
            "keywords": keywords or [],
            "enchantment": enchantment,
        }
        descriptions[ref] = f"{name} effect text."

    for idx in range(4):
        _add_card(f"c-s-{idx}", "CARD.STRIKE_IRONCLAD", "打击", "attack", {"energy": 1})
    for idx in range(4):
        _add_card(f"c-d-{idx}", "CARD.DEFEND_IRONCLAD", "防御", "skill", {"energy": 1})
    _add_card("c-rage", "CARD.RAGE", "狂怒", "skill", {"energy": 0}, upgrades=1)
    _add_card("c-demon", "CARD.DEMON_FORM", "恶魔形态", "power", {"energy": 3})
    _add_card("c-whirl", "CARD.WHIRLWIND", "旋风斩", "attack", {"energy": "X"})
    _add_card("c-star", "CARD.STAR_STRIKE", "星击", "attack", {"energy": 0, "stars": 2})
    _add_card("c-hybrid", "CARD.STAR_SHIELD", "星盾", "skill", {"energy": 1, "stars": 2})
    _add_card(
        "c-curse",
        "CARD.ASCENDERS_BANE",
        "进阶之灾",
        "curse",
        {"energy": "none"},
        keywords=["unplayable", "ethereal"],
    )
    _add_card("c-status", "CARD.BURN", "灼伤", "status", {"energy": "none"})
    _add_card("c-quest", "CARD.MYSTERY_QUEST", "神秘任务", "quest", {"energy": 1})
    _add_card(
        "c-ench",
        "CARD.SLASH",
        "斩击",
        "attack",
        {"energy": 1},
        upgrades=1,
        enchantment={"definition_id": "ENCHANTMENT.SHARP", "name": "锋利", "amount": 2},
    )

    payload = _base_run_payload(
        act=2,
        floor=20,
        position="map:4:0",
        room_type="restsite",
        screen="rest",
        objects=objects,
        descriptions=descriptions,
    )
    cast(JsonObj, payload["state"])["deck"] = deck_refs

    out = _render_reply(payload, {}, segment_start=True, tool_name="run_inspect")
    assert "DECK (17, 2/17 upgraded): " in out
    assert "4x 打击(CARD.STRIKE_IRONCLAD,1E,A)" in out
    assert "4x 防御(CARD.DEFEND_IRONCLAD,1E,S)" in out
    assert "狂怒+1(CARD.RAGE,0E,S)" in out
    assert "恶魔形态(CARD.DEMON_FORM,3E,P)" in out
    assert "旋风斩(CARD.WHIRLWIND,XE,A)" in out
    assert "星击(CARD.STAR_STRIKE,2S,A)" in out
    assert "星盾(CARD.STAR_SHIELD,1E+2S,S)" in out
    assert "进阶之灾(CARD.ASCENDERS_BANE,-,C)" in out
    assert "灼伤(CARD.BURN,-,St)" in out
    assert "神秘任务(CARD.MYSTERY_QUEST,1E,?)" in out
    assert "斩击+1(CARD.SLASH,1E,A)[锋利(ENCHANTMENT.SHARP)=2]" in out


def test_worst_case_20_relic_shop_segment_start_under_9400_bytes() -> None:
    """20 relics w/ ~90-char descs + 32-card deck + ~3.5KB Shop + map + P0 guidance <= 9400 B."""
    objects: dict[str, object] = {}
    descriptions: dict[str, object] = {}
    deck_refs: list[str] = []

    for idx in range(4):
        ref = f"c-strike-{idx}"
        deck_refs.append(ref)
        objects[ref] = {
            "kind": "card",
            "definition_id": "CARD.STRIKE_DEFECT",
            "name": "打击",
            "upgrades": 0,
            "card_type": "attack",
            "rarity": "basic",
            "cost": {"energy": 1},
            "keywords": [],
        }
        descriptions[ref] = "造成6点伤害。"
    for idx in range(4):
        ref = f"c-defend-{idx}"
        deck_refs.append(ref)
        objects[ref] = {
            "kind": "card",
            "definition_id": "CARD.DEFEND_DEFECT",
            "name": "防御",
            "upgrades": 0,
            "card_type": "skill",
            "rarity": "basic",
            "cost": {"energy": 1},
            "keywords": [],
        }
        descriptions[ref] = "获得5点格挡。"
    for idx in range(24):
        ref = f"c-deck-{idx}"
        deck_refs.append(ref)
        objects[ref] = {
            "kind": "card",
            "definition_id": f"CARD.DECK_{idx % 16}",
            "name": f"Card{idx % 16}",
            "upgrades": 1 if idx < 8 else 0,
            "card_type": ("attack", "skill", "power")[idx % 3],
            "rarity": "uncommon",
            "cost": {"energy": idx % 3},
            "keywords": [],
            "enchantment": (
                {"definition_id": "ENCHANTMENT.SWIFT", "name": "Swift", "amount": 1}
                if idx == 0
                else None
            ),
        }
        descriptions[ref] = f"Detailed card effect text for Card{idx % 16}."

    relic_refs: list[str] = ["relic-1"]
    descriptions["relic-1"] = (
        "At the start of each combat, Channel 1 Lightning orb and retain 1 extra card on Turn 1."
    )
    for idx in range(19):
        rref = f"r-owned-{idx}"
        relic_refs.append(rref)
        objects[rref] = {
            "kind": "relic",
            "definition_id": f"RELIC.OWNED_{idx}",
            "name": f"OwnedRelic{idx}",
            "status": "normal",
            "is_used_up": False,
            "is_melted": False,
            "stack_count": 1,
        }
        descriptions[rref] = (
            f"Whenever you play 3 cards of the same type in a turn, gain 4 Block and 1 Energy "
            f"({idx:02d})."
        )
        assert 85 <= len(cast(str, descriptions[rref])) <= 95

    objects["pot-1"] = {
        "kind": "potion",
        "definition_id": "POTION.FIRE_POTION",
        "name": "Fire Potion",
        "usable": False,
        "needs_target": True,
        "target_type": "any_enemy",
        "usage": "combat_only",
    }
    descriptions["pot-1"] = "Deal 20 damage to target enemy."

    offers: list[JsonObj] = []
    actions: list[JsonObj] = []
    for idx in range(7):
        cref = f"shop-card-{idx}"
        objects[cref] = {
            "kind": "card",
            "definition_id": f"CARD.SHOP_{idx}",
            "name": f"ShopCard{idx}",
            "upgrades": 0,
            "card_type": "attack" if idx % 2 == 0 else "skill",
            "rarity": "rare" if idx < 2 else "uncommon",
            "cost": {"energy": 1},
            "keywords": ["exhaust"] if idx % 3 == 0 else [],
        }
        descriptions[cref] = (
            f"ShopCard{idx} deals damage, grants block, draws cards, and channels orbs "
            f"during combat ({idx})."
        )
        oref, aref = f"shop-offer-c{idx}", f"act-buy-c{idx}"
        offers.append(
            {
                "ref": oref,
                "kind": "card",
                "price": 75 + idx * 15,
                "contents": [cref],
                "actions": [aref],
            }
        )
        actions.append(
            {
                "ref": aref,
                "label": f"Buy ShopCard{idx}",
                "enabled": True,
                "subject": oref,
                "cost": {"gold": 75 + idx * 15},
            }
        )
    for idx in range(3):
        rref = f"shop-relic-{idx}"
        objects[rref] = {
            "kind": "relic",
            "definition_id": f"RELIC.SHOP_{idx}",
            "name": f"ShopRelic{idx}",
        }
        descriptions[rref] = (
            f"ShopRelic{idx} passive effect triggered at the start of each turn in combat ({idx})."
        )
        oref, aref = f"shop-offer-r{idx}", f"act-buy-r{idx}"
        offers.append(
            {
                "ref": oref,
                "kind": "relic",
                "price": 150 + idx * 40,
                "contents": [rref],
                "actions": [aref],
            }
        )
        actions.append(
            {
                "ref": aref,
                "label": f"Buy ShopRelic{idx}",
                "enabled": True,
                "subject": oref,
                "cost": {"gold": 150 + idx * 40},
            }
        )
    for idx in range(3):
        pref = f"shop-pot-{idx}"
        objects[pref] = {
            "kind": "potion",
            "definition_id": f"POTION.SHOP_{idx}",
            "name": f"ShopPotion{idx}",
        }
        descriptions[pref] = (
            f"ShopPotion{idx} grants immediate combat burst or defensive utility ({idx})."
        )
        oref, aref = f"shop-offer-p{idx}", f"act-buy-p{idx}"
        offers.append(
            {
                "ref": oref,
                "kind": "potion",
                "price": 50 + idx * 25,
                "contents": [pref],
                "actions": [aref],
            }
        )
        actions.append(
            {
                "ref": aref,
                "label": f"Buy ShopPotion{idx}",
                "enabled": True,
                "subject": oref,
                "cost": {"gold": 50 + idx * 25},
            }
        )
    offers.append(
        {
            "ref": "shop-offer-purge",
            "kind": "service",
            "price": 100,
            "contents": [],
            "actions": ["act-purge"],
        }
    )
    descriptions["shop-offer-purge"] = "Remove a card from your deck."
    actions.append(
        {
            "ref": "act-purge",
            "label": "Card Removal",
            "enabled": True,
            "subject": "shop-offer-purge",
            "cost": {"gold": 100},
        }
    )
    actions.append(
        {"ref": "act-leave", "label": "Leave Shop", "enabled": True, "operation": "leave_shop"}
    )

    shop = _base_run_payload(
        act=3,
        floor=45,
        position="map:10:0",
        room_type="shop",
        screen="shop",
        offers=offers,
        actions=actions,
        objects=objects,
        descriptions=descriptions,
        mechanisms=[],
    )
    st = cast(JsonObj, shop["state"])
    st["deck"] = deck_refs
    st["relics"] = relic_refs
    st["potions"] = ["pot-1"]
    shop["map"] = {
        "bosses": [{"name": "Act3Boss0", "definition_id": "ENCOUNTER.A3_BOSS_0"}],
        "elite_pool": [],
        "legal_destinations": ["map:11:0", "map:11:1"],
        "nodes": _make_full_act_map_nodes(rows=16, cols=3),
    }
    shop["guidance"] = [
        {
            "id": "guides/character/ironclad",
            "name": "CHARACTER.IRONCLAD",
            "body": "Late game character deck building guide. " * 65,
        },
        {
            "id": "guides/boss/a3-boss-0",
            "name": "ENCOUNTER.A3_BOSS_0",
            "body": "Act 3 boss shop purchase priorities. " * 50,
        },
        {
            "id": "guides/card/shop-0",
            "name": "CARD.SHOP_0",
            "body": "ShopCard0 is premium late-act scaling.",
        },
        {
            "id": "guides/relic/shop-0",
            "name": "RELIC.SHOP_0",
            "body": "ShopRelic0 adds strong consistent Act 3 boss value.",
        },
    ]

    cache: JsonObj = {}
    _render_reply(shop, cache, full=True, tool_name="run_inspect")
    out = _render_reply(
        shop,
        cache,
        segment_start=True,
        tool_name="run_inspect",
        notes={"core": ["CARD.DECK_0"], "plan": "Spend gold before boss.", "other": ""},
    )
    assert len((out + "\n").encode("utf-8")) <= 9400
    assert "RELICS (20):" in out
    assert (
        "  Burning Blood(RELIC.BURNING_BLOOD): "
        '"At the start of each combat, Channel 1 Lightning orb and retain 1 extra card on Turn 1."'
    ) in out
    for idx in range(19):
        assert f'OwnedRelic{idx}(RELIC.OWNED_{idx}): "' in out
        assert f"({idx:02d})." in out
    assert "DECK (32, 8/32 upgraded): " in out
    assert "4x 打击(CARD.STRIKE_DEFECT,1E,A)" in out
    assert "Card0+1(CARD.DECK_0,0E,A)[Swift(ENCHANTMENT.SWIFT)=1]" in out
    assert "OFFERS:" in out
    assert "shop-offer-c0" in out
    assert "shop-offer-purge" in out
    assert "ACTIONS:" in out
    assert "act-buy-p2" in out
    assert "act-leave" in out
    assert "nodes: map:0:0:" not in out
    assert "nodes: map:11:0:elite->" in out
    assert "ShopCard0 is premium late-act scaling." in out
    assert "ShopRelic0 adds strong consistent Act 3 boss value." in out
    assert "OVERFLOW: deferred 2 guidance" in out


def test_mechanisms_dedup_owner_cap_and_overflow_marks(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # 1. kind="other" relic & potion mechanisms matching seen_defs are skipped;
    #    non-matching extra text is kept; same-call identical (definition_id, text) across
    #    different kinds merges into one entry; >3 owners render compactly as (+N).
    fight1 = _combat_payload(
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "RELIC.BURNING_BLOOD",
                "name": "Burning Blood",
                "text": "At the end of combat, heal 6 HP.",
                "owner": "relic-1",
            },
            {
                "kind": "other",
                "definition_id": "POTION.FIRE_POTION",
                "name": "Fire Potion",
                "text": "Deal 20 damage.",
                "owner": "pot-1",
            },
            {
                "kind": "other",
                "definition_id": "RELIC.BURNING_BLOOD",
                "name": "Burning Blood",
                "text": "Triggers only when combat ends in victory.",
                "owner": "relic-1",
            },
            {
                "kind": "other",
                "definition_id": "AFFLICTION.HEX",
                "name": "Hex",
                "text": "Costs 1 extra energy.",
                "owner": "c1",
            },
            {
                "kind": "affliction",
                "definition_id": "AFFLICTION.HEX",
                "name": "Hex",
                "text": "Costs 1 extra energy.",
                "owner": "c2",
            },
            {
                "kind": "other",
                "definition_id": "AFFLICTION.HEX",
                "name": "Hex",
                "text": "Costs 1 extra energy.",
                "owner": "c3",
            },
            {
                "kind": "affliction",
                "definition_id": "AFFLICTION.HEX",
                "name": "Hex",
                "text": "Costs 1 extra energy.",
                "owner": "c4",
            },
            {
                "kind": "affliction",
                "definition_id": "AFFLICTION.HEX",
                "name": "Hex",
                "text": "Costs 1 extra energy.",
                "owner": "c5",
            },
            {
                "kind": "power",
                "definition_id": "POWER.STRENGTH",
                "name": "Strength",
                "text": "Increases attack damage by X.",
                "owner": "enemy-1",
            },
            {
                "kind": "keyword",
                "definition_id": None,
                "name": "Exhaust",
                "text": "Removed until end of combat.",
                "owner": "enemy-1",
            },
            {
                "kind": "other",
                "definition_id": "MONSTER.CULTIST",
                "name": "Cultist",
                "text": "First move: INCANTATION.",
                "owner": "enemy-1",
            },
            {
                "kind": "other",
                "definition_id": "ENCOUNTER.CULTIST_ENCOUNTER",
                "name": "Cultist Encounter",
                "text": "Encounter-wide timer rule.",
                "owner": "encounter",
            },
        ]
    )
    st1 = cast(JsonObj, fight1["state"])
    st1["potions"] = ["pot-1"]
    objs1 = cast(JsonObj, fight1["objects"])
    objs1["pot-1"] = {
        "kind": "potion",
        "definition_id": "POTION.FIRE_POTION",
        "name": "Fire Potion",
        "usable": True,
        "needs_target": True,
        "target_type": "any_enemy",
        "usage": "combat_only",
    }
    cast(JsonObj, fight1["descriptions"])["pot-1"] = "Deal 20 damage."

    cache: JsonObj = {}
    out_f1 = _render_reply(fight1, cache, tool_name="combat_inspect")
    assert "MECHANISMS (new):" in out_f1
    mech_f1 = out_f1[out_f1.index("MECHANISMS (new):") :]
    # Exact tooltip matches for owned relics/potions are omitted, while distinct
    # Mod-extracted rules (such as victory-only trigger conditions) are kept.
    assert "At the end of combat, heal 6 HP." not in mech_f1
    assert "Deal 20 damage." not in mech_f1
    assert "Triggers only when combat ends in victory." in mech_f1
    # Same-call identical (definition_id, text) across other/affliction merges once with owner cap.
    assert mech_f1.count("Costs 1 extra energy.") == 1
    assert "[affliction] Hex(AFFLICTION.HEX) owner=c1,c2,c3(+2):" in mech_f1
    assert "c4" not in mech_f1
    # Fight 1 emits generic power, keyword, active enemy move rule, and encounter rule.
    assert "Strength(POWER.STRENGTH)" in mech_f1
    assert "Exhaust" in mech_f1
    assert "Cultist(MONSTER.CULTIST)" in mech_f1
    assert "Cultist Encounter(ENCOUNTER.CULTIST_ENCOUNTER)" in mech_f1

    # 2. Fight 2 in the SAME segment: generic power, keyword, and previously emitted relic rule
    #    are NOT re-forced, while active enemy move rule and owner="encounter" rule ARE forced.
    fight2 = json.loads(json.dumps(fight1))
    fight2["location"]["node_id"] = "node-fight-2"
    out_f2 = _render_reply(fight2, cache, tool_name="combat_inspect")
    mech_f2 = out_f2[out_f2.index("MECHANISMS (new):") :]
    assert "Strength(POWER.STRENGTH)" not in mech_f2
    assert "Exhaust" not in mech_f2
    assert "Triggers only when combat ends in victory." not in mech_f2
    assert "Cultist(MONSTER.CULTIST)" in mech_f2
    assert "Cultist Encounter(ENCOUNTER.CULTIST_ENCOUNTER)" in mech_f2

    # 3. After --segment-start, seen_mechs resets so generic power rule emits again cleanly.
    fight3 = json.loads(json.dumps(fight1))
    fight3["location"]["node_id"] = "node-fight-3"
    out_f3 = _render_reply(fight3, cache, segment_start=True, tool_name="combat_inspect")
    mech_f3 = out_f3[out_f3.index("MECHANISMS (new):") :]
    assert "Strength(POWER.STRENGTH)" in mech_f3

    # 4. `sts2_cli overflow` marks ALL deferred categories (guidance, pile rules, generated, mechs)
    #    as seen and consumes the queue so a second `overflow` reports none and next call does NOT
    #    cascade!
    ovf_payload = _base_run_payload(
        mechanisms=[
            {
                "kind": "other",
                "definition_id": f"EVENT.OVF_MECH_{i}",
                "name": f"OvfMech{i}",
                "text": f"Long event mechanism rule text #{i}. " * 14,
                "owner": "event",
            }
            for i in range(4)
        ]
    )
    ovf_payload["guidance"] = [
        {
            "id": f"guides/card/ovf-{i}",
            "name": f"CARD.OVF_{i}",
            "body": f"Detailed overflow guidance body #{i}. " * 18,
        }
        for i in range(3)
    ]
    ovf_payload["generated"] = {
        "card-1": [
            {
                "card": {
                    "name": f"OvfGen{i}",
                    "definition_id": f"CARD.OVF_GEN_{i}",
                    "upgrades": 0,
                    "card_type": "skill",
                    "cost": {"energy": 0},
                    "keywords": ["exhaust"],
                    "text": f"Generated card overflow preview #{i}. " * 14,
                }
            }
            for i in range(4)
        ]
    }
    server, url, _reqs = _start_fake_server([ovf_payload, ovf_payload])
    try:
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "ovf-marks",
                "--max-bytes",
                "1600",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_first = capsys.readouterr().out
        assert "OVERFLOW: deferred " in out_first
        assert "sts2_cli overflow" in out_first

        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "ovf-marks", "overflow"],
        )
        assert _cli_main() == 0
        out_ovf = capsys.readouterr().out
        assert "GUIDANCE (deferred):" in out_ovf
        assert "GENERATED (deferred):" in out_ovf
        assert "MECHANISMS (deferred):" in out_ovf

        # Second overflow call confirms full consumption.
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "ovf-marks", "overflow"],
        )
        assert _cli_main() == 0
        assert capsys.readouterr().out.strip() == "OVERFLOW: none"

        # Next call under the same tight budget has ZERO overflow cascade!
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "ovf-marks",
                "--max-bytes",
                "1600",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_next = capsys.readouterr().out
        assert "OVERFLOW:" not in out_next
        assert "GUIDANCE (new):" not in out_next
        assert "GENERATED (new):" not in out_next
        assert "MECHANISMS (new):" not in out_next
    finally:
        server.shutdown()


def test_hand_dedup_selection_state_potions_and_relics_delta() -> None:
    # Build combat payload with hand card also in draw pile, potion, counter relic, and previews.
    combat = _combat_payload(mechanisms=[])
    combat["encounter"] = {"name": "Cultist Fight", "definition_id": "ENCOUNTER.CULTIST"}
    st = cast(JsonObj, combat["state"])
    objs = cast(JsonObj, combat["objects"])
    descs = cast(JsonObj, combat["descriptions"])
    cast(JsonObj, objs["relic-1"])["counter"] = 2
    objs["pot-1"] = {
        "kind": "potion",
        "definition_id": "POTION.BLOCK_POTION",
        "name": "Block Potion",
        "usable": True,
        "needs_target": False,
        "target_type": "none",
        "usage": "combat_only",
    }
    descs["pot-1"] = "Gain 12 Block."
    st["potions"] = ["pot-1"]

    objs["card-draw-copy"] = dict(cast(JsonObj, objs["card-1"]))
    descs["card-draw-copy"] = "Deal 6 damage."
    objs["card-def"] = {
        **cast(JsonObj, objs["card-1"]),
        "definition_id": "CARD.DEFEND_IRONCLAD",
        "name": "Defend",
        "card_type": "skill",
    }
    descs["card-def"] = "Gain 5 Block."
    cast(JsonObj, objs["card-1"])["previews"] = [{"target": "enemy-1", "text": "Deal 9 damage."}]
    st["piles"] = {
        "hand": ["card-1"],
        "draw": ["card-draw-copy", "card-def"],
        "discard": [],
        "exhaust": [],
        "other": [],
    }

    cache: JsonObj = {}
    # Turn 1: full STATE header, HAND prints Strike and syncs to seen_defs (C1), so
    # PILE_CARD_RULES emits Defend ONLY (NOT Strike!).
    out_t1 = _render_reply(combat, cache, tool_name="combat_inspect")
    state_t1 = next(ln for ln in out_t1.splitlines() if ln.startswith("STATE:"))
    assert "act=1/3" in state_t1
    assert "floor=3" in state_t1
    assert "pos=map:2:0" in state_t1
    assert "room=monster" in state_t1
    assert "encounter=Cultist Fight(ENCOUNTER.CULTIST)" in state_t1
    assert "turn=1" in state_t1
    assert '"Deal 6 damage."' in out_t1[out_t1.index("HAND (") : out_t1.index("PILE.DRAW")]
    assert "PILE_CARD_RULES (new):" in out_t1
    pile_rules_t1 = out_t1[out_t1.index("PILE_CARD_RULES (new):") :]
    assert "Defend (CARD.DEFEND_IRONCLAD)" in pile_rules_t1
    assert "Strike (CARD.STRIKE_IRONCLAD)" not in pile_rules_t1

    # Turn 2 (same combat):
    # - C2: omits static act/floor/pos/room/encounter from STATE while keeping turn=2
    # - C3: omits verbatim-identical Strike description in HAND while keeping target preview
    # - C6: counter-only relic update renders compact 1-line RELICS Δ:
    combat_t2 = json.loads(json.dumps(combat))
    combat_t2["state"]["turn"] = 2
    combat_t2["objects"]["relic-1"]["counter"] = 3
    out_t2 = _render_reply(combat_t2, cache, tool_name="combat_act")
    state_t2 = next(ln for ln in out_t2.splitlines() if ln.startswith("STATE:"))
    assert state_t2 == "STATE: phase=combat control=ready screen=combat turn=2"
    assert "RELICS Δ: Burning Blood(RELIC.BURNING_BLOOD)[counter=3]" in out_t2
    assert "RELICS (updated" not in out_t2
    hand_t2 = out_t2[out_t2.index("HAND (") : out_t2.index("PILE.DRAW")]
    assert "card-1 | Strike (CARD.STRIKE_IRONCLAD) [attack 1E]" in hand_t2
    assert '"Deal 6 damage."' not in hand_t2
    assert 'previews{enemy-1->"Deal 9 damage."}' in hand_t2

    # Turn 2b (same combat): live damage number changes -> C3 re-emits full card description!
    combat_t2_str = json.loads(json.dumps(combat_t2))
    combat_t2_str["descriptions"]["card-1"] = "Deal 8 damage."
    out_t2_str = _render_reply(combat_t2_str, cache, tool_name="combat_act")
    hand_t2_str = out_t2_str[out_t2_str.index("HAND (") : out_t2_str.index("PILE.DRAW")]
    assert '"Deal 8 damage."' in hand_t2_str

    # C5: card_selection flips potion usable True -> False and back -> ZERO POTIONS spam!
    combat_sel = json.loads(json.dumps(combat_t2_str))
    combat_sel["state"]["screen"] = "card_selection"
    combat_sel["objects"]["pot-1"]["usable"] = False
    out_sel_pot = _render_reply(combat_sel, cache, tool_name="combat_act")
    assert "POTIONS: unchanged (1)" in out_sel_pot
    combat_back = json.loads(json.dumps(combat_t2_str))
    out_back_pot = _render_reply(combat_back, cache, tool_name="combat_act")
    assert "POTIONS: unchanged (1)" in out_back_pot
    # Gaining a new potion during card_selection DOES emit POTIONS:
    combat_sel_newpot = json.loads(json.dumps(combat_sel))
    combat_sel_newpot["state"]["potions"] = ["pot-1", "pot-2"]
    combat_sel_newpot["objects"]["pot-2"] = {
        "kind": "potion",
        "definition_id": "POTION.FIRE_POTION",
        "name": "Fire Potion",
        "usable": False,
        "needs_target": True,
        "target_type": "any_enemy",
        "usage": "combat_only",
    }
    combat_sel_newpot["descriptions"]["pot-2"] = "Deal 20 damage."
    out_sel_newpot = _render_reply(combat_sel_newpot, cache, tool_name="combat_act")
    assert "POTIONS:\n" in out_sel_newpot
    assert "Fire Potion (POTION.FIRE_POTION)" in out_sel_newpot

    # C6: gaining a new relic still renders full RELICS (updated; total N): with description.
    combat_newrel = json.loads(json.dumps(combat_t2_str))
    combat_newrel["state"]["relics"] = ["relic-1", "relic-2"]
    combat_newrel["objects"]["relic-2"] = {
        "kind": "relic",
        "definition_id": "RELIC.BAG_OF_PREP",
        "name": "Bag of Prep",
        "status": "normal",
        "is_used_up": False,
        "is_melted": False,
        "stack_count": 1,
    }
    combat_newrel["descriptions"]["relic-2"] = "Draw 2 extra cards on Turn 1."
    out_newrel = _render_reply(combat_newrel, cache, tool_name="combat_act")
    assert "RELICS (updated; total 2):" in out_newrel
    assert '"Draw 2 extra cards on Turn 1."' in out_newrel

    # C3 + C4 on a new combat node: combat_hand_defs resets so HAND prints Strike again,
    # while combat SELECTION omits duplicate text for same-turn printed hand card AND keeps
    # full description for a non-hand candidate (e.g., discard/generated card).
    combat_new = _combat_payload(mechanisms=[])
    cast(JsonObj, combat_new["location"])["node_id"] = "node-combat-2"
    st_new = cast(JsonObj, combat_new["state"])
    objs_new = cast(JsonObj, combat_new["objects"])
    descs_new = cast(JsonObj, combat_new["descriptions"])
    objs_new["card-disc"] = {
        **cast(JsonObj, objs_new["card-1"]),
        "definition_id": "CARD.BASH",
        "name": "Bash",
        "cost": {"energy": 2},
    }
    descs_new["card-disc"] = "Deal 8 damage. Apply 2 Vulnerable."
    st_new["piles"] = {
        "hand": ["card-1"],
        "draw": [],
        "discard": ["card-disc"],
        "exhaust": [],
        "other": [],
    }
    st_new["selection"] = {
        "prompt": "Choose a card",
        "source": None,
        "min": 1,
        "max": 1,
        "candidates": ["card-1", "card-disc"],
        "selected": [],
    }
    out_new = _render_reply(combat_new, cache, tool_name="combat_act")
    hand_new = out_new[out_new.index("HAND (") : out_new.index("PILE.DRAW")]
    sel_new = out_new[out_new.index("SELECTION ACTIVE") :]
    assert '"Deal 6 damage."' in hand_new
    assert "card-1 | Strike (CARD.STRIKE_IRONCLAD)" in sel_new
    assert '"Deal 6 damage."' not in sel_new
    assert '"Deal 8 damage. Apply 2 Vulnerable."' in sel_new


def test_smart_pre_boss_and_pre_elite_relay_gate(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    def _make_sole_dest_map(
        *,
        act: int,
        dest_room_type: str,
        pos: str = "map:15:0",
        dest: str = "map:16:3",
        room_type: str = "restsite",
        bosses_left: int = 1,
        double_boss: bool = False,
    ) -> JsonObj:
        payload = _base_run_payload(
            act=act,
            floor=16 * act,
            position=pos,
            room_type=room_type,
            screen="map",
            actions=[
                {
                    "ref": "act-move",
                    "label": f"Travel to {dest_room_type}",
                    "enabled": True,
                    "destination": dest,
                }
            ],
        )
        cast(JsonObj, cast(JsonObj, payload["state"])["progress"])["bosses_left"] = bosses_left
        bosses: list[JsonObj] = [{"name": "Boss 1", "definition_id": "ENCOUNTER.BOSS_1"}]
        if double_boss:
            bosses.append({"name": "Boss 2", "definition_id": "ENCOUNTER.BOSS_2"})
        payload["map"] = {
            "bosses": bosses,
            "nodes": [
                {"position": pos, "room_type": room_type, "children": [dest]},
                {"position": dest, "room_type": dest_room_type, "children": []},
            ],
            "legal_destinations": [dest],
        }
        return payload

    # 1. --relay-before-boss 18 halts --auto sole-path travel before Boss room at calls >= 18
    #    (emitting RELAY_RECOMMENDED even when calls < relay_calls=30!), and does NOT trigger
    #    at calls < 18.
    act3_boss_map = _make_sole_dest_map(act=3, dest_room_type="boss")
    boss_combat = _combat_payload()
    server, url, reqs = _start_fake_server([act3_boss_map, act3_boss_map, boss_combat])
    try:
        cache_path("pre-boss-hit").write_text(
            json.dumps(
                {
                    "game_instance_id": "game-1",
                    "run_id": "run-1",
                    "last_act": 3,
                    "last_floor": 47,
                    "calls": 17,
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "pre-boss-hit",
                "--auto",
                "--stop-on-act-change",
                "--stop-before-boss2",
                "--relay-calls",
                "30",
                "--relay-before-boss",
                "18",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_hit = capsys.readouterr().out
        assert "session_calls=18" in out_hit
        assert "RELAY_RECOMMENDED" in out_hit
        assert "screen=map" in out_hit
        assert "travel sole path" not in out_hit
        assert len(reqs) == 1

        # Below threshold (calls=17 < 18): --auto proceeds into Boss combat!
        cache_path("pre-boss-miss").write_text(
            json.dumps(
                {
                    "game_instance_id": "game-1",
                    "run_id": "run-1",
                    "last_act": 3,
                    "last_floor": 47,
                    "calls": 16,
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "pre-boss-miss",
                "--auto",
                "--relay-calls",
                "30",
                "--relay-before-boss",
                "18",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_miss = capsys.readouterr().out
        assert "travel sole path -> map:16:3" in out_miss
        assert "RELAY_RECOMMENDED" not in out_miss
        assert len(reqs) == 3
    finally:
        server.shutdown()

    # 2. --relay-before-boss MUST NOT hijack --stop-before-boss2!
    boss2_map = _make_sole_dest_map(
        act=3,
        dest_room_type="boss",
        pos="map:16:3",
        dest="map:17:3",
        room_type="boss",
        bosses_left=1,
        double_boss=True,
    )
    server_b2, url_b2, reqs_b2 = _start_fake_server([boss2_map, boss_combat])
    try:
        cache_path("boss2-no-hijack").write_text(
            json.dumps(
                {
                    "game_instance_id": "game-1",
                    "run_id": "run-1",
                    "last_act": 3,
                    "last_floor": 48,
                    "last_bosses_left": 2,
                    "calls": 20,
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url_b2,
                "--session",
                "boss2-no-hijack",
                "--auto",
                "--stop-before-boss2",
                "--relay-calls",
                "30",
                "--relay-before-boss",
                "18",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_b2 = capsys.readouterr().out
        assert "BOSS2_NEXT: bosses_left=1" in out_b2
        assert "stopped before boss 2" in out_b2
        assert "RELAY_RECOMMENDED" not in out_b2
        assert len(reqs_b2) == 1
    finally:
        server_b2.shutdown()

    # 3. --relay-before-elite 20 (via env STS2_RELAY_BEFORE_ELITE) halts --auto before an
    #    Act 2/3 sole-path Elite at calls >= 20, does NOT trigger in Act 1, and does NOT
    #    trigger on a multi-branch map.
    act2_elite_map = _make_sole_dest_map(
        act=2, dest_room_type="elite", pos="map:7:0", dest="map:8:0", room_type="monster"
    )
    act1_elite_map = _make_sole_dest_map(
        act=1, dest_room_type="elite", pos="map:7:0", dest="map:8:0", room_type="monster"
    )
    act2_branch_map = json.loads(json.dumps(act2_elite_map))
    act2_branch_map["map"]["nodes"].append(
        {"position": "map:8:1", "room_type": "monster", "children": []}
    )
    act2_branch_map["map"]["nodes"][0]["children"] = ["map:8:0", "map:8:1"]
    act2_branch_map["map"]["legal_destinations"] = ["map:8:0", "map:8:1"]

    server_el, url_el, reqs_el = _start_fake_server(
        [act2_elite_map, act1_elite_map, boss_combat, act2_branch_map]
    )
    try:
        monkeypatch.setenv("STS2_RELAY_BEFORE_ELITE", "20")
        cache_path("elite-a2").write_text(
            json.dumps(
                {
                    "game_instance_id": "game-1",
                    "run_id": "run-1",
                    "last_act": 2,
                    "last_floor": 24,
                    "calls": 19,
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url_el,
                "--session",
                "elite-a2",
                "--auto",
                "--relay-calls",
                "30",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_el2 = capsys.readouterr().out
        assert "session_calls=20" in out_el2
        assert "RELAY_RECOMMENDED" in out_el2
        assert "travel sole path" not in out_el2
        assert len(reqs_el) == 1

        # Act 1 sole-path elite does NOT trigger --relay-before-elite!
        cache_path("elite-a1").write_text(
            json.dumps(
                {
                    "game_instance_id": "game-1",
                    "run_id": "run-1",
                    "last_act": 1,
                    "last_floor": 8,
                    "calls": 22,
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url_el,
                "--session",
                "elite-a1",
                "--auto",
                "--relay-calls",
                "30",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_el1 = capsys.readouterr().out
        assert "travel sole path -> map:8:0" in out_el1
        assert "RELAY_RECOMMENDED" not in out_el1
        assert len(reqs_el) == 3

        # Act 2 multi-branch map (elite + monster) does NOT trigger --relay-before-elite.
        cache_path("elite-branch").write_text(
            json.dumps(
                {
                    "game_instance_id": "game-1",
                    "run_id": "run-1",
                    "last_act": 2,
                    "last_floor": 24,
                    "calls": 22,
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url_el,
                "--session",
                "elite-branch",
                "--relay-calls",
                "30",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_br = capsys.readouterr().out
        assert "RELAY_RECOMMENDED" not in out_br

        # Validation: non-positive values fail with exit code 2.
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url_el, "--relay-before-boss", "0", "tools"],
        )
        assert _cli_main() == 2
        assert "--relay-before-boss" in capsys.readouterr().err
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url_el, "--relay-before-elite", "0", "tools"],
        )
        assert _cli_main() == 2
        assert "--relay-before-elite" in capsys.readouterr().err
    finally:
        server_el.shutdown()


def test_relic_potion_mech_dedup_and_static_mechs_persistence(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # 1. Exact tooltip duplicates for relics/potions are suppressed, while distinct Mod-extracted
    #    rules (including cross-language rules with extra victory/alive conditions) are preserved.
    payload = _base_run_payload(
        act=1,
        floor=5,
        position="map:4:0",
        room_type="shop",
        screen="shop",
        objects={
            "relic-1": {
                "kind": "relic",
                "definition_id": "RELIC.BURNING_BLOOD",
                "name": "燃烧之血",
                "status": "normal",
                "is_used_up": False,
                "is_melted": False,
                "stack_count": 1,
            },
            "relic-empty": {
                "kind": "relic",
                "definition_id": "RELIC.NO_DESC",
                "name": "无描述遗物",
                "status": "normal",
                "is_used_up": False,
                "is_melted": False,
                "stack_count": 1,
            },
            "pot-1": {
                "kind": "potion",
                "definition_id": "POTION.FIRE_POTION",
                "name": "火焰药水",
                "usable": False,
                "needs_target": True,
                "target_type": "any_enemy",
                "usage": "combat_only",
            },
        },
        descriptions={
            "relic-1": "在战斗结束时，回复6点生命。",
            "pot-1": "对目标敌人造成20点伤害。",
        },
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "RELIC.BURNING_BLOOD",
                "name": "燃烧之血",
                "text": "在战斗结束时，回复6点生命。",
                "owner": "relic-1",
            },
            {
                "kind": "other",
                "definition_id": "RELIC.BURNING_BLOOD",
                "name": "燃烧之血",
                "text": "After combat victory: if owner is alive: owner heals 6 HP.",
                "owner": "relic-1",
            },
            {
                "kind": "other",
                "definition_id": "RELIC.NO_DESC",
                "name": "无描述遗物",
                "text": "Fallback English rule for relic without description.",
                "owner": "relic-empty",
            },
            {
                "kind": "other",
                "definition_id": "POTION.FIRE_POTION",
                "name": "火焰药水",
                "text": "对目标敌人造成20点伤害。",
                "owner": "pot-1",
            },
            {
                "kind": "other",
                "definition_id": "POTION.FIRE_POTION",
                "name": "火焰药水",
                "text": "Deals 20 unpowered damage to the selected enemy.",
                "owner": "pot-1",
            },
            {
                "kind": "keyword",
                "definition_id": None,
                "name": "消耗",
                "text": "在战斗结束前移除。",
                "owner": "card-1",
            },
            {
                "kind": "other",
                "definition_id": "MACRO.SHOP_CARD_REMOVAL",
                "name": "卡牌移除服务",
                "text": "Shop card removal: once per shop; list price increases by +25 Gold.",
                "owner": "offer-rem",
            },
            {
                "kind": "other",
                "definition_id": "EVENT.SAMPLE_RULE",
                "name": "Sample Event",
                "text": "Non-static event rule resets on segment start.",
                "owner": "event",
            },
        ],
    )
    st = cast(JsonObj, payload["state"])
    st["relics"] = ["relic-1", "relic-empty"]
    st["potions"] = ["pot-1"]

    cache: JsonObj = {}
    out1 = _render_reply(payload, cache, full=True, tool_name="run_inspect")
    mech1 = out1[out1.index("MECHANISMS (new):") :]
    # Exact tooltip duplicates are suppressed in MECHANISMS; distinct extracted rules are kept!
    assert "在战斗结束时，回复6点生命。" not in mech1
    assert "对目标敌人造成20点伤害。" not in mech1
    assert "After combat victory: if owner is alive: owner heals 6 HP." in mech1
    assert "Deals 20 unpowered damage to the selected enemy." in mech1
    assert "Fallback English rule for relic without description." in mech1
    assert "在战斗结束前移除。" in mech1
    assert "Shop card removal: once per shop" in mech1
    assert "Non-static event rule resets on segment start." in mech1
    assert len(cast(list[object], cache["static_mechs"])) == 2

    # Next turn in the same segment deduplicates the extracted relic/potion rules via seen_mechs.
    out_next = _render_reply(payload, cache, tool_name="run_inspect")
    assert "After combat victory: if owner is alive: owner heals 6 HP." not in out_next
    assert "Deals 20 unpowered damage to the selected enemy." not in out_next

    # 2. --segment-start persists keyword and MACRO.* in static_mechs while resetting non-static
    #    mechanisms (EVENT.SAMPLE_RULE and fallback RELIC.NO_DESC).
    out_seg = _render_reply(payload, cache, segment_start=True, tool_name="run_inspect")
    assert "在战斗结束前移除。" not in out_seg
    assert "Shop card removal: once per shop" not in out_seg
    assert "Non-static event rule resets on segment start." in out_seg
    assert "Fallback English rule for relic without description." in out_seg
    assert "After combat victory: if owner is alive: owner heals 6 HP." in out_seg

    # 3. --full clears static_mechs so keyword and MACRO.* re-emit cleanly.
    out_full = _render_reply(payload, cache, full=True, tool_name="run_inspect")
    assert "在战斗结束前移除。" in out_full
    assert "Shop card removal: once per shop" in out_full

    # 4. Overflow deferral rolls back newly seen static_mechs; `sts2_cli overflow` marks them into
    #    static_mechs so subsequent --segment-start does NOT re-emit them!
    ovf_payload = _base_run_payload(
        act=1,
        floor=6,
        position="map:5:0",
        room_type="event",
        screen="event",
        mechanisms=[
            {
                "kind": "keyword",
                "definition_id": None,
                "name": "LongKeyword",
                "text": "Verbose keyword rule text. " * 40,
                "owner": "card-1",
            },
            {
                "kind": "other",
                "definition_id": "MACRO.LONG_RULE",
                "name": "LongMacro",
                "text": "Verbose macro rule text. " * 40,
                "owner": "player",
            },
        ],
    )
    server, url, _reqs = _start_fake_server([ovf_payload, ovf_payload, ovf_payload])
    try:
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "static-ovf",
                "--max-bytes",
                "1200",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_ovf1 = capsys.readouterr().out
        assert "OVERFLOW: deferred " in out_ovf1
        assert "Verbose macro rule text." not in out_ovf1
        saved1 = cast(JsonObj, json.loads(cache_path("static-ovf").read_text(encoding="utf-8")))
        assert saved1["static_mechs"] == []

        # Reading overflow marks deferred static_mechs as seen permanently across segment starts.
        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "static-ovf", "overflow"],
        )
        assert _cli_main() == 0
        out_dump = capsys.readouterr().out
        assert "Verbose macro rule text." in out_dump
        saved2 = cast(JsonObj, json.loads(cache_path("static-ovf").read_text(encoding="utf-8")))
        assert len(cast(list[object], saved2["static_mechs"])) == 2

        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "static-ovf",
                "--segment-start",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_after_seg = capsys.readouterr().out
        assert "Verbose keyword rule text." not in out_after_seg
        assert "Verbose macro rule text." not in out_after_seg
    finally:
        server.shutdown()


def test_guidance_priority_over_background_mechanisms_and_pile_rules() -> None:
    # On --segment-start with heavy background mechanisms (~4KB) and character/boss/event
    # guidance, background mechanisms MUST defer before GUIDANCE (new):!
    run_payload = _base_run_payload(
        act=2,
        floor=20,
        position="map:4:0",
        room_type="event",
        screen="event",
        mechanisms=[
            {
                "kind": "other",
                "definition_id": f"EVENT.BG_MECH_{i}",
                "name": f"BgMech{i}",
                "text": f"Long background mechanism details #{i}. " * 25,
                "owner": "event",
            }
            for i in range(5)
        ],
    )
    cast(JsonObj, run_payload["state"])["event"] = {
        "ref": "ev-1",
        "name": "Ancient Shrine",
        "definition_id": "EVENT.ANCIENT_SHRINE",
        "ancient": False,
    }
    run_payload["guidance"] = [
        {
            "id": "guides/character/ironclad",
            "name": "CHARACTER.IRONCLAD",
            "body": "Core character guide must not be starved by background mechanisms. " * 20,
        },
        {
            "id": "guides/event/ancient-shrine",
            "name": "EVENT.ANCIENT_SHRINE",
            "body": "Active event decision advice.",
        },
    ]

    cache: JsonObj = {}
    out = _render_reply(
        run_payload,
        cache,
        segment_start=True,
        max_bytes=3200,
        tool_name="run_inspect",
    )
    assert len((out + "\n").encode("utf-8")) <= 3200
    assert "Core character guide must not be starved by background mechanisms." in out
    assert "Active event decision advice." in out
    assert "OVERFLOW: deferred " in out
    assert "mechanisms" in out
    assert "guides/character/ironclad" not in out[out.index("OVERFLOW:") :]


def test_selection_combat_hand_defs_and_long_fight_staleness_guard() -> None:
    combat = _combat_payload(mechanisms=[])
    st = cast(JsonObj, combat["state"])
    objs = cast(JsonObj, combat["objects"])
    descs = cast(JsonObj, combat["descriptions"])
    objs["card-2"] = dict(cast(JsonObj, objs["card-1"]))
    descs["card-2"] = "Deal 6 damage."
    objs["card-disc"] = {
        **cast(JsonObj, objs["card-1"]),
        "definition_id": "CARD.BASH",
        "name": "Bash",
        "cost": {"energy": 2},
    }
    descs["card-disc"] = "Deal 8 damage. Apply 2 Vulnerable."
    st["piles"] = {
        "hand": ["card-1", "card-2"],
        "draw": [],
        "discard": ["card-disc"],
        "exhaust": [],
        "other": [],
    }
    st["selection"] = {
        "prompt": "Choose a card",
        "source": None,
        "min": 1,
        "max": 1,
        "candidates": ["card-1", "card-disc"],
        "selected": [],
    }

    cache: JsonObj = {}
    # Turn 1: HAND prints Strike once; SELECTION omits Strike text and prints non-hand Bash text.
    st["turn"] = 1
    out_t1 = _render_reply(combat, cache, tool_name="combat_act")
    hand_t1 = out_t1[out_t1.index("HAND (") : out_t1.index("PILE.DRAW")]
    sel_t1 = out_t1[out_t1.index("SELECTION ACTIVE") :]
    assert hand_t1.count('"Deal 6 damage."') == 1
    assert '"Deal 6 damage."' not in sel_t1
    assert '"Deal 8 damage. Apply 2 Vulnerable."' in sel_t1

    # Turn 2: HAND omits Strike via combat_hand_defs AND SELECTION ALSO suppresses Strike text!
    st["turn"] = 2
    out_t2 = _render_reply(combat, cache, tool_name="combat_act")
    hand_t2 = out_t2[out_t2.index("HAND (") : out_t2.index("PILE.DRAW")]
    sel_t2 = out_t2[out_t2.index("SELECTION ACTIVE") :]
    assert '"Deal 6 damage."' not in hand_t2
    assert '"Deal 6 damage."' not in sel_t2
    assert '"Deal 8 damage. Apply 2 Vulnerable."' in sel_t2

    # Turn 6 (6 - 1 = 5 < 6): still suppressed.
    st["turn"] = 6
    out_t6 = _render_reply(combat, cache, tool_name="combat_act")
    hand_t6 = out_t6[out_t6.index("HAND (") : out_t6.index("PILE.DRAW")]
    assert '"Deal 6 damage."' not in hand_t6

    # Turn 7 (7 - 1 = 6 >= 6): long-fight staleness guard re-emits Strike ONCE in HAND,
    # deduplicates card-2 in the same hand, and suppresses duplicate in SELECTION.
    st["turn"] = 7
    out_t7 = _render_reply(combat, cache, tool_name="combat_act")
    hand_t7 = out_t7[out_t7.index("HAND (") : out_t7.index("PILE.DRAW")]
    sel_t7 = out_t7[out_t7.index("SELECTION ACTIVE") :]
    assert hand_t7.count('"Deal 6 damage."') == 1
    assert '"Deal 6 damage."' not in sel_t7

    # Turn 8 (8 - 7 = 1 < 6): suppressed again after refresh!
    st["turn"] = 8
    out_t8 = _render_reply(combat, cache, tool_name="combat_act")
    hand_t8 = out_t8[out_t8.index("HAND (") : out_t8.index("PILE.DRAW")]
    assert '"Deal 6 damage."' not in hand_t8

    # Legacy string-valued combat_hand_defs entries (missing turn) refresh once and record turn.
    sig_val = cast(JsonObj, cast(JsonObj, cache["combat_hand_defs"])["CARD.STRIKE_IRONCLAD"])["sig"]
    cache["combat_hand_defs"] = {"CARD.STRIKE_IRONCLAD": sig_val}
    st["turn"] = 20
    out_legacy = _render_reply(combat, cache, tool_name="combat_act")
    hand_legacy = out_legacy[out_legacy.index("HAND (") : out_legacy.index("PILE.DRAW")]
    assert hand_legacy.count('"Deal 6 damage."') == 1
    # Turn 21 (21 - 20 = 1 < 6): suppressed again after recording turn=20.
    st["turn"] = 21
    out_after_legacy = _render_reply(combat, cache, tool_name="combat_act")
    hand_after_legacy = out_after_legacy[
        out_after_legacy.index("HAND (") : out_after_legacy.index("PILE.DRAW")
    ]
    assert '"Deal 6 damage."' not in hand_after_legacy
    # Turn 26 (26 - 20 = 6 >= 6): refreshes again on the normal 6-turn cadence.
    st["turn"] = 26
    out_t26 = _render_reply(combat, cache, tool_name="combat_act")
    hand_t26 = out_t26[out_t26.index("HAND (") : out_t26.index("PILE.DRAW")]
    assert hand_t26.count('"Deal 6 damage."') == 1


def test_combat_constraints_end_turn_next_start_self_and_arrow_block() -> None:
    # 1. Plain combat has NO CONSTRAINTS line.
    plain = _combat_payload(mechanisms=[])
    out_plain = _render_reply(plain, {}, tool_name="combat_inspect")
    assert "CONSTRAINTS:" not in out_plain

    # 2. Full constraints + blocked_by_no_retrieved_arrow + next_turn_start_self_damage.
    combat = _combat_payload(mechanisms=[])
    st = cast(JsonObj, combat["state"])
    objs = cast(JsonObj, combat["objects"])
    descs = cast(JsonObj, combat["descriptions"])
    st["progress"] = {
        "acts": 3,
        "act": 3,
        "floor": 48,
        "position": "map:16:1",
        "room_type": "boss",
        "bosses_left": 2,
    }
    cast(JsonObj, st["player"])["facing"] = "right"
    st["arrow_slots"] = [
        {"status": "away", "impaled_target_ref": "enemy-1"},
        {"status": "away", "impaled_target_ref": "enemy-1"},
    ]
    hand_refs: list[str] = []
    for idx in range(8):
        ref = f"c-h-{idx}"
        hand_refs.append(ref)
        entry: JsonObj = {
            "kind": "card",
            "definition_id": f"CARD.TEST_{idx}",
            "name": f"Card{idx}",
            "upgrades": 0,
            "card_type": "attack",
            "rarity": "common",
            "cost": {"energy": 1},
            "keywords": [],
        }
        if idx == 0:
            entry["blocked_by_no_retrieved_arrow"] = True
            entry["previews"] = [{"target": "enemy-1", "text": "Deal 12 damage."}]
        if idx in (1, 2):
            entry["affliction"] = {"definition_id": "AFFLICTION.BOUND", "name": "束缚", "amount": 1}
        if idx == 3:
            entry["affliction"] = {"definition_id": "AFFLICTION.HEXED", "name": "诅咒", "amount": 1}
        objs[ref] = entry
        descs[ref] = f"Effect {idx}."
    cast(JsonObj, st["piles"])["hand"] = hand_refs
    st["end_turn_preview"] = {
        "certainty": "exact",
        "incoming_attack_damage": 10,
        "block_before_enemies": 5,
        "hand_self_damage": 0,
        "other_self_damage": 0,
        "osty_hp_loss": 0,
        "player_hp_loss": 5,
        "player_hp_after": 8,
        "next_turn_start_self_damage": 10,
        "retained_block": 0,
        "lethal": False,
        "uncertain_factors": [],
    }

    cache: JsonObj = {}
    out1 = _render_reply(combat, cache, tool_name="combat_inspect")
    assert (
        "CONSTRAINTS: BOSSES_LEFT=2(NO_HEAL_BETWEEN_BOSSES) | HAND=8/10 | "
        "FACING=right(rear_+50%) | ARROWS=0/2(SHOOT=0_DMG) | "
        "AFFLICTED_HAND(束缚(AFFLICTION.BOUND)=2,诅咒(AFFLICTION.HEXED)=1)"
    ) in out1
    assert (
        'c-h-0 | Card0 (CARD.TEST_0) [attack 1E] "Effect 0." '
        'previews{enemy-1->"Deal 12 damage."} [NO_RETRIEVED_ARROW: 0_DMG]'
    ) in out1
    assert (
        "END_TURN: exact incoming=10 block_before_enemies=5 hp_loss=5 hp_after=8 "
        "next_turn_start_self=10 post_start_hp=0 NEXT_START_LETHAL! lethal=false"
    ) in out1

    # Turn 2: card text is deduplicated, but [NO_RETRIEVED_ARROW: 0_DMG] stays visible;
    # non-lethal next_turn_start_self_damage omits NEXT_START_LETHAL!; retrieved arrow clears
    # ARROWS=0/... constraint.
    st["turn"] = 2
    st["arrow_slots"] = [{"status": "retrieved"}, {"status": "away"}]
    st["end_turn_preview"] = {
        **cast(JsonObj, st["end_turn_preview"]),
        "player_hp_after": 25,
        "next_turn_start_self_damage": 6,
    }
    out2 = _render_reply(combat, cache, tool_name="combat_act")
    assert "ARROWS=0/" not in out2
    assert (
        "c-h-0 | Card0 (CARD.TEST_0) [attack 1E] "
        'previews{enemy-1->"Deal 12 damage."} [NO_RETRIEVED_ARROW: 0_DMG]'
    ) in out2
    assert "next_turn_start_self=6 post_start_hp=19 lethal=false" in out2
    assert "NEXT_START_LETHAL!" not in out2


def test_draw_summary_rest_heal_preview_and_shop_budget() -> None:
    # 1. DRAW_SUMMARY: respects remembered base_draw from Run screen, omits 0-count buckets,
    #    accurately separates empties_in from shuffle_in at exact multiples, and omits n=0 or >12.
    cache: JsonObj = {}
    run_seed = _base_run_payload(act=1, floor=4, screen="map")
    cast(JsonObj, cast(JsonObj, run_seed["state"])["player"])["base_draw"] = 6
    _render_reply(run_seed, cache, tool_name="run_inspect")

    combat = _combat_payload(mechanisms=[])
    st = cast(JsonObj, combat["state"])
    objs = cast(JsonObj, combat["objects"])
    descs = cast(JsonObj, combat["descriptions"])
    draw_specs = [
        ("d-a1", "attack"),
        ("d-a2", "attack"),
        ("d-s1", "skill"),
        ("d-p1", "power"),
        ("d-st1", "status"),
        ("d-c1", "curse"),
        ("d-o1", "quest"),
    ]
    for ref, ctype in draw_specs:
        objs[ref] = {
            "kind": "card",
            "definition_id": f"CARD.{ref.upper()}",
            "name": ref,
            "upgrades": 0,
            "card_type": ctype,
            "rarity": "common",
            "cost": {"energy": 1},
            "keywords": [],
        }
        descs[ref] = f"{ref} desc."
    cast(JsonObj, st["piles"])["draw"] = [ref for ref, _ in draw_specs]
    out_draw7 = _render_reply(combat, cache, tool_name="combat_inspect")
    assert "DRAW_SUMMARY: n=7 (A=2 S=1 P=1 St=1 Cur=1 O=1) empties_in=2T shuffle_in~2T" in out_draw7

    # n < base_draw (3 < 6) -> empties and triggers shuffle on next base draw (1T).
    cast(JsonObj, st["piles"])["draw"] = ["d-a1", "d-a2", "d-s1"]
    out_draw3 = _render_reply(combat, cache, tool_name="combat_act")
    assert "DRAW_SUMMARY: n=3 (A=2 S=1) empties_in=1T shuffle_in~1T" in out_draw3

    # Exact multiple n == base_draw (6) -> empties in 1T WITHOUT shuffling until next draw (2T).
    cast(JsonObj, st["piles"])["draw"] = [ref for ref, _ in draw_specs[:6]]
    out_draw6_full = _render_reply(combat, cache, full=True, tool_name="combat_inspect")
    assert (
        "DRAW_SUMMARY: n=6 (A=2 S=1 P=1 St=1 Cur=1) empties_in=1T shuffle_in~2T" in out_draw6_full
    )

    # Exact multiple n == 2 * base_draw (12) -> empties in 2T, shuffle_in~3T.
    twelve_draw: list[str] = []
    for idx in range(12):
        ref = f"d-twelve-{idx}"
        twelve_draw.append(ref)
        objs[ref] = dict(cast(JsonObj, objs["d-a1"]))
        descs[ref] = "Strike."
    cast(JsonObj, st["piles"])["draw"] = twelve_draw
    out_draw12 = _render_reply(combat, cache, tool_name="combat_act")
    assert "DRAW_SUMMARY: n=12 (A=12) empties_in=2T shuffle_in~3T" in out_draw12

    # n == 0 or n > 12 -> omitted.
    cast(JsonObj, st["piles"])["draw"] = []
    out_draw0 = _render_reply(combat, cache, tool_name="combat_act")
    assert "DRAW_SUMMARY:" not in out_draw0
    big_draw = list(twelve_draw)
    objs["d-big-12"] = dict(cast(JsonObj, objs["d-a1"]))
    descs["d-big-12"] = "Strike."
    big_draw.append("d-big-12")
    cast(JsonObj, st["piles"])["draw"] = big_draw
    out_draw13 = _render_reply(combat, cache, tool_name="combat_act")
    assert "DRAW_SUMMARY:" not in out_draw13

    # 2. Rest-Site Post-Heal HP% Preview (Chinese base, Regal Pillow bonus, cap, English,
    #    percentage/non-HP paren rejection, and non-heal/disabled exclusions).
    rest_payload = _base_run_payload(
        act=1,
        floor=9,
        position="map:8:1",
        room_type="restsite",
        screen="rest",
        objects={
            "opt-rest-zh": {"kind": "option", "name": "休息"},
            "opt-rest-pillow": {"kind": "option", "name": "休息"},
            "opt-rest-en": {"kind": "option", "name": "Rest"},
            "opt-rest-paren": {"kind": "option", "name": "Rest"},
            "opt-rest-direct": {"kind": "option", "name": "Rest"},
            "opt-rest-max-ignore": {"kind": "option", "name": "Rest"},
            "opt-rest-pct-ignore": {"kind": "option", "name": "Rest"},
            "opt-rest-gold-ignore": {"kind": "option", "name": "Rest"},
            "opt-smith": {"kind": "option", "name": "锻造"},
            "opt-lift": {"kind": "option", "name": "Lift"},
            "opt-mend-en": {"kind": "option", "name": "Mend"},
            "opt-mend-zh": {"kind": "option", "name": "疗伤"},
            "opt-sacrifice": {"kind": "option", "name": "Sacrifice"},
            "opt-empower": {"kind": "option", "name": "Empower"},
            "opt-disabled": {"kind": "option", "name": "休息"},
        },
        descriptions={
            "opt-rest-zh": "回复最大生命值的30%（24）。",
            "opt-rest-pillow": "回复最大生命值的30%（24）。 皇家枕头提供+15点生命。",
            "opt-rest-en": "Heal for 30% of your Max HP (24). +15 HP from Regal Pillow.",
            "opt-rest-paren": "Heal for 30% of your Max HP (24) (+15 from Regal Pillow).",
            "opt-rest-direct": "Heal 39 HP (30% of Max HP + 15 HP).",
            "opt-rest-max-ignore": "Heal for 30% of your Max HP (24) (+5 Max HP). Max HP +5 HP.",
            "opt-rest-pct-ignore": "Heal for 30% of your Max HP (24) (+10%) (+10％ from Relic).",
            "opt-rest-gold-ignore": "Heal for 30% of your Max HP (24) (+15 Gold).",
            "opt-smith": "升级你牌组中的1张牌。",
            "opt-lift": "Gain +1 Strength at the start of each combat.",
            "opt-mend-en": "Heal another ally for 30% of their Max HP (24).",
            "opt-mend-zh": "为一名队友回复最大生命值的30%（24）。",
            "opt-sacrifice": "Lose 25% of your Max HP (20) to gain a relic.",
            "opt-empower": "Increase your Max HP by 10% (8).",
            "opt-disabled": "回复最大生命值的30%（24）。",
        },
        actions=[
            {"ref": "act-r1", "label": "休息", "enabled": True, "subject": "opt-rest-zh"},
            {"ref": "act-r2", "label": "休息", "enabled": True, "subject": "opt-rest-pillow"},
            {"ref": "act-r3", "label": "Rest", "enabled": True, "subject": "opt-rest-en"},
            {"ref": "act-r4", "label": "Rest", "enabled": True, "subject": "opt-rest-paren"},
            {"ref": "act-r5", "label": "Rest", "enabled": True, "subject": "opt-rest-direct"},
            {"ref": "act-r6", "label": "Rest", "enabled": True, "subject": "opt-rest-max-ignore"},
            {"ref": "act-r7", "label": "Rest", "enabled": True, "subject": "opt-rest-pct-ignore"},
            {"ref": "act-r8", "label": "Rest", "enabled": True, "subject": "opt-rest-gold-ignore"},
            {"ref": "act-smith", "label": "锻造", "enabled": True, "subject": "opt-smith"},
            {"ref": "act-lift", "label": "Lift", "enabled": True, "subject": "opt-lift"},
            {"ref": "act-mend-en", "label": "Mend", "enabled": True, "subject": "opt-mend-en"},
            {"ref": "act-mend-zh", "label": "疗伤", "enabled": True, "subject": "opt-mend-zh"},
            {"ref": "act-sac", "label": "Sacrifice", "enabled": True, "subject": "opt-sacrifice"},
            {"ref": "act-emp", "label": "Empower", "enabled": True, "subject": "opt-empower"},
            {
                "ref": "act-dis",
                "label": "休息",
                "enabled": False,
                "reason": "Blocked",
                "subject": "opt-disabled",
            },
        ],
    )
    cast(JsonObj, cast(JsonObj, rest_payload["state"])["player"])["hp"] = 24
    cast(JsonObj, cast(JsonObj, rest_payload["state"])["player"])["max_hp"] = 80
    out_rest = _render_reply(rest_payload, {}, full=True, tool_name="run_inspect")
    assert '"回复最大生命值的30%（24）。" -> HP 48/80 (60%)' in out_rest
    assert '"回复最大生命值的30%（24）。 皇家枕头提供+15点生命。" -> HP 63/80 (79%)' in out_rest
    assert (
        '"Heal for 30% of your Max HP (24). +15 HP from Regal Pillow." -> HP 63/80 (79%)'
    ) in out_rest
    assert (
        '"Heal for 30% of your Max HP (24) (+15 from Regal Pillow)." -> HP 63/80 (79%)'
    ) in out_rest
    assert '"Heal 39 HP (30% of Max HP + 15 HP)." -> HP 63/80 (79%)' in out_rest
    assert (
        '"Heal for 30% of your Max HP (24) (+5 Max HP). Max HP +5 HP." -> HP 48/80 (60%)'
    ) in out_rest
    assert (
        '"Heal for 30% of your Max HP (24) (+10%) (+10％ from Relic)." -> HP 48/80 (60%)'
    ) in out_rest
    assert '"Heal for 30% of your Max HP (24) (+15 Gold)." -> HP 48/80 (60%)' in out_rest
    for non_heal_ref in (
        "act-smith",
        "act-lift",
        "act-mend-en",
        "act-mend-zh",
        "act-sac",
        "act-emp",
        "act-dis",
    ):
        line = next(ln for ln in out_rest.splitlines() if non_heal_ref in ln)
        assert "-> HP" not in line, f"Unexpected heal preview on {non_heal_ref}: {line}"

    # Cap at max_hp when hp + heal > max_hp, AND clamp when base_heal + bonus_heal > max_hp.
    cast(JsonObj, cast(JsonObj, rest_payload["state"])["player"])["hp"] = 65
    out_rest_cap = _render_reply(rest_payload, {}, full=True, tool_name="run_inspect")
    assert '"回复最大生命值的30%（24）。" -> HP 80/80 (100%)' in out_rest_cap

    low_max_rest = _base_run_payload(
        act=1,
        floor=9,
        position="map:8:1",
        room_type="restsite",
        screen="rest",
        objects={"opt-low": {"kind": "option", "name": "Rest"}},
        descriptions={"opt-low": "Heal for 30% of your Max HP (6). +15 HP from Regal Pillow."},
        actions=[{"ref": "act-low", "label": "Rest", "enabled": True, "subject": "opt-low"}],
    )
    cast(JsonObj, cast(JsonObj, low_max_rest["state"])["player"])["hp"] = 5
    cast(JsonObj, cast(JsonObj, low_max_rest["state"])["player"])["max_hp"] = 20
    out_low_max = _render_reply(low_max_rest, {}, full=True, tool_name="run_inspect")
    assert (
        '"Heal for 30% of your Max HP (6). +15 HP from Regal Pillow." -> HP 20/20 (100%)'
    ) in out_low_max

    # 3. SHOP_BUDGET: affordable, short, sold-out, and shop entrance (no offers).
    shop_payload = _base_run_payload(
        act=1,
        floor=12,
        position="map:11:0",
        room_type="shop",
        screen="shop",
        offers=[
            {
                "ref": "offer-rem",
                "kind": "service",
                "price": 75,
                "stocked": True,
                "contents": [],
                "actions": ["act-rem"],
            }
        ],
        actions=[
            {"ref": "act-rem", "label": "Card Removal", "enabled": True, "subject": "offer-rem"}
        ],
    )
    cast(JsonObj, cast(JsonObj, shop_payload["state"])["player"])["gold"] = 216
    out_shop_ok = _render_reply(shop_payload, {}, full=True, tool_name="run_inspect")
    assert "SHOP_BUDGET: gold=216 | remove=75g (after_rem=141g)\nOFFERS:" in out_shop_ok

    # Short gold (action disabled by insufficient gold, stocked=True).
    cast(JsonObj, cast(JsonObj, shop_payload["state"])["player"])["gold"] = 60
    cast(list[JsonObj], cast(JsonObj, shop_payload["state"])["actions"])[0]["enabled"] = False
    out_shop_short = _render_reply(shop_payload, {}, full=True, tool_name="run_inspect")
    assert "SHOP_BUDGET: gold=60 | remove=75g (short 15g)\nOFFERS:" in out_shop_short

    # Sold-out removal -> gold only.
    cast(JsonObj, cast(JsonObj, shop_payload["state"])["player"])["gold"] = 216
    cast(list[JsonObj], cast(JsonObj, shop_payload["state"])["offers"])[0]["stocked"] = False
    out_shop_sold = _render_reply(shop_payload, {}, full=True, tool_name="run_inspect")
    assert "SHOP_BUDGET: gold=216\nOFFERS:" in out_shop_sold

    # Shop entrance (offers empty) -> omitted.
    cast(JsonObj, shop_payload["state"])["offers"] = []
    out_shop_closed = _render_reply(shop_payload, {}, full=True, tool_name="run_inspect")
    assert "SHOP_BUDGET:" not in out_shop_closed


def test_uniform_max_bytes_enforcement_for_state_null_large_body_and_paginated_overflow(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # 1. STATE: null with large DATA respects --max-bytes and paginates via overflow.
    big_blob = "数据-" + ("abcde12345" * 420) + "-END_MARKER"
    null_state_payload: JsonObj = {
        "outcome": {"status": "completed"},
        "state": None,
        "data": {"entries": [big_blob]},
    }
    # 2. Normal state with huge static MAP + DATA respects --max-bytes and defers body cleanly.
    heavy_run = _base_run_payload(act=1, floor=1, screen="map")
    heavy_run["map"] = {
        "bosses": [{"name": "Boss", "definition_id": "ENCOUNTER.BOSS"}],
        "elite_pool": [],
        "legal_destinations": ["map:1:0"],
        "nodes": [
            {
                "position": f"map:{row}:{col}",
                "room_type": "monster",
                "children": [f"map:{row + 1}:{col}"],
            }
            for row in range(1, 35)
            for col in range(3)
        ],
    }
    heavy_run["data"] = {"notes": {"other": "Z" * 2400}}

    server, url, _reqs = _start_fake_server([null_state_payload, null_state_payload, heavy_run])
    try:
        # STATE: null stays strictly <= 1200 bytes (including trailing newline).
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "budget-null",
                "--max-bytes",
                "1200",
                "call",
                "run_knowledge",
                '{"mode":"catalog"}',
            ],
        )
        assert _cli_main() == 0
        out_null = capsys.readouterr().out
        assert len(out_null.encode("utf-8")) <= 1200
        assert "OUTCOME: status=completed" in out_null
        assert "STATE: null" in out_null
        assert "OVERFLOW: deferred 1 body line" in out_null
        assert "sts2_cli overflow" in out_null
        assert "END_MARKER" not in out_null

        # Tiny --max-bytes smaller than minimal overflow page fails cleanly without losing queue.
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "budget-null",
                "--max-bytes",
                "20",
                "overflow",
            ],
        )
        assert _cli_main() == 2
        assert "--max-bytes" in capsys.readouterr().err

        # Paginate deferred DATA across multiple overflow calls, each strictly <= 1200 bytes.
        pages: list[str] = []
        for _ in range(12):
            monkeypatch.setattr(
                "sys.argv",
                [
                    "sts2_cli.py",
                    "--url",
                    url,
                    "--session",
                    "budget-null",
                    "--max-bytes",
                    "1200",
                    "overflow",
                ],
            )
            assert _cli_main() == 0
            page = capsys.readouterr().out
            assert len(page.encode("utf-8")) <= 1200
            if page.strip() == "OVERFLOW: none":
                break
            pages.append(page)
        assert len(pages) >= 3
        combined_data_lines = "".join(
            line
            for pg in pages
            for line in pg.splitlines()
            if not line.startswith("BODY (deferred):") and not line.startswith("OVERFLOW:")
        )
        assert big_blob in combined_data_lines
        assert combined_data_lines.startswith("DATA: ")

        # Tiny --max-bytes smaller than minimal receipt errors with exit code 2.
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "budget-tiny",
                "--max-bytes",
                "30",
                "call",
                "run_knowledge",
                '{"mode":"catalog"}',
            ],
        )
        assert _cli_main() == 2
        assert "--max-bytes" in capsys.readouterr().err

        # Large static MAP + DATA reply stays strictly <= 1800 bytes and defers body to overflow.
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "budget-heavy",
                "--max-bytes",
                "1800",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_heavy = capsys.readouterr().out
        assert len(out_heavy.encode("utf-8")) <= 1800
        assert "OUTCOME: status=completed" in out_heavy
        assert "STATE: phase=run" in out_heavy
        assert "OVERFLOW: deferred " in out_heavy
        assert "body" in out_heavy

        # Drain heavy overflow in bounded pages.
        heavy_pages: list[str] = []
        for _ in range(12):
            monkeypatch.setattr(
                "sys.argv",
                [
                    "sts2_cli.py",
                    "--url",
                    url,
                    "--session",
                    "budget-heavy",
                    "--max-bytes",
                    "1800",
                    "overflow",
                ],
            )
            assert _cli_main() == 0
            pg = capsys.readouterr().out
            assert len(pg.encode("utf-8")) <= 1800
            if pg.strip() == "OVERFLOW: none":
                break
            heavy_pages.append(pg)
        assert len(heavy_pages) >= 2
        assert "ZZZZ" in "".join(heavy_pages)
    finally:
        server.shutdown()


def test_overflow_queue_retains_unconsumed_entries_and_no_session_honesty(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    # Call 1 overflows mechanism A and guidance B.
    call1 = _base_run_payload(
        act=1,
        floor=2,
        screen="event",
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "EVENT.RULE_A",
                "name": "RuleA",
                "text": "Unique RuleA text that disappears on next turn. " * 18,
                "owner": "event",
            }
        ],
    )
    call1["guidance"] = [
        {
            "id": "guides/card/guide-b",
            "name": "CARD.GUIDE_B",
            "body": "GuideB body that will still exist on next turn. " * 18,
        }
    ]
    # Call 2 is a normal non-overflow reply that carries GuideB (auto-emitted) but NOT RuleA!
    call2 = _base_run_payload(act=1, floor=3, screen="map", mechanisms=[])
    call2["guidance"] = list(cast(list[JsonObj], call1["guidance"]))
    # Call 3 overflows mechanism C; RuleA MUST NOT be overwritten!
    call3 = _base_run_payload(
        act=1,
        floor=4,
        screen="event",
        mechanisms=[
            {
                "kind": "other",
                "definition_id": "EVENT.RULE_C",
                "name": "RuleC",
                "text": "Unique RuleC text appended to pending overflow. " * 18,
                "owner": "event",
            }
        ],
    )

    server, url, _reqs = _start_fake_server([call1, call2, call3, call1])
    try:
        # Call 1: both RuleA and GuideB defer under tight budget.
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "retain-ovf",
                "--max-bytes",
                "900",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out1 = capsys.readouterr().out
        assert len(out1.encode("utf-8")) <= 900
        assert "OVERFLOW: deferred " in out1
        assert "Unique RuleA text" not in out1
        assert "GuideB body" not in out1

        # Call 2: normal reply auto-emits GuideB (pruned from queue), while RuleA stays queued!
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "retain-ovf",
                "--max-bytes",
                "9400",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out2 = capsys.readouterr().out
        assert "GuideB body" in out2
        assert "OVERFLOW:" not in out2

        # Call 3: overflows RuleC; RuleA is STILL preserved ahead of RuleC.
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "retain-ovf",
                "--max-bytes",
                "900",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out3 = capsys.readouterr().out
        assert len(out3.encode("utf-8")) <= 900
        assert "OVERFLOW: deferred " in out3

        # Reading overflow delivers BOTH RuleA and RuleC (and does NOT repeat GuideB).
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "retain-ovf",
                "--max-bytes",
                "1200",
                "overflow",
            ],
        )
        assert _cli_main() == 0
        ovf_page1 = capsys.readouterr().out
        assert len(ovf_page1.encode("utf-8")) <= 1200
        assert "Unique RuleA text" in ovf_page1
        assert "GuideB body" not in ovf_page1
        assert "1 more item(s) remaining" in ovf_page1

        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "retain-ovf",
                "--max-bytes",
                "1200",
                "overflow",
            ],
        )
        assert _cli_main() == 0
        ovf_page2 = capsys.readouterr().out
        assert len(ovf_page2.encode("utf-8")) <= 1200
        assert "Unique RuleC text" in ovf_page2
        assert "remaining" not in ovf_page2

        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "retain-ovf", "overflow"],
        )
        assert _cli_main() == 0
        assert capsys.readouterr().out.strip() == "OVERFLOW: none"

        # Without --session, CLI does NOT promise saved overflow recovery.
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--max-bytes",
                "900",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_nosess = capsys.readouterr().out
        assert len(out_nosess.encode("utf-8")) <= 900
        assert "OVERFLOW: omitted " in out_nosess
        assert "pass --session" in out_nosess
        assert "auto-emitted next turn" not in out_nosess
    finally:
        server.shutdown()


def test_boss2_boundary_unification_and_hard_handoff_precedence(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def cache_path(session: str) -> Path:
        return tmp_path / f"{session}.json"

    monkeypatch.setattr(_MOD, "_cache_path", cache_path)

    boss2_map = _base_run_payload(
        act=3,
        floor=48,
        position="map:16:3",
        room_type="boss",
        screen="map",
        actions=[{"ref": "m-b2", "label": "Boss 2", "enabled": True, "destination": "map:17:3"}],
    )
    cast(JsonObj, cast(JsonObj, boss2_map["state"])["progress"])["bosses_left"] = 1
    boss2_map["map"] = {
        "bosses": [
            {"name": "Boss 1", "definition_id": "ENCOUNTER.BOSS_1"},
            {"name": "Boss 2", "definition_id": "ENCOUNTER.BOSS_2"},
        ],
        "nodes": [
            {"position": "map:16:3", "room_type": "boss", "children": ["map:17:3"]},
            {"position": "map:17:3", "room_type": "boss", "children": []},
        ],
        "legal_destinations": ["map:17:3"],
    }
    server, url, reqs = _start_fake_server([boss2_map, boss2_map])
    try:
        # 1. Fresh session (no prior cache) landing directly on Boss 2 map stops auto-travel,
        #    emits BOSS2_NEXT: bosses_left=1, and does NOT emit RELAY_RECOMMENDED!
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "fresh-boss2",
                "--auto",
                "--stop-before-boss2",
                "--relay-calls",
                "1",
                "--relay-before-boss",
                "1",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_fresh = capsys.readouterr().out
        assert "stopped before boss 2" in out_fresh
        assert "BOSS2_NEXT: bosses_left=1" in out_fresh
        assert "RELAY_RECOMMENDED" not in out_fresh
        assert len(reqs) == 1

        # 2. Existing session with last_bosses_left=2 AND calls >= relay_calls: hard handoff
        #    BOSS2_NEXT takes precedence over RELAY_RECOMMENDED (never emits both).
        cache_path("hist-boss2").write_text(
            json.dumps(
                {
                    "game_instance_id": "game-1",
                    "run_id": "run-1",
                    "last_act": 3,
                    "last_floor": 48,
                    "last_bosses_left": 2,
                    "calls": 35,
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "sys.argv",
            [
                "sts2_cli.py",
                "--url",
                url,
                "--session",
                "hist-boss2",
                "--auto",
                "--stop-before-boss2",
                "--relay-calls",
                "25",
                "state",
                "run",
            ],
        )
        assert _cli_main() == 0
        out_hist = capsys.readouterr().out
        assert "stopped before boss 2" in out_hist
        assert "BOSS2_NEXT: bosses_left=1" in out_hist
        assert "RELAY_RECOMMENDED" not in out_hist
        assert len(reqs) == 2
    finally:
        server.shutdown()
