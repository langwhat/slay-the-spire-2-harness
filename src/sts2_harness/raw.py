"""External replies expose complete public facts without a delivery ledger."""

from pydantic import MISSING

from sts2_harness.client import models as native
from sts2_harness.results import Outcome, QueryData, QueryToolResult, SemanticValue, ToolResult


class ExternalGuidance(SemanticValue):
    id: str
    name: str
    body: str


class RawResult(SemanticValue):
    outcome: Outcome
    location: native.Location | MISSING = MISSING
    run_rules: native.RunRules | MISSING = MISSING
    encounter: native.NamedDefinition | MISSING = MISSING
    state: native.State | None
    objects: native.Directory[native.ObjectEntry] | MISSING = MISSING
    descriptions: native.Directory[str | None] | MISSING = MISSING
    modifier_descriptions: native.Directory[native.ModifierDescriptions] | MISSING = MISSING
    upgrades: native.Directory[native.UpgradePreview] | MISSING = MISSING
    generated: native.Directory[tuple[native.GeneratedCard, ...]] | MISSING = MISSING
    mechanisms: tuple[native.MechanismView, ...] | MISSING = MISSING
    map: native.PublicMap | MISSING = MISSING
    guidance: tuple[ExternalGuidance, ...] | MISSING = MISSING
    data: QueryData | MISSING = MISSING


def render(
    result: ToolResult,
    *,
    guidance: tuple[ExternalGuidance, ...] | MISSING = MISSING,
) -> RawResult:
    observation = result.observation
    data = result.data if isinstance(result, QueryToolResult) else MISSING
    if observation is None:
        return RawResult(outcome=result.outcome, state=None, data=data)
    return RawResult(
        outcome=result.outcome,
        location=observation.location,
        run_rules=observation.run_rules,
        encounter=observation.encounter,
        state=observation.state,
        objects=observation.objects,
        descriptions=observation.descriptions,
        modifier_descriptions=observation.modifier_descriptions,
        upgrades=observation.upgrades,
        generated=observation.generated,
        mechanisms=observation.mechanisms,
        map=observation.map,
        guidance=guidance,
        data=data,
    )
