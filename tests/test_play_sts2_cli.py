"""Automated tests for the standalone skills/play-sts2/scripts/sts2_cli.py client."""

import importlib.util
import json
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
    payload = _base_run_payload()
    first = _render_reply(payload, cache)
    second = _render_reply(payload, cache)

    assert "MECHANISMS (new):" in first
    assert "Act Boss(ENCOUNTER.BOSS_A)" in first
    assert "Burning Blood" in first
    assert "MECHANISMS (new):" not in second
    assert "session_calls=2" in second


def test_new_run_detected_via_location_even_at_same_character_act_and_floor() -> None:
    cache: JsonObj = {}
    first_payload = _base_run_payload(run_id="run-1", node_id="node-1", act=1, floor=1)
    _render_reply(first_payload, cache)
    cache["opened_shops"] = ["game-1:run-1:node-1"]
    cache["opened_card_offers"] = ["game-1:run-1:node-1:offer-a"]

    restarted_same_floor = _base_run_payload(run_id="run-2", node_id="node-1", act=1, floor=1)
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


def test_rotation_hint_at_24_calls_and_handoff_trim_and_mechanism_completeness() -> None:
    cache: JsonObj = {"calls": 23}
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

    assert "session_calls=24" in rendered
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
        "TURN_ACTIVITY: cards_played=2 attacks_played=1 skills_played=1 "
        "powers_played=0 cards_exhausted=0 cards_discarded=1" in out1
    )
    assert "SLY_THIS_TURN" in out1
    assert "NEEDS_TARGET" in out1
    assert "PILE.DISCARD (1): Prepared Shot(energy=1)[SLY_THIS_TURN][c2]" in out1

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
    assert (
        "TURN_ACTIVITY: cards_played=0 attacks_played=0 skills_played=0 "
        "powers_played=0 cards_exhausted=0" in out2
    )
    assert "SLY_THIS_TURN" not in out2
    assert "NEEDS_TARGET" not in out2
    # Losing is_sly_this_turn in discard pile MUST invalidate pile unchanged cache.
    assert "PILE.DISCARD (1): Prepared Shot(energy=1)[c2]" in out2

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
                "definition_id": "ENCOUNTER.BOSS_LONG",
                "name": "Act Boss",
                "text": "Very long boss rule text " * 20,
                "owner": "act",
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
        assert "Very long boss rule text" not in out1
        assert "ACTIONS:" in out1

        monkeypatch.setattr(
            "sys.argv",
            ["sts2_cli.py", "--url", url, "--session", "nomech", "state", "run"],
        )
        assert _cli_main() == 0
        out2 = capsys.readouterr().out
        assert "MECHANISMS (new):" in out2
        assert "Very long boss rule text" in out2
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

    # Combat session (including combat_act exiting to phase=run) emits ROTATE_RECOMMENDED at 24.
    combat_cache: JsonObj = {"calls": 23}
    out_combat_24 = _render_reply(
        combat_payload, combat_cache, tool_name="combat_act", handoff_trim=True
    )
    assert "session_calls=24" in out_combat_24
    assert "ROTATE_RECOMMENDED" in out_combat_24

    combat_exit_cache: JsonObj = {"calls": 23}
    out_combat_exit = _render_reply(
        run_payload, combat_exit_cache, tool_name="combat_act", handoff_trim=True
    )
    assert "session_calls=24" in out_combat_exit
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
