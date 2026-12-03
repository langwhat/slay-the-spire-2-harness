"""One-time factual review of high-risk shop proposals using native state only."""

from enum import StrEnum

from pydantic import MISSING

from sts2_harness.client import models as native
from sts2_harness.context.map_projection import (
    MapRoom,
    MapUnavailable,
    reachable_room_summary,
    room_code,
)
from sts2_harness.decisions import ActionKind, ActionProposal, ActionStep
from sts2_harness.results import (
    ShopReviewData,
    ShopReviewItem,
    ShopReviewOffer,
    ShopReviewTrigger,
)

_EXPENSIVE_CARD_GOLD = 60
_LARGE_DECK_CARDS = 30
_SHOP_ROOM_CODE = room_code(MapRoom.SHOP)


class _CardType(StrEnum):
    CURSE = "curse"


class _Keyword(StrEnum):
    ETHEREAL = "ethereal"


def _offer_items(
    observation: native.Observation, offer: native.Offer
) -> tuple[ShopReviewItem, ...]:
    items: list[ShopReviewItem] = []
    for ref in offer.contents:
        entry = observation.objects.get(ref)
        if entry is None:
            continue
        items.append(
            ShopReviewItem(
                name=entry.name,
                definition_id=entry.definition_id,
            )
        )
    return tuple(items)


def _offer_enabled(offer: native.Offer, actions: dict[str, native.Action]) -> bool:
    return any(
        (action := actions.get(action_ref)) is not None and action.enabled
        for action_ref in offer.actions
    )


def _later_marked_shop_reachable(observation: native.Observation) -> bool | None:
    if observation.map is MISSING:
        return None
    try:
        summary = reachable_room_summary(observation.map, observation.state.progress)
    except MapUnavailable:
        return None
    if summary is MISSING:
        return None
    return summary.counts.get(_SHOP_ROOM_CODE, 0) > 0


def _removable_non_ethereal_curses(
    observation: native.Observation, state: native.RunState
) -> tuple[ShopReviewItem, ...]:
    curses: list[ShopReviewItem] = []
    for ref in state.deck:
        entry = observation.objects.get(ref)
        if (
            isinstance(entry, native.CardEntry)
            and entry.card_type is not None
            and entry.card_type.casefold() == _CardType.CURSE
            and entry.is_removable is True
            and _Keyword.ETHEREAL not in {keyword.casefold() for keyword in entry.keywords}
        ):
            curses.append(
                ShopReviewItem(
                    name=entry.name,
                    definition_id=entry.definition_id,
                    keywords=entry.keywords if entry.keywords else MISSING,
                )
            )
    return tuple(curses)


