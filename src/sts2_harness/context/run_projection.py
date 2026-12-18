"""Native facts become complete sections and once-delivered stable definitions."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from pydantic import MISSING, JsonValue, TypeAdapter

from sts2_harness.card_projection import DEFAULT_FALSE_CARD_FLAGS, card_rules, upgrade_changes
from sts2_harness.client import models as native
from sts2_harness.context.map_projection import (
    MapUnavailable,
    is_post_boss,
    planned_route,
    project_map,
    reachable_room_summary,
    upcoming_act_bosses,
    upcoming_act_elites,
)
from sts2_harness.context.models import FinishedState, RunFinishedState, VisibleObservation
from sts2_harness.context.run_models import RunObservation
from sts2_harness.fights import Fight, FightEncounter
from sts2_harness.note_values import NotesView
from sts2_harness.route_plan import RoutePlan

_JSON_OBJECT = TypeAdapter(dict[str, JsonValue])


_OPTIONAL_ZERO_END_TURN_FIELDS = (
    "hand_self_damage",
    "other_self_damage",
    "osty_hp_loss",
    "retained_block",
    "next_turn_start_self_damage",
)


def _project_end_turn_preview(preview: native.EndTurnPreview) -> dict[str, JsonValue]:
    row = _json(preview)
    for field_name in _OPTIONAL_ZERO_END_TURN_FIELDS:
        if row.get(field_name) == 0:
            row.pop(field_name, None)
    return row


def _project_orbs(orbs: native.Orbs) -> dict[str, JsonValue]:
    row = _json(orbs)
    filled = len(orbs.slots)
    row["filled"] = filled
    if orbs.capacity is not None:
        empty = max(0, orbs.capacity - filled)
        row["empty"] = empty
        if 0 < orbs.capacity == filled:
            row["next_channel_evicts"] = _json(orbs.slots[0])
            row["slot_reduction_removes"] = _json(orbs.slots[-1])
    totals: dict[str, tuple[str, int, int]] = {}
    for orb in orbs.slots:
        if orb.definition_id is MISSING:
            continue
        passive = orb.passive
        if isinstance(passive, bool):
            continue
        if isinstance(passive, float):
            if not passive.is_integer():
                continue
            passive = int(passive)
        if not isinstance(passive, int):
            continue
        previous = totals.get(orb.definition_id)
        if previous is None:
            totals[orb.definition_id] = (orb.name, 1, passive)
        else:
            totals[orb.definition_id] = (previous[0], previous[1] + 1, previous[2] + passive)
    if totals:
        row["passive_totals"] = [
            {
                "definition_id": definition_id,
                "name": name,
                "count": count,
                "passive_sum": passive_sum,
            }
            for definition_id, (name, count, passive_sum) in totals.items()
        ]
    return row


def _json(value: native.WireModel) -> dict[str, JsonValue]:
    return _JSON_OBJECT.validate_json(value.to_json())


def _project_enemy(
    enemy: native.Enemy, catalog: dict[str, tuple[native.GeneratedCard, ...]]
) -> dict[str, JsonValue]:
    row = _json(enemy)
    previews = catalog.get(enemy.ref, ())
    if not previews:
        return row

    # A hover tip may describe a related card (e.g. Hang) without generating it.
    # Withering Presence previews the card it would generate now, even at upgrades=0.
    matches = [
        item
        for item in previews
        if item.source.definition_id == "POWER.WITHERING_PRESENCE_POWER"
        and item.card.definition_id == "CARD.WITHER"
    ]
    if len(matches) != 1 or not matches[0].card.text:
        return row

    preview = matches[0]
    powers = row["powers"]
    assert isinstance(powers, list)
    holders = [
        power
        for power in powers
        if isinstance(power, dict) and power["definition_id"] == preview.source.definition_id
    ]
    if len(holders) != 1:
        return row

    card = card_rules(preview.card, preview.card.text)
    _add_card_details(card, _json(preview.card))
    holders[0]["current_generated"] = [card]
    catalog[enemy.ref] = tuple(item for item in previews if item is not preview)
    return row


def _add_card_details(row: dict[str, JsonValue], raw: dict[str, JsonValue]) -> None:
    for field_name in (
        "local_keywords",
        "cost_without_global_effects",
        *DEFAULT_FALSE_CARD_FLAGS,
        "enchantment",
        "affliction",
    ):
        value = raw.get(field_name)
        if field_name == "local_keywords" and value == raw.get("keywords"):
            continue
        if field_name == "cost_without_global_effects" and value == raw.get("cost"):
            continue
        if value is not None and value is not False and value != []:
            row[field_name] = value


def _slim(
    value: JsonValue,
    definitions: dict[str, dict[str, JsonValue]] | None = None,
    inherited: JsonValue = None,
) -> JsonValue:
    if isinstance(value, list):
        return [_slim(child, definitions) for child in value]
    if not isinstance(value, dict):
        return value
    identity = value.get("id")
    if definitions is not None and isinstance(identity, str):
        inherited = definitions.get(identity)
    known = inherited if isinstance(inherited, dict) else {}
    result: dict[str, JsonValue] = {}
    for name, child in value.items():
        if name in ("card_pool", "is_removable", "is_upgradable", "hp_display"):
            continue
        if name == "stars" and child == "none":
            continue
        if name == "display_amount" and child == value.get("amount"):
            continue
        if name == "enabled" and child is True:
            continue
        if name in ("is_used_up", "is_melted") and child is False:
            continue
        if name == "status" and child == native.RelicStatus.NORMAL:
            continue
        if name == "stack_count" and child == 1:
            continue
        previous = {**known, **value} if name == "upgrade" else known.get(name)
        compact = _slim(child, definitions, previous)
        if (
            name != "elites_fought"
            and (compact is None or compact == [] or compact == {})
            and (previous is None or previous == [] or previous == {})
        ):
            continue
        result[name] = compact
    return result


def generated_key(value: dict[str, JsonValue]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def mechanism_key(value: dict[str, JsonValue]) -> tuple[str, str, str | None, str | None]:
    kind, name, text = value.get("kind"), value.get("name"), value.get("text")
    definition_id = value.get("definition_id")
    completeness = value.get("completeness")
    assert isinstance(kind, str) and isinstance(name, str)
    assert text is None or isinstance(text, str)
    assert completeness is None or isinstance(completeness, str)
    identity = definition_id if isinstance(definition_id, str) else name
    return kind, identity, text, completeness


def _duplicates_definition(
    mechanism: native.MechanismView,
    definitions: dict[str, dict[str, JsonValue]],
    referenced: set[str],
) -> bool:
    if (
        mechanism.kind not in (native.MechanismKind.RELIC, native.MechanismKind.POTION)
        or mechanism.definition_id is None
        or mechanism.text is None
        or mechanism.definition_id not in referenced
        or mechanism.completeness is not MISSING
    ):
        return False
    definition = definitions.get(mechanism.definition_id)
    if definition is None:
        return False
    return (
        definition.get("type") == mechanism.kind
        and definition.get("name") == mechanism.name
        and definition.get("text") == mechanism.text
    )


def _preview_includes(card: native.CardEntry) -> dict[str, JsonValue]:
    includes: dict[str, JsonValue] = {}
    damage: list[JsonValue] = []
    enchantment = card.enchantment_preview
    if enchantment is not MISSING and card.enchantment is not None:
        source = card.enchantment.definition_id
        if enchantment.extra_card_text:
            includes["extra_card_text"] = source
        if enchantment.damage:
            damage.append(source)
    effects = card.global_preview
    if effects is not MISSING:
        if effects.damage is not MISSING:
            damage.append(effects.damage)
        if effects.damage_hp is not MISSING:
            hp = effects.damage_hp
            damage.append({"id": hp.definition_id, hp.stat.value: hp.value})
        if effects.poison_power is not MISSING:
            includes["PoisonPower"] = [effects.poison_power]
    if damage:
        includes["Damage"] = damage
    return includes


def _key(obj: native.ObjectEntry) -> str | None:
    if obj.definition_id is MISSING:
        return None
    if isinstance(obj, native.CardEntry) and obj.upgrades:
        return f"{obj.definition_id}+{obj.upgrades}"
    return obj.definition_id


def definition_references(value: JsonValue) -> set[str]:
    references: set[str] = set()
    if isinstance(value, list):
        for child in value:
            references.update(definition_references(child))
        return references
    if not isinstance(value, dict):
        return references
    identity = value.get("id")
    if isinstance(identity, str) and "name" in value:
        references.add(identity)
    for name, child in value.items():
        if name not in ("defs", "generated", "current_generated", "deck_upgrades"):
            references.update(definition_references(child))
    return references


@dataclass
class RunDelivery:
    role: native.DecisionOwner = native.DecisionOwner.RUN
    focused_deck: bool = False
    route_plan: RoutePlan | None = None
    definitions: dict[str, dict[str, JsonValue]] = field(
        default_factory=lambda: dict[str, dict[str, JsonValue]]()
    )
    delivered_defs: set[str] = field(default_factory=lambda: set[str]())
    sections: dict[str, JsonValue] = field(default_factory=lambda: dict[str, JsonValue]())
    force_reemit_action_surface: bool = False

    generated_entries: list[JsonValue] = field(default_factory=lambda: list[JsonValue]())
    delivered_generated: set[str] = field(default_factory=lambda: set[str]())

    deck_upgrade_entries: list[JsonValue] = field(default_factory=lambda: list[JsonValue]())
    delivered_deck_upgrades: set[str] = field(default_factory=lambda: set[str]())

    mechanisms: list[JsonValue] = field(default_factory=lambda: list[JsonValue]())
    delivered_mechanisms: set[tuple[str, str, str | None, str | None]] = field(
        default_factory=lambda: set[tuple[str, str, str | None, str | None]]()
    )
    inline_card_ids: set[str] = field(default_factory=lambda: set[str]())

    deck_stats: dict[str, JsonValue] | None = None
    fights: tuple[Fight, ...] = ()
    elites_fought: tuple[FightEncounter, ...] | None = None
    deck_use: dict[str, int] = field(default_factory=lambda: dict[str, int]())

    notes: NotesView | None = None

    def snapshot(self) -> dict[str, JsonValue]:
        needed = definition_references(self.sections)
        definitions: list[JsonValue] = [
            value for key, value in self.definitions.items() if key in needed
        ]
        return {
            "baseline": True,
            "defs": [_slim(value) for value in definitions],
            **self.sections,
            **({"generated": self.generated_entries} if self.generated_entries else {}),
            **({"deck_upgrades": self.deck_upgrade_entries} if self.deck_upgrade_entries else {}),
            **({"mechanisms": self.mechanisms} if self.mechanisms else {}),
        }

    def invalidate_action_surface(self) -> None:
        self.force_reemit_action_surface = True

    def project(
        self, observation: VisibleObservation, source: native.Observation
    ) -> RunObservation:
        state = observation.state
        referenced: set[str] = set()

        def identity(ref: str) -> dict[str, JsonValue]:
            row: dict[str, JsonValue] = {"ref": ref}
            obj = observation.objects.get(ref)
            if obj is not None:
                row["name"] = obj.name
                if (key := _key(obj)) is not None:
                    row["id"] = key
                    if isinstance(obj, native.CardEntry) and self.role is native.DecisionOwner.RUN:
                        self.inline_card_ids.add(key)
                        return row
                    referenced.add(key)
                    definition = (
                        card_rules(obj, observation.descriptions.get(ref))
                        if isinstance(obj, native.CardEntry)
                        else {
                            "id": key,
                            "name": obj.name,
                            "type": (
                                native.ObjectKind.RELIC
                                if isinstance(obj, native.OptionEntry) and key.startswith("RELIC.")
                                else obj.kind
                            ),
                            "text": observation.descriptions.get(ref),
                        }
                    )
                    self.definitions.setdefault(key, definition)
                return row
            if ref == "player":
                key = state.player.definition_id
                referenced.add(key)
                self.definitions.setdefault(key, {"id": key, "name": state.player.name})
                return {**row, "name": state.player.name, "id": key}
            if isinstance(state, native.CombatState):
                actors = (
                    *state.enemies,
                    *state.inactive_enemies,
                    *(state.allies if state.allies is not MISSING else ()),
                )
                for actor in actors:
                    if actor.ref == ref:
                        row["name"] = actor.name
                        if actor.definition_id is not MISSING:
                            key = actor.definition_id
                            row["id"] = key
                            referenced.add(key)
                            self.definitions.setdefault(key, {"id": key, "name": actor.name})
                        return row
            return row

        def object_row(
            ref: str,
            *,
            actionable: bool = True,
            text: bool = False,
            candidate: bool = False,
            show_cost: bool = False,
            in_hand: bool = False,
        ) -> dict[str, JsonValue]:
            obj = observation.objects.get(ref)
            row = identity(ref)
            if not actionable:
                row.pop("ref", None)
            if obj is None:
                return row
            key = _key(obj)
            if key is not None:
                row["id"] = key
                referenced.add(key)
            row["name"] = obj.name
            raw = _json(obj)
            if not isinstance(obj, native.CardEntry):
                row.update(
                    {k: v for k, v in raw.items() if k not in ("definition_id", "kind", "members")}
                )
                if isinstance(obj, native.BundleEntry):
                    row["members"] = [object_row(member, text=text) for member in obj.members]
                current_text = observation.descriptions.get(ref)
                if isinstance(obj, native.EventEntry):
                    if current_text is not None:
                        row["text"] = current_text
                    return row
                known_text = self.definitions.get(key or "", {}).get("text")
                if current_text != known_text:
                    row["text"] = current_text
                if key is not None and key not in self.definitions:
                    self.definitions[key] = {
                        "id": key,
                        "name": obj.name,
                        "type": obj.kind,
                        "text": observation.descriptions.get(ref),
                    }
                return row
            definition = card_rules(obj, observation.descriptions.get(ref))
            if key is not None and self.role is native.DecisionOwner.COMBAT:
                self.definitions.setdefault(key, definition)
                known = self.definitions[key]
            else:
                known = definition
            if text:
                row.update(definition)
                if candidate and obj.rarity is not None:
                    row["rarity"] = obj.rarity
                if obj.definition_id in self.deck_use and not actionable:
                    row["use"] = {"observed_plays": self.deck_use[obj.definition_id]}
            else:
                for field_name, value in definition.items():
                    if field_name not in ("id", "name") and known.get(field_name) != value:
                        row[field_name] = value
            # Current cost and playability can change without changing the definition.
            if actionable:
                if text or show_cost or known.get("cost") != _json(obj.cost):
                    row["cost"] = _json(obj.cost)
            if obj.playable is not MISSING and actionable:
                row["playable"] = obj.playable
            if obj.needs_target is True and actionable:
                row["needs_target"] = True
            if obj.blocked_by_no_retrieved_arrow is True and actionable:
                row["blocked_by_no_retrieved_arrow"] = True
            _add_card_details(row, raw)
            modifier_text = observation.modifier_descriptions.get(ref)
            if modifier_text is not None:
                row["modifier_text"] = _json(modifier_text)
            if in_hand and (includes := _preview_includes(obj)):
                row["preview_includes"] = includes
            if ref in observation.upgrades and actionable:
                row["upgrade"] = upgrade_changes(
                    obj, observation.descriptions.get(ref), observation.upgrades[ref]
                )
            if actionable and obj.previews is not MISSING:
                row["previews"] = [
                    {"target": identity(preview.target), "text": preview.text}
                    for preview in obj.previews
                    if preview.text != observation.descriptions.get(ref)
                ]
            return row

        def counts(
            refs: tuple[str, ...], *, text: bool = False, include_refs: bool = False
        ) -> list[JsonValue]:
            groups: dict[str, dict[str, JsonValue]] = {}
            group_refs: dict[str, list[str]] = {}
            for ref in refs:
                row = object_row(ref, actionable=False, text=text)
                key = json.dumps(row, ensure_ascii=False, sort_keys=True)
                if key not in groups:
                    groups[key] = {**row, "n": 0}
                    group_refs[key] = []
                count = groups[key]["n"]
                assert isinstance(count, int)
                groups[key]["n"] = count + 1
                if include_refs:
                    group_refs[key].append(ref)
            result: list[JsonValue] = []
            for key in sorted(groups):
                entry: dict[str, JsonValue] = groups[key]
                if include_refs:
                    sorted_refs: list[JsonValue] = list(sorted(group_refs[key]))
                    entry = {**entry, "refs": sorted_refs}
                result.append(entry)
            return result

        sections: dict[str, JsonValue] = {
            "location": _json(source.location),
            "progress": _json(state.progress),
            "player": _json(state.player),
            "relics": [object_row(ref, actionable=False) for ref in state.relics],
            "potions": [object_row(ref) for ref in state.potions],
        }
        if isinstance(state, native.RunState):
            sections["card_rarity_offset"] = state.card_rarity_offset
        if self.role is native.DecisionOwner.RUN and self.notes is not None:
            sections["notes"] = _json(self.notes)
        if self.role is native.DecisionOwner.RUN:
            sections["deck"] = counts(state.deck, text=True)
        if self.role is native.DecisionOwner.RUN and self.deck_stats is not None:
            sections["deck_stats"] = self.deck_stats
        if self.role is native.DecisionOwner.RUN and self.fights:
            sections["fights"] = [_json(fight) for fight in self.fights]
        post_boss = isinstance(state, native.RunState) and is_post_boss(state.progress, source.map)
        if (
            self.role is native.DecisionOwner.RUN
            and not self.focused_deck
            and source.map is not MISSING
            and not post_boss
        ):
            try:
                projected = _json(
                    project_map(
                        source.map,
                        state.progress,
                        self.route_plan,
                        allow_unknown_event_pool=(
                            isinstance(state, native.RunState)
                            and state.screen is native.RunScreen.MAP
                        ),
                    )
                )
                if self.elites_fought is not None:
                    projected["elites_fought"] = [_json(elite) for elite in self.elites_fought]
                sections["map_stretches"] = projected.pop("stretches")
                sections["map"] = projected
            except MapUnavailable:
                sections["map"] = None
                sections["map_stretches"] = None
        if self.role is native.DecisionOwner.COMBAT or self.focused_deck:
            if source.map is not MISSING:
                try:
                    route = planned_route(source.map, state.progress, self.route_plan)
                except MapUnavailable:
                    route = MISSING
                if route is not MISSING:
                    progress = sections["progress"]
                    assert isinstance(progress, dict)
                    progress["route"] = list(route)
            if self.focused_deck and isinstance(state, native.RunState):
                progress = sections["progress"]
                assert isinstance(progress, dict)
                upcoming = upcoming_act_bosses(source.map, state.progress)
                if upcoming:
                    progress["boss"] = [_json(boss) for boss in upcoming]
                elites = upcoming_act_elites(source.map, state.progress, self.route_plan)
                if elites:
                    progress["elite_pool"] = [_json(elite) for elite in elites]
                    if self.elites_fought is not None:
                        progress["elites_fought"] = [_json(elite) for elite in self.elites_fought]
                if "route" not in progress and source.map is not MISSING and not post_boss:
                    try:
                        reachable = reachable_room_summary(source.map, state.progress)
                    except MapUnavailable:
                        reachable = MISSING
                    if reachable is not MISSING:
                        progress["reachable_ahead"] = _json(reachable)
        if self.role is native.DecisionOwner.COMBAT:
            player = sections["player"]
            assert isinstance(player, dict)
            for name in ("gold", "potion_slot_count", "base_orb_slots", "base_draw"):
                player.pop(name, None)
        catalog = dict(observation.generated)
        if self.role is native.DecisionOwner.COMBAT and isinstance(state, native.CombatState):
            if bosses := upcoming_act_bosses(source.map, state.progress):
                progress = sections["progress"]
                assert isinstance(progress, dict)
                progress["boss"] = [_json(boss) for boss in bosses]
            sections.update(
                turn=state.turn,
                hand=[object_row(ref, text=True, in_hand=True) for ref in state.piles.hand],
                enemies=[_project_enemy(enemy, catalog) for enemy in state.enemies],
                inactive_enemies=[_json(enemy) for enemy in state.inactive_enemies],
            )
            for name in ("draw", "discard", "exhaust", "other"):
                sections[name] = counts(
                    getattr(state.piles, name),
                    include_refs=name in ("draw", "discard", "exhaust"),
                )
            if 0 < len(state.piles.draw) <= 12:
                type_counts: dict[str, int] = {}
                for ref in state.piles.draw:
                    entry = observation.objects.get(ref)
                    card_type = (
                        entry.card_type
                        if isinstance(entry, native.CardEntry)
                        and isinstance(entry.card_type, str)
                        and entry.card_type
                        else "unknown"
                    )
                    type_counts[card_type] = type_counts.get(card_type, 0) + 1
                draw_summary: dict[str, JsonValue] = {
                    "count": len(state.piles.draw),
                    "types": {k: type_counts[k] for k in sorted(type_counts)},
                }
                if (
                    isinstance(state.player.base_draw, int)
                    and state.player.base_draw > 0
                    and len(state.piles.draw) < state.player.base_draw
                    and len(state.piles.discard) > 0
                ):
                    draw_summary["below_base_draw"] = True
                sections["draw_summary"] = draw_summary
            if state.allies is not MISSING:
                sections["allies"] = [_json(ally) for ally in state.allies]
            if state.orbs is not MISSING:
                sections["orbs"] = _project_orbs(state.orbs)
            if state.arrow_slots is not MISSING:
                sections["arrow_slots"] = [_json(slot) for slot in state.arrow_slots]
            if state.melodies is not MISSING:
                sections["melodies"] = list(state.melodies)
            if state.turn_activity is not MISSING:
                sections["turn_activity"] = _json(state.turn_activity)
            if state.end_turn_preview is not MISSING:
                sections["end_turn_preview"] = _project_end_turn_preview(state.end_turn_preview)
            active_relics: list[JsonValue] = []
            for ref in state.relics:
                entry = observation.objects.get(ref)
                if (
                    isinstance(entry, native.RelicEntry)
                    and entry.status is native.RelicStatus.ACTIVE
                    and entry.is_melted is not True
                ):
                    row = object_row(ref, actionable=False)
                    row.pop("status", None)
                    active_relics.append(row)
            sections["active_relics"] = active_relics
        if isinstance(state, (native.TerminalState, FinishedState, RunFinishedState)):
            sections["result"] = state.result
            if state.last_observed_turn is not MISSING:
                sections["last_observed_turn"] = state.last_observed_turn
            if (
                isinstance(state, (native.TerminalState, FinishedState))
                and state.enemies is not MISSING
            ):
                sections["enemies"] = [_json(enemy) for enemy in state.enemies]
        if isinstance(observation.dominion, native.DominionRule):
            sections["dominion"] = _json(observation.dominion)
        if state.phase is native.Phase.COMBAT and source.encounter is not MISSING:
            sections["encounter"] = _json(source.encounter)
        same_node = self.sections.get("location") == _json(source.location)
        if same_node and state.phase is native.Phase.COMBAT:
            for name in ("encounter", "orbs"):
                if name not in sections and name in self.sections:
                    sections[name] = self.sections[name]
        choice: dict[str, JsonValue] = {
            "phase": state.phase,
            "screen": state.screen,
            "control": state.control,
            "actions": [],
            "selection": None,
        }
        if source.location.owner is self.role and isinstance(
            state, (native.RunState, native.CombatState)
        ):
            actions: list[JsonValue] = []
            for action in state.actions:
                if (
                    state.screen is native.RunScreen.MAP
                    and action.destination is not MISSING
                    and not action.enabled
                    and action.reason is MISSING
                ):
                    continue
                row = _json(action)
                if action.subject is not MISSING:
                    obj = observation.objects.get(action.subject)
                    if isinstance(obj, native.CardEntry):
                        row["subject"] = identity(action.subject)
                    else:
                        subject_row = object_row(action.subject)
                        if isinstance(obj, native.OptionEntry):
                            subject_row.pop("ref", None)
                            if (
                                isinstance(state, native.RunState)
                                and state.screen is native.RunScreen.REST
                                and isinstance(obj.heal_amount, int)
                            ):
                                post_heal_hp = min(
                                    state.player.max_hp, state.player.hp + obj.heal_amount
                                )
                                heal_wasted = max(
                                    0, obj.heal_amount - max(0, post_heal_hp - state.player.hp)
                                )
                                subject_row["post_heal_hp"] = post_heal_hp
                                if heal_wasted > 0:
                                    subject_row["heal_wasted"] = heal_wasted
                        row["subject"] = subject_row
                if action.targets is not MISSING:
                    row["targets"] = [identity(ref) for ref in action.targets]
                actions.append(row)
            choice["actions"] = actions
            if state.selection is not None:
                selection = _json(state.selection)
                selection.pop("offer_ref", None)
                selection["candidates"] = [
                    identity(ref)
                    if isinstance(state, native.CombatState) and ref in state.piles.hand
                    else object_row(
                        ref,
                        text=self.role is native.DecisionOwner.RUN,
                        candidate=state.screen in (native.RunScreen.REWARDS, native.RunScreen.SHOP),
                        show_cost=isinstance(state, native.CombatState),
                    )
                    for ref in state.selection.candidates
                ]
                selection["selected"] = list(state.selection.selected)
                choice["selection"] = selection
            if isinstance(state, native.RunState):
                offers: list[JsonValue] = []
                for offer in state.offers:
                    row = _json(offer)
                    row.pop("parent_offer_ref", None)
                    row["candidates"] = [
                        object_row(
                            ref,
                            text=True,
                            candidate=state.screen
                            in (native.RunScreen.REWARDS, native.RunScreen.SHOP),
                        )
                        for ref in offer.contents
                    ]
                    row.pop("contents")
                    offer_entry = observation.objects.get(offer.ref)
                    if offer_entry is not None:
                        row["name"] = offer_entry.name
                    offers.append(row)
                choice["offers"] = offers
                if state.screen is native.RunScreen.SHOP and not self.focused_deck:
                    service_prices = [
                        offer.price
                        for offer in state.offers
                        if offer.kind is native.OfferKind.SERVICE
                        and offer.stocked is True
                        and isinstance(offer.price, int)
                    ]
                    if service_prices:
                        remove_price = min(service_prices)
                        choice["shop_budget"] = {
                            "gold": state.player.gold,
                            "remove_price": remove_price,
                            "gold_after_remove": state.player.gold - remove_price,
                        }
                choice["event"] = (
                    {**_json(state.event), **object_row(state.event.ref)}
                    if state.event is not None
                    else None
                )
        sections["choice"] = choice

        def canonical_source(ref: str) -> dict[str, JsonValue]:
            obj = observation.objects.get(ref)
            if obj is not None:
                key = _key(obj)
                return {"id": key, "name": obj.name} if key is not None else {"name": obj.name}
            if ref == "player":
                return {"id": state.player.definition_id, "name": state.player.name}
            if isinstance(state, native.CombatState):
                actors = (
                    *state.enemies,
                    *state.inactive_enemies,
                    *(state.allies if state.allies is not MISSING else ()),
                )
                for actor in actors:
                    if actor.ref == ref:
                        return (
                            {"id": actor.definition_id, "name": actor.name}
                            if actor.definition_id is not MISSING
                            else {"name": actor.name}
                        )
            return {"name": ref}

        generated: dict[str, dict[str, JsonValue]] = {}
        for ref, cards in catalog.items():
            if not cards:
                continue
            raw_entry: dict[str, JsonValue] = {
                "source": canonical_source(ref),
                "previews": [
                    {k: v for k, v in _json(card).items() if k != "rarity"} for card in cards
                ],
            }
            slimmed = _slim(raw_entry)
            assert isinstance(slimmed, dict)
            generated.setdefault(generated_key(slimmed), slimmed)
        self.generated_entries = list(generated.values())
        generated_additions: list[JsonValue] = [
            body for key, body in generated.items() if key not in self.delivered_generated
        ]
        self.delivered_generated.update(generated)
        deck_upgrades: dict[str, dict[str, JsonValue]] = {}
        if (
            self.role is native.DecisionOwner.RUN
            and not self.focused_deck
            and isinstance(state, native.RunState)
            and state.screen in (native.RunScreen.REST, native.RunScreen.EVENT)
        ):
            for ref in state.deck:
                preview = observation.upgrades.get(ref)
                obj = observation.objects.get(ref)
                if (
                    preview is None
                    or preview.status is native.UpgradeStatus.NOT_UPGRADABLE
                    or not isinstance(obj, native.CardEntry)
                ):
                    continue
                card_key = _key(obj)
                raw_upgrade: dict[str, JsonValue] = {
                    **({"id": card_key} if card_key is not None else {}),
                    "name": obj.name,
                    "upgrade": upgrade_changes(obj, observation.descriptions.get(ref), preview),
                }
                slim_upgrade = _slim(raw_upgrade)
                assert isinstance(slim_upgrade, dict)
                deck_upgrades.setdefault(generated_key(slim_upgrade), slim_upgrade)
        self.deck_upgrade_entries = list(deck_upgrades.values())
        deck_upgrade_additions: list[JsonValue] = [
            body for key, body in deck_upgrades.items() if key not in self.delivered_deck_upgrades
        ]
        self.delivered_deck_upgrades.update(deck_upgrades)
        current_complete_powers: set[str] = set()
        current_noncomplete_powers: set[str] = set()
        for mechanism in observation.mechanisms:
            if (
                mechanism.kind is native.MechanismKind.OTHER
                and mechanism.definition_id is not None
                and mechanism.definition_id.startswith("POWER.")
            ):
                if mechanism.text is not None and mechanism.completeness in (
                    MISSING,
                    native.MechanismCompleteness.COMPLETE,
                ):
                    current_complete_powers.add(mechanism.definition_id)
                else:
                    current_noncomplete_powers.add(mechanism.definition_id)
        # Only suppress native power hover-tips when the current observation has a Complete
        # rule and no Partial/Unavailable readout for that power ID (order-independent).
        covered_power_ids = current_complete_powers - current_noncomplete_powers
        mechanisms: dict[tuple[str, str, str | None, str | None], dict[str, JsonValue]] = {}
        for mechanism in observation.mechanisms:
            if _duplicates_definition(mechanism, self.definitions, referenced):
                continue
            if (
                mechanism.kind is native.MechanismKind.POWER
                and mechanism.definition_id is not None
                and mechanism.definition_id in covered_power_ids
            ):
                continue
            body: dict[str, JsonValue] = {
                name: value
                for name, value in _json(mechanism).items()
                if name != "owner" and value is not None
            }
            mechanisms.setdefault(mechanism_key(body), body)
        self.mechanisms = list(mechanisms.values())
        mechanism_additions: list[JsonValue] = [
            body for key, body in mechanisms.items() if key not in self.delivered_mechanisms
        ]
        self.delivered_mechanisms.update(mechanisms)
        # Each ordinary section replaces its predecessor, including empty sections.
        sections = {
            name: value
            if name in ("notes", "fights", "map", "map_stretches")
            else _slim(value, self.definitions)
            for name, value in sections.items()
        }
        baseline = not self.sections
        previous_turn = self.sections.get("turn")
        current_turn = sections.get("turn")
        turn_changed = (
            not baseline
            and self.role is native.DecisionOwner.COMBAT
            and isinstance(state, native.CombatState)
            and current_turn is not None
            and current_turn != previous_turn
        )
        previous_choice = self.sections.get("choice")
        previous_screen = (
            previous_choice.get("screen") if isinstance(previous_choice, dict) else None
        )
        changed = {
            name: content
            for name, content in sections.items()
            if baseline or self.sections.get(name, MISSING) != content
        }
        changed.update({name: None for name in self.sections if name not in sections})
        if (
            self.role is native.DecisionOwner.COMBAT
            and isinstance(state, native.CombatState)
            and previous_screen == native.CombatScreen.CARD_SELECTION
            and state.screen is native.CombatScreen.COMBAT
        ):
            # Damage or resource changes can resolve on either side of a selection.
            changed.update(player=sections["player"], enemies=sections["enemies"])
        if (
            not baseline
            and self.role is native.DecisionOwner.RUN
            and isinstance(state, native.RunState)
            and state.screen is native.RunScreen.SHOP
            and previous_screen != native.RunScreen.SHOP
            and "deck_stats" not in changed
            and "deck_stats" in sections
        ):
            changed["deck_stats"] = sections["deck_stats"]
        if (
            turn_changed
            and "active_relics" not in changed
            and isinstance(sections.get("active_relics"), list)
            and sections["active_relics"]
        ):
            changed["active_relics"] = sections["active_relics"]
        if self.force_reemit_action_surface:
            for key in ("choice", "hand"):
                if key in sections and key not in changed:
                    changed[key] = sections[key]
            self.force_reemit_action_surface = False
        additions: list[JsonValue] = [
            value
            for key, value in self.definitions.items()
            if key in referenced and key not in self.delivered_defs
        ]
        if additions:
            changed["defs"] = [_slim(value) for value in additions]
        if generated_additions:
            changed["generated"] = generated_additions
        if deck_upgrade_additions:
            changed["deck_upgrades"] = deck_upgrade_additions
        if mechanism_additions:
            changed["mechanisms"] = [_slim(value) for value in mechanism_additions]
        if baseline:
            changed["baseline"] = True
        self.delivered_defs.update(referenced)
        self.sections = sections
        return RunObservation.model_validate_json(json.dumps(changed, ensure_ascii=False))
