"""Unified development laboratory IO, separate from the gameplay core."""

from enum import StrEnum
from types import TracebackType
from typing import Annotated, Self

import httpx2 as httpx
from pydantic import MISSING, Field, model_validator

from sts2_harness.client import models as native


class LaboratoryPile(StrEnum):
    DECK = "deck"
    HAND = "hand"
    DRAW = "draw"
    DISCARD = "discard"
    EXHAUST = "exhaust"


class MutationStage(StrEnum):
    BOUNDARY = "boundary"
    TARGET = "target"


class LaboratoryCardAdd(native.WireModel):
    id: native.Nonempty
    upgrades: Annotated[int, Field(ge=0)] = 0
    enchantment_id: native.Nonempty | None = None
    enchantment_amount: Annotated[int, Field(ge=1)] = 1
    pile: LaboratoryPile = LaboratoryPile.DECK


class LaboratoryCardMatch(native.WireModel):
    id: native.Nonempty
    upgrades: Annotated[int, Field(ge=0)] | None = None
    count: Annotated[int, Field(ge=1)] = 1
    pile: LaboratoryPile = LaboratoryPile.DECK


class LaboratoryRecipe(native.WireModel):
    deck: tuple[native.Nonempty, ...] | MISSING = MISSING
    relics: tuple[native.Nonempty, ...] | MISSING = MISSING
    potions: tuple[native.Nonempty, ...] | MISSING = MISSING
    add_cards: tuple[LaboratoryCardAdd, ...] | MISSING = MISSING
    remove_cards: tuple[LaboratoryCardMatch, ...] | MISSING = MISSING
    upgrade_cards: tuple[LaboratoryCardMatch, ...] | MISSING = MISSING
    add_relics: tuple[native.Nonempty, ...] | MISSING = MISSING
    remove_relics: tuple[native.Nonempty, ...] | MISSING = MISSING
    add_potions: tuple[native.Nonempty, ...] | MISSING = MISSING
    remove_potions: tuple[native.Nonempty, ...] | MISSING = MISSING
    hp: Annotated[int, Field(ge=1)] | MISSING = MISSING
    max_hp: Annotated[int, Field(ge=1)] | MISSING = MISSING
    gold: Annotated[int, Field(ge=0)] | MISSING = MISSING
    heal_full: bool | MISSING = MISSING
    encounter: native.Nonempty | MISSING = MISSING
    console_commands: tuple[native.Nonempty, ...] | MISSING = MISSING

    @model_validator(mode="after")
    def _validate_recipe(self) -> Self:
        has_op = any(
            (
                self.deck is not MISSING,
                self.relics is not MISSING,
                self.potions is not MISSING,
                self.add_cards is not MISSING and len(self.add_cards) > 0,
                self.remove_cards is not MISSING and len(self.remove_cards) > 0,
                self.upgrade_cards is not MISSING and len(self.upgrade_cards) > 0,
                self.add_relics is not MISSING and len(self.add_relics) > 0,
                self.remove_relics is not MISSING and len(self.remove_relics) > 0,
                self.add_potions is not MISSING and len(self.add_potions) > 0,
                self.remove_potions is not MISSING and len(self.remove_potions) > 0,
                self.hp is not MISSING,
                self.max_hp is not MISSING,
                self.gold is not MISSING,
                self.heal_full is True,
                self.encounter is not MISSING,
                self.console_commands is not MISSING and len(self.console_commands) > 0,
            )
        )
        if not has_op:
            raise ValueError(
                "LaboratoryRecipe requires at least one mutation, transition, or console command."
            )
        if self.deck is not MISSING:
            if not self.deck:
                raise ValueError("Deck replacement requires a non-empty list of cards.")
            if (
                (
                    self.add_cards is not MISSING
                    and any(item.pile is LaboratoryPile.DECK for item in self.add_cards)
                )
                or (
                    self.remove_cards is not MISSING
                    and any(item.pile is LaboratoryPile.DECK for item in self.remove_cards)
                )
                or (
                    self.upgrade_cards is not MISSING
                    and any(item.pile is LaboratoryPile.DECK for item in self.upgrade_cards)
                )
            ):
                raise ValueError(
                    "Cannot combine deck replacement with incremental deck card mutations."
                )
        if self.relics is not MISSING:
            if len(set(self.relics)) != len(self.relics):
                raise ValueError("Relic replacement requires distinct relic IDs.")
            if (self.add_relics is not MISSING and len(self.add_relics) > 0) or (
                self.remove_relics is not MISSING and len(self.remove_relics) > 0
            ):
                raise ValueError(
                    "Cannot combine relic replacement with incremental relic mutations."
                )
        if self.add_relics is not MISSING and len(set(self.add_relics)) != len(self.add_relics):
            raise ValueError("add_relics requires distinct relic IDs.")
        if self.potions is not MISSING and (
            (self.add_potions is not MISSING and len(self.add_potions) > 0)
            or (self.remove_potions is not MISSING and len(self.remove_potions) > 0)
        ):
            raise ValueError("Cannot combine potion replacement with incremental potion mutations.")
        if self.hp is not MISSING and self.heal_full is True:
            raise ValueError("Cannot specify both hp and heal_full.")
        return self


class LaboratoryOutcome(StrEnum):
    COMPLETED = "completed"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


class LaboratoryErrorCode(StrEnum):
    INVALID_RECIPE = "invalid_recipe"
    UNSUPPORTED = "unsupported"
    NATIVE_BUSY = "native_busy"
    DEVELOPMENT_DISABLED = "development_disabled"
    NATIVE_CONFLICT = "native_conflict"
    NATIVE_INCOMPLETE = "native_incomplete"


class LaboratoryError(native.WireModel):
    code: LaboratoryErrorCode
    message: native.Nonempty


class LaboratoryReply(native.WireModel):
    status: LaboratoryOutcome
    error: LaboratoryError | None
    prepared_observation: native.Observation | None
    observation: native.Observation | None


class LaboratoryClient:
    def __init__(
        self,
        url: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=url, transport=transport, timeout=timeout_seconds, trust_env=False
        )

    async def __aenter__(self) -> Self:
        await self._http.__aenter__()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._http.__aexit__(exc_type, exc, traceback)

    async def construct(self, recipe: LaboratoryRecipe) -> LaboratoryReply:
        response = await self._http.post(
            "/operator/eval/scenario",
            content=recipe.model_dump_json(),
            headers={"Content-Type": "application/json"},
        )
        response.raise_for_status()
        return LaboratoryReply.model_validate_json(response.content)
