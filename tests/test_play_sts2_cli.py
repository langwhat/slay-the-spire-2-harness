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
_fmt_combat_constraints = cast(Callable[..., str], _NS["_fmt_combat_constraints"])
_fmt_enemy_line = cast(Callable[[JsonObj], str], _NS["_fmt_enemy_line"])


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
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    host = server.server_address[0]
    port = server.server_address[1]
    assert isinstance(host, str)
    return server, f"http://{host}:{port}", requests_log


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


def test_clip_notes_aborts_on_busy_preread_and_tiny_budget_preserves_completed_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("STS2_CLI_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("STS2_CLI_URL", raising=False)
    monkeypatch.delenv("STS2_CLI_SESSION", raising=False)
    monkeypatch.delenv("STS2_CLI_MAX_BYTES", raising=False)

    # 1. --clip-notes aborts locally when pre-reading existing notes returns busy.
    busy_reply: JsonObj = {
        "outcome": {"status": "rejected", "reason": {"code": "busy", "message": "Busy."}},
        "state": None,
    }
    server1, url1, reqs1 = _start_fake_server([busy_reply])
    try:
        long_plan = "a" * 500
        rc = _cmd_call(
            url1,
            "run_act",
            json.dumps(
                {
                    "steps": [{"kind": "interact", "action": "travel"}],
                    "notes": {"plan": long_plan},
                }
            ),
            session="clip-busy",
            full=False,
            raw=False,
            clip_notes=True,
        )
        assert rc == 2
        assert "could not read existing notes" in capsys.readouterr().err
        assert [path for path, _ in reqs1] == ["/tools/run_notes"]
    finally:
        server1.shutdown()

    # 2. Tiny --max-bytes after a completed run_act exits 0 with outcome summary (no retry hazard),
    # and respects the exact byte budget including trailing newline (routing overflow to stderr).
    act_reply: JsonObj = {
        "outcome": {"status": "completed", "completed_steps": 1},
        "state": _base_run_payload()["state"],
    }
    server2, url2, reqs2 = _start_fake_server([act_reply, act_reply])
    try:
        rc = _cmd_call(
            url2,
            "run_act",
            json.dumps({"steps": [{"kind": "interact", "action": "travel"}]}),
            session="tiny-budget",
            full=False,
            raw=False,
            max_bytes=128,
        )
        captured = capsys.readouterr()
        assert rc == 0
        assert len(captured.out.encode("utf-8")) <= 128
        assert "OUTCOME: completed (completed_steps=1)" in captured.out
        assert "do not retry" in captured.out.lower()

        rc_tight = _cmd_call(
            url2,
            "run_act",
            json.dumps({"steps": [{"kind": "interact", "action": "travel"}]}),
            session="tiny-budget-tight",
            full=False,
            raw=False,
            max_bytes=119,
        )
        captured_tight = capsys.readouterr()
        assert rc_tight == 0
        assert captured_tight.out == ""
        assert "OUTCOME: completed (completed_steps=1)" in captured_tight.err
        assert "do not retry" in captured_tight.err.lower()
        assert len(reqs2) == 2
    finally:
        server2.shutdown()

    # 3. run_inspect --auto that executed auto-advance writes also exits 0 under tiny budget.
    inspect_with_proceed = _base_run_payload(
        screen="rewards",
        actions=[
            {"ref": "act-proceed", "label": "Proceed", "enabled": True, "operation": "proceed"}
        ],
    )
    after_proceed = _base_run_payload(
        screen="map",
        actions=[{"ref": "act-m1", "label": "Room 1", "enabled": True}],
    )
    after_proceed["outcome"] = {"status": "completed", "completed_steps": 1}
    server3, url3, reqs3 = _start_fake_server([inspect_with_proceed, after_proceed])
    try:
        rc_auto = _cmd_call(
            url3,
            "run_inspect",
            json.dumps({"area": "state"}),
            session="tiny-auto",
            full=False,
            raw=False,
            auto=True,
            max_bytes=128,
        )
        captured_auto = capsys.readouterr()
        assert rc_auto == 0
        assert len(captured_auto.out.encode("utf-8")) <= 128
        combined = captured_auto.out + captured_auto.err
        assert "auto_steps=1" in combined
        assert "do not retry" in combined.lower()
        assert [path for path, _ in reqs3] == ["/tools/run_inspect", "/tools/run_act"]
    finally:
        server3.shutdown()


def test_combat_constraints_wither_reattach_focus_and_combat_card_guidance() -> None:
    # 1. Wither=1 via display_amount (while static amount stays 6) + Decaying Focus
    state_wither: JsonObj = {
        "piles": {"hand": [], "exhaust": ["card:bomb"]},
        "enemies": [
            {
                "hp": 400,
                "powers": [
                    {
                        "definition_id": "POWER.WITHERING_PRESENCE_POWER",
                        "amount": 6,
                        "display_amount": 1,
                    }
                ],
            }
        ],
    }
    objects_wither: JsonObj = {"card:bomb": {"definition_id": "CARD.BOMBARDMENT"}}
    player_bias: JsonObj = {
        "powers": [
            {"definition_id": "POWER.FOCUS_POWER", "amount": 4},
            {"definition_id": "POWER.BIASED_COGNITION_POWER", "amount": 1},
        ]
    }
    line = _fmt_combat_constraints(state_wither, objects_wither, {}, player_bias)
    assert "WITHER_NEXT_PLAY(BOMBARDMENT_AUTO_PLAY)" in line
    assert "DECAYING_FOCUS(focus=4,-1/T)" in line

    # Without Bombardment in exhaust, emit plain WITHER_NEXT_PLAY
    line_plain = _fmt_combat_constraints(state_wither, {}, {}, {})
    assert "WITHER_NEXT_PLAY" in line_plain
    assert "BOMBARDMENT_AUTO_PLAY" not in line_plain

    # When display_amount > 1, do not emit WITHER_NEXT_PLAY even if amount is present
    state_wither_two: JsonObj = {
        "piles": {"hand": [], "exhaust": []},
        "enemies": [
            {
                "hp": 400,
                "powers": [
                    {
                        "definition_id": "POWER.WITHERING_PRESENCE_POWER",
                        "amount": 6,
                        "display_amount": 2,
                    }
                ],
            }
        ],
    }
    assert "WITHER_NEXT_PLAY" not in _fmt_combat_constraints(state_wither_two, {}, {}, {})

    # 2. Reattach sync when 1 segment is downed or HP spread >= 20
    state_reattach: JsonObj = {
        "piles": {"hand": [], "exhaust": []},
        "enemies": [
            {"hp": 0, "powers": [{"definition_id": "POWER.REATTACH_POWER", "amount": 1}]},
            {"hp": 31, "powers": [{"definition_id": "POWER.REATTACH_POWER", "amount": 1}]},
            {"hp": 30, "powers": [{"definition_id": "POWER.REATTACH_POWER", "amount": 1}]},
        ],
    }
    line_reattach = _fmt_combat_constraints(state_reattach, {}, {}, {})
    assert "REATTACH_SYNC(downed=1/3,hp=0/31/30)" in line_reattach

    # 3. Promoted combat card guide re-emits on combat entry even if seen in an earlier run segment
    combat_payload: JsonObj = {
        "outcome": {"status": "completed"},
        "state": {
            "phase": "combat",
            "screen": "combat",
            "turn": 1,
            "progress": {
                "act": 3,
                "acts": 3,
                "floor": 48,
                "position": "map:16:0",
                "room_type": "boss",
                "bosses_left": 2,
            },
            "player": {"hp": 60, "max_hp": 80, "block": 0, "resources": {"energy": 3}},
            "piles": {"hand": ["card:bc"], "draw": [], "discard": [], "exhaust": []},
            "enemies": [
                {
                    "ref": "enemy:1",
                    "name": "Queen",
                    "definition_id": "MONSTER.QUEEN",
                    "hp": 419,
                    "max_hp": 419,
                    "block": 0,
                    "intents": [],
                    "powers": [],
                }
            ],
            "potions": [],
            "relics": [],
        },
        "encounter": {"name": "Queen", "definition_id": "ENCOUNTER.QUEEN_BOSS"},
        "objects": {
            "card:bc": {"definition_id": "CARD.BIASED_COGNITION", "name": "Biased Cognition"}
        },
        "guidance": [
            {
                "id": "guides/card/biased-cognition",
                "name": "CARD.BIASED_COGNITION",
                "subjects": [{"category": "card", "id": "CARD.BIASED_COGNITION"}],
                "body": "Hold Biased Cognition for the finishing window in long Boss fights.",
            }
        ],
    }
    prior_cache: JsonObj = {
        "game_instance_id": "g1",
        "run_id": "r1",
        "last_node": "map:15:0",
        "seen_guidance": {
            "guides/card/biased-cognition": "stale-or-matching",
        },
    }
    rendered = _render_reply(
        combat_payload,
        prior_cache,
        tool_name="combat_inspect",
        full=False,
        segment_start=True,
    )
    assert "guides/card/biased-cognition" in rendered


def test_sts2_cli_surfaces_macro_fields_per_node_odds_and_enemy_recent_moves() -> None:
    # 1. Run header surfaces pot_odds & rem_cost; Map surfaces elites_left, weak/hard_pool,
    # and compact modal unknown odds.
    odds_no_shop: JsonObj = {
        "monster": 0.1,
        "elite": 0,
        "event": 0.88,
        "shop": 0,
        "treasure": 0.02,
    }
    odds_normal: JsonObj = {
        "monster": 0.1,
        "elite": 0,
        "event": 0.85,
        "shop": 0.03,
        "treasure": 0.02,
    }
    run_payload: JsonObj = {
        "outcome": {"status": "completed"},
        "location": {"game_instance_id": "g1", "run_id": "r1", "node_id": "n2", "owner": "run"},
        "state": {
            "phase": "run",
            "control": "ready",
            "screen": "map",
            "card_rarity_offset": 0.05,
            "potion_reward_odds": 0.6,
            "progress": {
                "act": 1,
                "acts": 3,
                "floor": 4,
                "position": "map:3:0",
                "room_type": "monster",
                "name": "Overgrowth",
                "definition_id": "ACT.OVERGROWTH",
            },
            "player": {
                "name": "Ironclad",
                "definition_id": "CHARACTER.IRONCLAD",
                "hp": 68,
                "max_hp": 80,
                "gold": 140,
                "potion_slot_count": 3,
                "empty_potion_slot_count": 2,
                "base_draw": 5,
                "base_energy": 3,
                "base_orb_slots": 0,
                "next_shop_removal_cost": 100,
            },
            "relics": [],
            "potions": [],
            "actions": [],
            "selection": None,
            "deck": [],
            "offers": [],
            "event": None,
        },
        "map": {
            "bosses": [{"name": "Vantom", "definition_id": "ENCOUNTER.VANTOM_BOSS"}],
            "elite_pool": [
                {"name": "Byrdonis", "definition_id": "ENCOUNTER.BYRDONIS_ELITE"},
                {"name": "Phrog Parasite", "definition_id": "ENCOUNTER.PHROG_ELITE"},
                {"name": "Skulking Colony", "definition_id": "ENCOUNTER.SKULKING_ELITE"},
            ],
            "elites_fought_this_act": ["ENCOUNTER.BYRDONIS_ELITE"],
            "normal_combats_this_act": 2,
            "weak_encounters_in_act": 3,
            "legal_destinations": ["map:4:0", "map:4:1"],
            "nodes": [
                {
                    "position": "map:4:0",
                    "room_type": "unknown",
                    "children": ["map:5:0"],
                    "odds": odds_no_shop,
                },
                {
                    "position": "map:4:1",
                    "room_type": "unknown",
                    "children": ["map:5:1"],
                    "odds": odds_normal,
                },
                {
                    "position": "map:6:1",
                    "room_type": "unknown",
                    "children": ["map:7:1"],
                    "odds": odds_normal,
                },
                {"position": "map:5:0", "room_type": "shop", "children": []},
                {"position": "map:5:1", "room_type": "monster", "children": ["map:6:1"]},
                {"position": "map:7:1", "room_type": "boss", "children": []},
            ],
        },
        "objects": {},
        "descriptions": {},
        "modifier_descriptions": {},
        "generated": {},
        "mechanisms": [],
        "upgrades": {},
        "run_rules": {"ascension": 9, "rules": []},
    }
    expected_elites_left = (
        "elites_left=[Phrog Parasite(ENCOUNTER.PHROG_ELITE), "
        "Skulking Colony(ENCOUNTER.SKULKING_ELITE)]"
    )
    cache: JsonObj = {}
    rendered_run = _render_reply(run_payload, cache, tool_name="state", full=True)
    assert "pot_odds=60%" in rendered_run
    assert "rem_cost=100g" in rendered_run
    assert expected_elites_left in rendered_run
    assert "weak=2/3" in rendered_run
    # Modal unknown odds appear once in Map header; only exception node map:4:0 gets inline odds.
    assert "unknown_odds={mon:0.1,elite:0,event:0.85,shop:0.03,treas:0.02}" in rendered_run
    assert (
        "map:4:0:unknown{mon:0.1,elite:0,event:0.88,shop:0,treas:0.02}->[map:5:0]" in rendered_run
    )
    assert "map:4:1:unknown->[map:5:1]" in rendered_run

    # After 3rd normal combat (unchanged topology), MAP summary flips from weak=2/3 to hard_pool.
    run_payload_hard = json.loads(json.dumps(run_payload))
    run_payload_hard["map"]["normal_combats_this_act"] = 3
    rendered_hard = _render_reply(run_payload_hard, cache, tool_name="state", full=False)
    assert "MAP: unchanged topology;" in rendered_hard
    assert "hard_pool" in rendered_hard
    assert expected_elites_left in rendered_hard

    # 2. Combat enemy line surfaces prev=[...] capped to last 3 IDs and omits it when empty.
    enemy_with_prev = _fmt_enemy_line(
        {
            "ref": "enemy_0",
            "name": "Soul Nexus",
            "definition_id": "MONSTER.SOUL_NEXUS",
            "hp": 254,
            "max_hp": 254,
            "block": 0,
            "next_move_id": "MAELSTROM_MOVE",
            "recent_moves": ["OLD_MOVE", "SOUL_BURN_MOVE", "DRAIN_LIFE_MOVE", "SOUL_BURN_MOVE"],
            "intents": [{"type": "attack", "damage_per_hit": 7, "hits": 4}],
            "powers": [],
        }
    )
    assert (
        "next_move=MAELSTROM_MOVE prev=[SOUL_BURN_MOVE,DRAIN_LIFE_MOVE,SOUL_BURN_MOVE]"
        in enemy_with_prev
    )
    assert "OLD_MOVE" not in enemy_with_prev

    enemy_no_prev = _fmt_enemy_line(
        {
            "ref": "enemy_0",
            "name": "Soul Nexus",
            "definition_id": "MONSTER.SOUL_NEXUS",
            "hp": 254,
            "max_hp": 254,
            "block": 0,
            "next_move_id": "SOUL_BURN_MOVE",
            "recent_moves": [],
            "intents": [{"type": "attack", "damage_per_hit": 31, "hits": 1}],
            "powers": [],
        }
    )
    assert "prev=" not in enemy_no_prev


def test_factual_combat_constraints_hand_cap_sandpit_and_dampen_ehp() -> None:
    combat = _combat_payload(mechanisms=[])
    st = cast(JsonObj, combat["state"])
    objs = cast(JsonObj, combat["objects"])
    descs = cast(JsonObj, combat["descriptions"])
    st["relics"] = ["rel-fiddle"]
    objs["rel-fiddle"] = {"kind": "relic", "definition_id": "RELIC.FIDDLE", "name": "Fiddle"}
    st["potions"] = ["pot-serum"]
    objs["pot-serum"] = {
        "kind": "potion",
        "definition_id": "POTION.STABLE_SERUM",
        "name": "Stable Serum",
    }
    cast(JsonObj, st["player"])["powers"] = []
    st["enemies"] = [
        {
            "ref": "enemy-magi",
            "name": "Magi Knight",
            "definition_id": "MONSTER.MAGI_KNIGHT",
            "hp": 40,
            "max_hp": 89,
            "block": 9,
            "next_move_id": "DAMPEN_MOVE",
            "intents": [{"type": "debuff"}],
            "powers": [{"definition_id": "POWER.SANDPIT_POWER", "name": "Sandpit", "amount": 2}],
        }
    ]
    hand_refs: list[str] = []
    for idx in range(6):
        ref = f"c-h-{idx}"
        hand_refs.append(ref)
        did = "CARD.FRANTIC_ESCAPE" if idx == 0 else f"CARD.TEST_{idx}"
        objs[ref] = {
            "kind": "card",
            "definition_id": did,
            "name": "Frantic Escape" if idx == 0 else f"Card{idx}",
            "upgrades": 0,
            "card_type": "status" if idx == 0 else "attack",
            "rarity": "common",
            "cost": {"energy": 1},
            "keywords": [],
        }
        descs[ref] = "Effect."
    draw_refs: list[str] = []
    for idx in range(8):
        dref = "c-draw-esc" if idx == 0 else f"c-draw-{idx}"
        draw_refs.append(dref)
        objs[dref] = {
            "kind": "card",
            "definition_id": "CARD.FRANTIC_ESCAPE" if idx == 0 else f"CARD.DRAW_{idx}",
            "name": "Frantic Escape" if idx == 0 else f"Draw{idx}",
            "upgrades": 0,
            "card_type": "status" if idx == 0 else "attack",
            "rarity": "common",
            "cost": {"energy": 1},
            "keywords": [],
        }
    cast(JsonObj, st["piles"])["hand"] = hand_refs
    cast(JsonObj, st["piles"])["draw"] = draw_refs

    out = _render_reply(combat, {}, tool_name="combat_inspect")
    assert "HAND_CAP(hand=6/10,next_draw=7,retain_max=3)" in out
    assert "DAMPEN_NEXT(enemy-magi,EHP=49)" in out
    assert "SANDPIT=2(FORCE_KILL_AT_0,escapes=1/2)" in out

    # Short draw+discard pile (1 card total) + 6 hand cannot overflow 10.
    cast(JsonObj, st["piles"])["draw"] = ["c-draw-esc"]
    out_short = _render_reply(combat, {}, tool_name="combat_inspect")
    assert "HAND_CAP(" not in out_short


def test_pre_boss_hp_math_emits_only_on_final_act_optional_pre_boss_elite() -> None:
    payload = _base_run_payload(position="map:11:2", floor=45, screen="map")
    st = cast(JsonObj, payload["state"])
    cast(JsonObj, st["progress"])["act"] = 3
    cast(JsonObj, st["progress"])["acts"] = 3
    cast(JsonObj, st["player"])["hp"] = 62
    cast(JsonObj, st["player"])["max_hp"] = 75
    payload["map"] = {
        "bosses": [{"name": "Aeonglass", "definition_id": "ENCOUNTER.AEONGLASS_BOSS"}],
        "elite_pool": [],
        "legal_destinations": ["map:12:1", "map:12:3"],
        "nodes": [
            {"position": "map:12:1", "room_type": "elite", "children": ["map:13:2"]},
            {"position": "map:12:3", "room_type": "monster", "children": ["map:13:2"]},
            {"position": "map:13:2", "room_type": "restsite", "children": ["map:14:2"]},
            {"position": "map:14:2", "room_type": "boss", "children": []},
        ],
    }
    rendered = _render_reply(payload, {}, full=True, tool_name="run_inspect")
    expected_hp_math = (
        "PRE_BOSS_HP_MATH: cur=62/75 rest=+22 (0-dmg_F48=75/75, dmg_above_9_cuts_boss_HP_1for1)"
    )
    assert expected_hp_math in rendered

    # Must NOT emit in Act 2!
    cast(JsonObj, st["progress"])["act"] = 2
    rendered_a2 = _render_reply(payload, {}, full=True, tool_name="run_inspect")
    assert "PRE_BOSS_HP_MATH:" not in rendered_a2


def test_fool_impaled_zero_effect_and_retained_sadness_hand_cap() -> None:
    combat = _combat_payload(mechanisms=[])
    st = cast(JsonObj, combat["state"])
    objs = cast(JsonObj, combat["objects"])
    # Living unhittable enemy & dead enemy with ImpaledPower must both be ignored.
    st["enemies"] = [
        {
            "ref": "enemy-live",
            "name": "Living Foe",
            "definition_id": "MONSTER.TEST_FOE",
            "alive": True,
            "hittable": True,
            "hp": 50,
            "max_hp": 50,
            "block": 0,
            "powers": [],
            "intents": [],
        },
        {
            "ref": "enemy-unhittable",
            "name": "Unhittable Foe",
            "definition_id": "MONSTER.TEST_FOE",
            "alive": True,
            "hittable": False,
            "hp": 50,
            "max_hp": 50,
            "block": 0,
            "powers": [{"definition_id": "POWER.IMPALED_POWER", "name": "Impaled", "amount": 1}],
            "intents": [],
        },
        {
            "ref": "enemy-dead",
            "name": "Dead Foe",
            "definition_id": "MONSTER.TEST_FOE",
            "alive": False,
            "hp": 0,
            "max_hp": 50,
            "block": 0,
            "powers": [{"definition_id": "POWER.IMPALED_POWER", "name": "Impaled", "amount": 1}],
            "intents": [],
        },
    ]
    st["arrow_slots"] = [{"status": "retrieved", "impaled_target_ref": None}]
    # Base draw = 5. With 6 retained cards + 3 normal cards + 2 in draw pile,
    # post-flush draw pool = 2 + 3 = 5, so 6 + 5 = 11 > 10 triggers HAND_CAP!
    hand_cards: list[tuple[str, str, str, str, list[str], bool]] = [
        ("c-nail", "CARD.NAIL", "Nail", "attack", [], False),
        ("c-wrest", "CARD.WREST", "Wrest", "skill", [], False),
        ("c-uproot", "CARD.UPROOT", "Uproot", "skill", [], False),
        ("c-bow", "CARD.BOW_SMACK", "Bow Smack", "attack", [], True),  # temp retain
        ("c-sad-1", "CARD.SADNESS", "Sadness", "status", ["retain", "unplayable"], False),
        ("c-sad-2", "CARD.SADNESS", "Sadness", "status", ["retain", "unplayable"], False),
        (
            "c-sad-hex",
            "CARD.SADNESS",
            "Sadness",
            "status",
            ["retain", "unplayable", "ethereal"],
            False,
        ),
        ("c-ret-1", "CARD.RECALL", "Recall", "skill", ["retain", "exhaust"], False),
        ("c-ret-2", "CARD.PROTECT", "Protect", "skill", ["retain"], False),
        ("c-ret-3", "CARD.PERSEVERANCE", "Perseverance", "skill", ["retain"], False),
    ]
    hand_refs: list[str] = []
    for cref, did, cname, ctype, kws, temp_ret in hand_cards:
        hand_refs.append(cref)
        card_obj: JsonObj = {
            "kind": "card",
            "definition_id": did,
            "name": cname,
            "upgrades": 0,
            "card_type": ctype,
            "rarity": "uncommon",
            "cost": {"energy": 1},
            "keywords": kws,
        }
        if temp_ret:
            card_obj["should_retain_this_turn"] = True
        objs[cref] = card_obj
    draw_refs = ["c-draw-0", "c-draw-1"]
    for dref in draw_refs:
        objs[dref] = {
            "kind": "card",
            "definition_id": "CARD.STRIKE_FOOL",
            "name": "Strike",
            "upgrades": 0,
            "card_type": "attack",
            "rarity": "basic",
            "cost": {"energy": 1},
            "keywords": [],
        }
    cast(JsonObj, st["piles"])["hand"] = hand_refs
    cast(JsonObj, st["piles"])["draw"] = draw_refs

    out = _render_reply(combat, {}, full=True, tool_name="combat_inspect")
    nail_line = next(line for line in out.splitlines() if "c-nail |" in line)
    wrest_line = next(line for line in out.splitlines() if "c-wrest |" in line)
    uproot_line = next(line for line in out.splitlines() if "c-uproot |" in line)
    recall_line = next(line for line in out.splitlines() if "c-ret-1 |" in line)
    bow_line = next(line for line in out.splitlines() if "c-bow |" in line)
    assert "[NO_IMPALED_ARROW: 0_EFFECT]" in nail_line
    assert "[NO_IMPALED_ARROW: 0_EFFECT]" in wrest_line
    assert "[NO_IMPALED_ARROW: 0_EFFECT]" in uproot_line
    assert "[NO_IMPALED_ARROW: 0_EFFECT]" in recall_line
    assert "[NO_IMPALED_ARROW: 0_EFFECT]" not in bow_line
    # 6 retained (2 non-ethereal Sadness + 3 Retain + 1 temp-retain Bow) + 5 post-flush draw = 11
    assert "HAND_CAP(retained=6/10,next_draw=5,free_slots=4)" in out
    # Hexed Ethereal Sadness is excluded, so SADNESS=2 (not 3).
    assert "SADNESS=2(RETAIN_UNPLAYABLE)" in out

    # Once arrow_slots impales the hittable living enemy, [NO_IMPALED_ARROW: 0_EFFECT] disappears.
    st["arrow_slots"] = [{"status": "away", "impaled_target_ref": "enemy-live"}]
    out_imp = _render_reply(combat, {}, full=True, tool_name="combat_inspect")
    assert "[NO_IMPALED_ARROW: 0_EFFECT]" not in out_imp


def test_boss_redline_constraints_and_neow_guidance_priority_under_overflow() -> None:
    # 1. Queen + Amalgam alive, Test Subject Painful Stabs attacking, Iteration vs Withering.
    combat = _combat_payload(mechanisms=[])
    st = cast(JsonObj, combat["state"])
    objs = cast(JsonObj, combat["objects"])
    st["enemies"] = [
        {
            "ref": "e-queen",
            "name": "Queen",
            "definition_id": "MONSTER.QUEEN",
            "alive": True,
            "hp": 226,
            "max_hp": 419,
            "block": 0,
            "powers": [],
            "intents": [{"type": "attack", "damage_per_hit": 16, "hits": 3}],
        },
        {
            "ref": "e-amalgam",
            "name": "Torch Head Amalgam",
            "definition_id": "MONSTER.TORCH_HEAD_AMALGAM",
            "alive": True,
            "hp": 18,
            "max_hp": 199,
            "block": 10,
            "powers": [],
            "intents": [{"type": "attack", "damage_per_hit": 20, "hits": 1}],
        },
        {
            "ref": "e-ts",
            "name": "Test Subject",
            "definition_id": "MONSTER.TEST_SUBJECT",
            "alive": True,
            "hp": 212,
            "max_hp": 212,
            "block": 0,
            "powers": [
                {
                    "definition_id": "POWER.PAINFUL_STABS_POWER",
                    "name": "Painful Stabs",
                    "amount": 1,
                },
                {
                    "definition_id": "POWER.WITHERING_PRESENCE_POWER",
                    "name": "Withering",
                    "amount": 6,
                    "display_amount": 4,
                },
            ],
            "intents": [{"type": "attack", "damage_per_hit": 11, "hits": 3}],
        },
    ]
    objs["c-iter"] = {
        "kind": "card",
        "definition_id": "CARD.ITERATION",
        "name": "Iteration",
        "upgrades": 1,
        "card_type": "power",
        "rarity": "uncommon",
        "cost": {"energy": 1},
        "keywords": [],
    }
    cast(JsonObj, st["piles"])["hand"] = ["c-iter"]
    out = _render_reply(combat, {}, full=True, tool_name="combat_inspect")
    assert "AMALGAM_ALIVE(queen_hp=226/419,amalgam_ehp=28,amalgam_death_enrages_queen)" in out
    assert "PAINFUL_STABS(unblocked_hit_adds_WOUND)" in out
    iter_line = next(line for line in out.splitlines() if "c-iter |" in line)
    assert "[STATUS_DRAW_TRIGGER: CARD.WITHER]" in iter_line

    # 2. Real HTTP guidance shape (id/name/body only, NO subjects field):
    # active-screen EVENT.NEOW must outrank guides/character/* under max_bytes overflow.
    run_payload = _base_run_payload(position="map:0:0", floor=1, screen="event")
    rst = cast(JsonObj, run_payload["state"])
    rst["event"] = {"definition_id": "EVENT.NEOW", "name": "Neow"}
    run_payload["guidance"] = [
        {
            "id": "guides/character/fool",
            "name": "Fool",
            "body": "`CHARACTER.FOOL`: " + ("X" * 2800),
        },
        {
            "id": "guides/ancient/neow",
            "name": "Neow",
            "body": "`EVENT.NEOW`: Pick RELIC.STONE_HUMIDIFIER over RELIC.SILVER_CRUCIBLE.",
        },
    ]
    cache: JsonObj = {}
    out_s02 = _render_reply(
        run_payload,
        cache,
        segment_start=True,
        max_bytes=2600,
        tool_name="run_inspect",
    )
    assert "[guides/ancient/neow]" in out_s02
    assert "[guides/character/fool]" not in out_s02
    assert "OVERFLOW: deferred" in out_s02
    # Next step (map) automatically delivers deferred guides/character/fool in full.
    map_payload = _base_run_payload(position="map:0:0", floor=1, screen="map")
    map_payload["guidance"] = [run_payload["guidance"][0]]
    out_s04 = _render_reply(map_payload, cache, max_bytes=9400, tool_name="run_inspect")
    assert "[guides/character/fool]" in out_s04

    # 3. Map branch with >=6 hops and no mid-act rest gets NO_MID_REST_TO_BOSS tag.
    nodes: list[JsonObj] = []
    for row in range(1, 9):
        rtype = "restsite" if row == 8 else "monster"
        children = [f"map:{row + 1}:0"] if row < 8 else ["map:9:0"]
        nodes.append({"position": f"map:{row}:0", "room_type": rtype, "children": children})
    nodes.append({"position": "map:9:0", "room_type": "boss", "children": []})
    map_payload["map"] = {
        "bosses": [{"name": "Queen", "definition_id": "ENCOUNTER.QUEEN_BOSS"}],
        "elite_pool": [],
        "legal_destinations": ["map:1:0"],
        "nodes": nodes,
    }
    out_map = _render_reply(map_payload, {}, full=True, tool_name="run_inspect")
    assert "next_rest=7 (pre_boss_only)" in out_map
