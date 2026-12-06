"""Cross-process ref translation and canonical state verification for Shadow-Ahead mirroring."""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from pydantic import JsonValue, TypeAdapter

from sts2_harness.client import models as native
from sts2_harness.deck import card_rewards

LOADABLE_ROOM_TYPES = frozenset(
    ("monster", "elite", "boss", "event", "restsite", "shop", "treasure")
)

_REF = re.compile(r"^([a-z]+):(\d+):(\d+)$")
_RELIC_COUNTER = re.compile(r"^objects\.relic:\d+:\d+\.counter$")
_ACTION_ENABLED = re.compile(r"^state\.actions\[\d+\]\.enabled$")
_NUMBERS = re.compile(r"\d+")
_JSON = TypeAdapter(JsonValue)
_STEP_ADAPTER = TypeAdapter(native.NativeStep)

_REF_FIELDS = frozenset(
    (
        "ref",
        "card",
        "target",
        "potion",
        "action",
        "subject",
        "refs",
        "candidates",
        "selected",
        "deck",
        "relics",
        "potions",
        "hand",
        "draw",
        "discard",
        "exhaust",
        "other",
        "contents",
        "members",
        "actions",
        "targets",
        "owner",
        "impaled_target_ref",
        "offer_ref",
        "parent_offer_ref",
    )
)
_PLAYER_OR_REF_FIELDS = frozenset(("owner", "impaled_target_ref"))
_SORTED_PILES = ("draw", "discard", "exhaust", "other")
_UNSEEDED_NUMBER_EVENTS = frozenset(("EVENT.TRIAL",))


class CorrespondenceStatus(StrEnum):
    MATCHED = "matched"
    DIVERGED = "diverged"
    UNSUPPORTED = "unsupported"


class _Scope(StrEnum):
    INSTANCE = "game_instance_id"
    RUN = "run_id"
    NODE = "node_id"
    REF_EPOCH = "ref_epoch"


@dataclass(frozen=True, slots=True)
class CorrespondenceMatch:
    status: CorrespondenceStatus
    ref_map: Mapping[str, str]
    field_path: str | None = None
    allowed_unloaded_room: bool = False

    @property
    def matched(self) -> bool:
        return self.status is CorrespondenceStatus.MATCHED

    @property
    def diverged(self) -> bool:
        return self.status is not CorrespondenceStatus.MATCHED


def is_transient_mismatch(field_path: str | None) -> bool:
    """Return whether a mismatch is a known short-lived visual animation lag on GUI."""
    if field_path is None:
        return False
    return (
        _RELIC_COUNTER.fullmatch(field_path) is not None
        or _ACTION_ENABLED.fullmatch(field_path) is not None
        or field_path.startswith("control.")
    )


def _value(observation: native.Observation) -> JsonValue:
    return _JSON.validate_json(observation.to_json())