def review_shop_proposal(
    observation: native.Observation, proposal: ActionProposal
) -> ShopReviewData | None:
    state = observation.state
    if (
        not isinstance(state, native.RunState)
        or state.screen is not native.RunScreen.SHOP
        or state.selection is not None
        or not state.offers
    ):
        return None

    actions_by_ref = {action.ref: action for action in state.actions}
    action_to_offer: dict[str, native.Offer] = {}
    for offer in state.offers:
        for action_ref in offer.actions:
            action_to_offer[action_ref] = offer

    gold = state.player.gold
    gold_remaining = gold
    empty_potion_slots = state.player.empty_potion_slot_count
    available_potion_slots = empty_potion_slots
    owned_potions = set(state.potions)
    freed_potions: set[str] = set()
    proposed_purchases: list[ShopReviewOffer] = []
    purchased_offer_refs: set[str] = set()
    potion_without_free_slot = False
    exits_shop = False

    # Evaluate only the executable prefix in step order so invalid, over-budget,
    # duplicate, or post-exit trailing steps cannot bypass review of earlier buys.
    for step in proposal.steps:
        if not isinstance(step, ActionStep):
            break
        if step.kind is ActionKind.DISCARD_POTION:
            if step.ref is None or step.ref not in owned_potions or step.ref in freed_potions:
                break
            freed_potions.add(step.ref)
            available_potion_slots += 1
            continue
        if step.kind is ActionKind.USE_POTION:
            if step.ref is None or step.ref not in owned_potions or step.ref in freed_potions:
                break
            potion_entry = observation.objects.get(step.ref)
            if not isinstance(potion_entry, native.PotionEntry) or potion_entry.usable is not True:
                break
            freed_potions.add(step.ref)
            available_potion_slots += 1
            continue
        if step.kind is not ActionKind.INTERACT or step.ref is None:
            break
        action = actions_by_ref.get(step.ref)
        if action is None:
            break
        if action.operation is native.ActionOperation.OPEN_SHOP:
            return None
        if action.operation in (
            native.ActionOperation.CLOSE_SHOP,
            native.ActionOperation.LEAVE_SHOP,
        ):
            if action.enabled:
                exits_shop = True
            break
        offer = action_to_offer.get(step.ref)
        if offer is None:
            if not action.enabled:
                break
            continue
        if (
            offer.ref in purchased_offer_refs
            or offer.stocked is not True
            or not isinstance(offer.price, int)
            or gold_remaining < offer.price
        ):
            break
        if offer.kind is native.OfferKind.POTION:
            if available_potion_slots <= 0:
                potion_without_free_slot = True
                break
            if not action.enabled and not freed_potions:
                break
            available_potion_slots -= 1
        elif not action.enabled:
            break
        gold_remaining -= offer.price
        purchased_offer_refs.add(offer.ref)
        proposed_purchases.append(
            ShopReviewOffer(
                offer_ref=offer.ref,
                kind=offer.kind,
                price=offer.price,
                items=_offer_items(observation, offer),
            )
        )
        if offer.kind is native.OfferKind.SERVICE:
            # Card removal opens a card selection screen before later steps can run.
            break

    proposed_spend = gold - gold_remaining
    gold_after = gold_remaining

    bought_relics = tuple(
        item for item in proposed_purchases if item.kind is native.OfferKind.RELIC
    )
    bought_cards = tuple(item for item in proposed_purchases if item.kind is native.OfferKind.CARD)
    bought_potions = tuple(
        item for item in proposed_purchases if item.kind is native.OfferKind.POTION
    )
    bought_removal = any(item.kind is native.OfferKind.SERVICE for item in proposed_purchases)

    card_spend = sum(item.price for item in bought_cards)
    non_relic_spend = sum(
        item.price
        for item in proposed_purchases
        if item.kind in (native.OfferKind.CARD, native.OfferKind.POTION)
    )

    skipped_relics = tuple(
        ShopReviewOffer(
            offer_ref=offer.ref,
            kind=offer.kind,
            price=offer.price,
            items=_offer_items(observation, offer),
        )
        for offer in state.offers
        if offer.kind is native.OfferKind.RELIC
        and offer.ref not in purchased_offer_refs
        and offer.stocked is True
        and isinstance(offer.price, int)
        and offer.price <= gold
        and _offer_enabled(offer, actions_by_ref)
    )

    removal_prices = [
        offer.price
        for offer in state.offers
        if offer.kind is native.OfferKind.SERVICE
        and offer.ref not in purchased_offer_refs
        and offer.stocked is True
        and isinstance(offer.price, int)
        and offer.price <= gold
        and _offer_enabled(offer, actions_by_ref)
    ]
    skipped_removal_price = min(removal_prices) if removal_prices and not bought_removal else None

    deck_size = len(state.deck)
    curses = _removable_non_ethereal_curses(observation, state)
    later_marked_shop = _later_marked_shop_reachable(observation)
    is_final_act = state.progress.act is not None and state.progress.act == state.progress.acts

    triggers: list[ShopReviewTrigger] = []

    if potion_without_free_slot:
        triggers.append(ShopReviewTrigger.POTION_WITHOUT_FREE_SLOT)

    if (
        curses
        and skipped_removal_price is not None
        and gold_after + non_relic_spend >= skipped_removal_price
        and (
            bought_cards
            or bought_potions
            or (exits_shop and is_final_act and gold_after >= skipped_removal_price)
        )
    ):
        triggers.append(ShopReviewTrigger.SKIPPED_CURSE_REMOVAL)

    has_expensive_card = any(item.price >= _EXPENSIVE_CARD_GOLD for item in bought_cards)
    can_afford_skipped_relic = not bought_relics and any(
        relic.price <= gold_after + card_spend for relic in skipped_relics
    )
    can_afford_skipped_removal = (
        skipped_removal_price is not None
        and skipped_removal_price <= gold_after + card_spend
        and (deck_size >= _LARGE_DECK_CARDS or bool(curses))
    )
    if has_expensive_card and (can_afford_skipped_relic or can_afford_skipped_removal):
        triggers.append(ShopReviewTrigger.EXPENSIVE_CARD_OVER_RELIC_OR_REMOVAL)

    if (
        len(bought_cards) >= 2
        and deck_size >= _LARGE_DECK_CARDS
        and skipped_removal_price is not None
        and skipped_removal_price <= gold_after + card_spend
    ):
        triggers.append(ShopReviewTrigger.MULTI_CARD_IN_LARGE_DECK_SKIPPING_REMOVAL)

    if exits_shop and is_final_act and later_marked_shop is False:
        unspent_relic = any(relic.price <= gold_after for relic in skipped_relics)
        unspent_removal = skipped_removal_price is not None and gold_after >= skipped_removal_price
        if unspent_relic or unspent_removal:
            triggers.append(ShopReviewTrigger.FINAL_ACT_LAST_SHOP_UNSPENT)

    if not triggers:
        return None

    return ShopReviewData(
        triggers=tuple(triggers),
        gold=gold,
        proposed_spend=proposed_spend,
        gold_after=gold_after,
        deck_size=deck_size,
        empty_potion_slots=empty_potion_slots,
        later_marked_shop_reachable=later_marked_shop,
        proposed_purchases=tuple(proposed_purchases),
        skipped_affordable_relics=skipped_relics,
        skipped_card_removal_price=skipped_removal_price,
        removable_non_ethereal_curses=curses,
    )