def is_fresh_room_entry_run_save(path: Path) -> bool:
    """Return True iff path is a readable JSON run save without a stale pre_finished_room."""
    if not path.is_file():
        return False
    try:
        parsed = _JSON.validate_json(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return False
    if not isinstance(parsed, dict):
        return False
    return parsed.get("pre_finished_room") is None


def canonical_digest(observation: native.Observation) -> str:
    """Return a ref-normalized SHA-256 digest of a public observation's semantic payload."""
    raw = _value(observation)
    by_kind: dict[str, list[str]] = {}
    for ref in _refs(raw):
        if _REF.fullmatch(ref) is not None:
            by_kind.setdefault(ref.split(":", 1)[0], []).append(ref)
    normalized_refs: dict[str, str] = {}
    for kind, refs in by_kind.items():
        for index, ref in enumerate(sorted(refs, key=_ordinal_key)):
            normalized_refs[ref] = f"{kind}:0:{index}"
    payload = _comparable(_translated(raw, normalized_refs))
    if isinstance(payload, dict):
        payload = {key: value for key, value in payload.items() if key not in ("stamp", "location")}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _refs(value: JsonValue, field: str = "") -> set[str]:
    if isinstance(value, str):
        return (
            {value}
            if field in _REF_FIELDS
            and (field not in _PLAYER_OR_REF_FIELDS or _REF.fullmatch(value) is not None)
            else set()
        )
    if isinstance(value, list):
        return {ref for item in value for ref in _refs(item, field)}
    if isinstance(value, dict):
        result = (
            {key for key in value if field != "generated" or key != "player"}
            if field
            in ("objects", "descriptions", "modifier_descriptions", "generated", "upgrades")
            else set[str]()
        )
        for key, item in value.items():
            result.update(_refs(item, key))
        return result
    return set()


def _translate(value: JsonValue, refs: Mapping[str, str], field: str = "") -> JsonValue:
    if isinstance(value, str):
        return refs.get(value, value) if field in _REF_FIELDS else value
    if isinstance(value, list):
        return [_translate(item, refs, field) for item in value]
    if isinstance(value, dict):
        return {refs.get(key, key): _translate(item, refs, key) for key, item in value.items()}
    return value


def _translated(value: JsonValue, refs: Mapping[str, str]) -> JsonValue:
    translated = _translate(value, refs)
    if not isinstance(translated, dict):
        return translated
    state = translated.get("state")
    piles = state.get("piles") if isinstance(state, dict) else None
    if not isinstance(state, dict) or not isinstance(piles, dict):
        return translated
    ordered: dict[str, JsonValue] = {
        name: sorted(cards, key=str) if name in _SORTED_PILES and isinstance(cards, list) else cards
        for name, cards in piles.items()
    }
    return {**translated, "state": {**state, "piles": ordered}}


def _comparable(value: JsonValue) -> JsonValue:
    if not isinstance(value, dict):
        return value
    descriptions, objects = value.get("descriptions"), value.get("objects")
    if not isinstance(descriptions, dict) or not isinstance(objects, dict):
        return value
    unseeded_numbers = {
        ref
        for ref, entry in objects.items()
        if isinstance(entry, dict) and entry.get("definition_id") in _UNSEEDED_NUMBER_EVENTS
    }
    ancient_events = {
        ref
        for ref, entry in objects.items()
        if isinstance(entry, dict)
        and entry.get("kind") == "event"
        and entry.get("ancient") is True
    }
    if not unseeded_numbers and not ancient_events:
        return value
    masked: dict[str, JsonValue] = {}
    for ref, text in descriptions.items():
        if ref in ancient_events and isinstance(text, str):
            masked[ref] = ""
        elif ref in unseeded_numbers and isinstance(text, str):
            masked[ref] = _NUMBERS.sub("#", text)
        else:
            masked[ref] = text
    return {**value, "descriptions": masked}


def _treasure_proceed_surface(value: JsonValue, control: str | None) -> JsonValue:
    """Ignore delayed GUI proceed-button enable/label lag after a treasure chest is opened."""
    if not isinstance(value, dict):
        return value
    state = value.get("state")
    actions = state.get("actions") if isinstance(state, dict) else None
    if not isinstance(state, dict) or not isinstance(actions, list):
        return value
    chest_resolved = state.get("screen") == native.RunScreen.TREASURE and any(
        isinstance(action, dict)
        and action.get("operation") == native.ActionOperation.OPEN_CHEST
        and action.get("enabled") is False
        for action in actions
    )
    if not chest_resolved:
        return value
    kept: list[JsonValue] = []
    for action in actions:
        if (
            isinstance(action, dict)
            and action.get("operation") == native.ActionOperation.PROCEED
            and action.get("ref") != control
        ):
            action = dict(action)
            action.pop("enabled", None)
            action.pop("label", None)
        kept.append(action)
    return {**value, "state": {**state, "actions": kept}}


def _action_surface(value: JsonValue, control: str | None) -> JsonValue:
    if not isinstance(value, dict):
        return value
    state = value.get("state")
    actions = state.get("actions") if isinstance(state, dict) else None
    if not isinstance(state, dict) or not isinstance(actions, list):
        return value
    chest_resolved = state.get("screen") == native.RunScreen.TREASURE and any(
        isinstance(action, dict)
        and action.get("operation") == native.ActionOperation.OPEN_CHEST
        and action.get("enabled") is False
        for action in actions
    )
    kept: list[JsonValue] = []
    for action in actions:
        if isinstance(action, dict):
            action = dict(action)
            if action.get("ref") != control:
                action.pop("enabled", None)
            elif chest_resolved and action.get("operation") == native.ActionOperation.PROCEED:
                action.pop("label", None)
        kept.append(action)
    return {**value, "state": {**state, "actions": kept}}


def _normalize_unloaded_room_relic_status(
    expected: JsonValue, observed: JsonValue
) -> tuple[JsonValue, JsonValue]:
    if not isinstance(expected, dict) or not isinstance(observed, dict):
        return expected, observed
    before, after = expected.get("objects"), observed.get("objects")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return expected, observed
    settled_before = dict(before)
    settled_after = dict(after)
    active_val = native.RelicStatus.ACTIVE.value
    normal_val = native.RelicStatus.NORMAL.value
    for ref, entry in before.items():
        live = after.get(ref)
        if not isinstance(entry, dict) or not isinstance(live, dict):
            continue
        if entry.get("kind") != "relic" or live.get("kind") != "relic":
            continue
        b_status, a_status = entry.get("status"), live.get("status")
        if (
            isinstance(b_status, str)
            and isinstance(a_status, str)
            and {b_status, a_status} == {active_val, normal_val}
        ):
            settled_before[ref] = {**entry, "status": normal_val}
            settled_after[ref] = {**live, "status": normal_val}
    return {**expected, "objects": settled_before}, {**observed, "objects": settled_after}


def _difference(left: JsonValue, right: JsonValue, path: str = "") -> str | None:
    if isinstance(left, dict) and isinstance(right, dict):
        if left.keys() != right.keys():
            return path + ".keys"
        for key in left:
            diff = _difference(left[key], right[key], f"{path}.{key}".lstrip("."))
            if diff is not None:
                return diff
        return None
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return path + ".length"
        for index, (before, after) in enumerate(zip(left, right, strict=True)):
            diff = _difference(before, after, f"{path}[{index}]")
            if diff is not None:
                return diff
        return None
    return None if type(left) is type(right) and left == right else path


def _ordinal_key(ref: str) -> tuple[int, int]:
    parts = _REF.fullmatch(ref)
    assert parts is not None
    return int(parts[2]), int(parts[3])


def translate_step(step: native.NativeStep, refs: Mapping[str, str]) -> native.NativeStep | None:
    """Translate a Shadow NativeStep's object refs into GUI refs using a verified mapping."""
    value = _JSON.validate_json(step.model_dump_json())
    missing = _refs(value) - refs.keys()
    if missing:
        return None
    return _STEP_ADAPTER.validate_json(_JSON.dump_json(_translate(value, refs)))


def check_control(observation: native.Observation, step: native.NativeStep) -> str | None:
    """Verify the translated step's target control is present and usable on the GUI observation."""
    state = observation.state
    objects = observation.objects
    match step:
        case native.Interact(action=ref):
            usable = isinstance(state, native.RunState | native.CombatState) and any(
                action.ref == ref and action.enabled for action in state.actions
            )
        case native.Select(refs=refs):
            selection = getattr(state, "selection", None)
            usable = isinstance(selection, native.Selection) and set(refs) <= set(
                selection.candidates
            )
        case native.RerollCardReward():
            _, active = card_rewards(observation)
            usable = (
                isinstance(state, native.RunState)
                and state.selection is not None
                and active is not None
                and active.can_reroll is True
            )
        case native.PlayCard(card=ref):
            card = objects.get(ref)
            usable = (
                isinstance(state, native.CombatState)
                and ref in state.piles.hand
                and isinstance(card, native.CardEntry)
                and card.playable is not False
            )
        case native.UsePotion(potion=ref):
            potion = objects.get(ref)
            usable = (
                ref in state.potions
                and isinstance(potion, native.PotionEntry)
                and potion.usable is not False
            )
        case native.DiscardPotion(potion=ref):
            usable = ref in state.potions
        case native.EndTurn():
            usable = isinstance(state, native.CombatState)
    if not usable or observation.input_readiness not in (
        native.InputReadiness.READY,
        native.InputReadiness.SELECTION,
    ):
        return "control." + step.kind.value
    return None


class _Mismatch(Exception):
    def __init__(self, field_path: str, *, unsupported: bool = False) -> None:
        self.field_path = field_path
        self.unsupported = unsupported
        super().__init__(field_path)


class _ScopeCorrespondence:
    def __init__(self) -> None:
        self.pairs: dict[tuple[_Scope, str], str] = {}

    def pair(self, domain: _Scope, before: str, after: str) -> None:
        key = (domain, before)
        if key in self.pairs and self.pairs[key] != after:
            raise _Mismatch(domain.value)
        if any(
            kind == domain and old != before and new == after
            for (kind, old), new in self.pairs.items()
        ):
            raise _Mismatch(domain.value)
        self.pairs[key] = after

    def locations(self, shadow: native.Observation, gui: native.Observation) -> None:
        pairs = (
            (_Scope.INSTANCE, shadow.location.game_instance_id, gui.location.game_instance_id),
            (_Scope.RUN, shadow.location.run_id, gui.location.run_id),
            (_Scope.NODE, shadow.location.node_id, gui.location.node_id),
        )
        for domain, before, after in pairs:
            if before is None or after is None:
                raise _Mismatch("location." + domain.value)
            self.pair(domain, before, after)
        if shadow.location.owner is not gui.location.owner:
            raise _Mismatch("location.owner")


class MirrorCorrespondence:
    """Maintains cross-process scope and ranked-ref bijection between Shadow and Foreground GUI."""

    def __init__(self) -> None:
        self._scopes = _ScopeCorrespondence()
        self._ranked: dict[str, str] = {}
        self._ranked_gui: dict[str, str] = {}

    def translate_ref(self, shadow_ref: str) -> str | None:
        return self._ranked.get(shadow_ref)

    def compare(
        self,
        shadow: native.Observation,
        gui: native.Observation,
        *,
        next_step: native.NativeStep | None = None,
        allow_unloaded_room: bool = False,
        commit: bool = True,
    ) -> CorrespondenceMatch:
        saved_scopes = dict(self._scopes.pairs)
        try:
            refs, allowed_unloaded = self._compare(
                shadow, gui, next_step=next_step, allow_unloaded_room=allow_unloaded_room
            )
        except _Mismatch as error:
            self._scopes.pairs = saved_scopes
            return CorrespondenceMatch(
                status=(
                    CorrespondenceStatus.UNSUPPORTED
                    if error.unsupported
                    else CorrespondenceStatus.DIVERGED
                ),
                ref_map={},
                field_path=error.field_path,
            )
        if commit:
            self._ranked.update(refs)
            self._ranked_gui.update({after: before for before, after in refs.items()})
        else:
            self._scopes.pairs = saved_scopes
        return CorrespondenceMatch(
            status=CorrespondenceStatus.MATCHED,
            ref_map=refs,
            field_path=None,
            allowed_unloaded_room=allowed_unloaded,
        )

    def _pair_refs(self, shadow_refs: set[str], gui_refs: set[str]) -> dict[str, str]:
        known = {ref: self._ranked[ref] for ref in shadow_refs if ref in self._ranked}
        for before, after in known.items():
            if after not in gui_refs:
                raise _Mismatch("refs." + before)
        claimed = set(known.values())
        for after in gui_refs - claimed:
            if after in self._ranked_gui:
                raise _Mismatch("refs." + after)

        unpaired_shadow = shadow_refs - known.keys()
        unpaired_gui = gui_refs - claimed
        pairs = dict(known)

        # Pair non-standard literal refs (e.g. synthetic test refs) only by exact identity.
        literal_shadow = {ref for ref in unpaired_shadow if _REF.fullmatch(ref) is None}
        literal_gui = {ref for ref in unpaired_gui if _REF.fullmatch(ref) is None}
        if literal_shadow != literal_gui:
            mismatch_ref = next(iter(sorted(literal_shadow ^ literal_gui)))
            raise _Mismatch("refs." + mismatch_ref, unsupported=True)
        for literal in literal_shadow:
            pairs[literal] = literal

        def by_kind(refs: set[str]) -> dict[str, list[str]]:
            groups: dict[str, list[str]] = {}
            for ref in sorted(refs, key=_ordinal_key):
                groups.setdefault(ref.split(":", 1)[0], []).append(ref)
            return groups

        fresh_shadow = by_kind(unpaired_shadow - literal_shadow)
        fresh_gui = by_kind(unpaired_gui - literal_gui)
        for kind in fresh_shadow.keys() | fresh_gui.keys():
            group_s, group_g = fresh_shadow.get(kind, []), fresh_gui.get(kind, [])
            if len(group_s) != len(group_g):
                raise _Mismatch("refs." + (group_s or group_g)[0])
            for before, after in zip(group_s, group_g, strict=True):
                before_parts = _REF.fullmatch(before)
                after_parts = _REF.fullmatch(after)
                assert before_parts is not None and after_parts is not None
                self._scopes.pair(_Scope.REF_EPOCH, before_parts[2], after_parts[2])
                pairs[before] = after
        return pairs

    def _compare(
        self,
        shadow: native.Observation,
        gui: native.Observation,
        *,
        next_step: native.NativeStep | None,
        allow_unloaded_room: bool,
    ) -> tuple[dict[str, str], bool]:
        self._scopes.locations(shadow, gui)
        shadow_json = _value(shadow)
        gui_json = _value(gui)
        refs = self._pair_refs(_refs(shadow_json), _refs(gui_json))

        shadow_scoped = shadow.model_copy(update={"location": gui.location, "stamp": gui.stamp})
        gui_adjusted = gui
        allowed_unloaded = False
        if (
            allow_unloaded_room
            and isinstance(shadow_scoped.state, native.RunState)
            and isinstance(gui_adjusted.state, native.RunState)
            and shadow_scoped.state.screen is native.RunScreen.MAP
            and gui_adjusted.state.screen is native.RunScreen.MAP
        ):
            shadow_room = shadow_scoped.state.progress.room_type
            gui_room = gui_adjusted.state.progress.room_type
            if (shadow_room is None and gui_room in LOADABLE_ROOM_TYPES) or (
                gui_room is None and shadow_room in LOADABLE_ROOM_TYPES
            ):
                allowed_unloaded = True
                shadow_scoped = shadow_scoped.model_copy(
                    update={
                        "state": shadow_scoped.state.model_copy(
                            update={
                                "progress": shadow_scoped.state.progress.model_copy(
                                    update={"room_type": None}
                                )
                            }
                        )
                    }
                )
                gui_adjusted = gui_adjusted.model_copy(
                    update={
                        "state": gui_adjusted.state.model_copy(
                            update={
                                "progress": gui_adjusted.state.progress.model_copy(
                                    update={"room_type": None}
                                )
                            }
                        )
                    }
                )

        expected = _comparable(_translated(_value(shadow_scoped), refs))
        observed = _comparable(_value(gui_adjusted))
        if allowed_unloaded:
            expected, observed = _normalize_unloaded_room_relic_status(expected, observed)

        used = translate_step(next_step, refs) if next_step is not None else None
        if next_step is not None and used is None:
            raise _Mismatch("step.refs", unsupported=True)
        control = used.action if isinstance(used, native.Interact) else None
        expected = _treasure_proceed_surface(expected, control)
        observed = _treasure_proceed_surface(observed, control)
        if used is not None:
            expected = _action_surface(expected, control)
            observed = _action_surface(observed, control)

        diff = _difference(expected, observed)
        if diff is not None:
            raise _Mismatch(diff)
        if used is not None:
            control_err = check_control(gui, used)
            if control_err is not None:
                raise _Mismatch(control_err)
        return refs, allowed_unloaded
