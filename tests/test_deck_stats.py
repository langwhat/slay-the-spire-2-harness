from pydantic import MISSING
from test_mod_client import CARD, COMBAT, RUN

from sts2_harness.client import models as native
from sts2_harness.deck_stats import DeckStatistics


def observation(*costs: int | native.CostSymbol | None) -> native.Observation:
    result = native.Observation.model_validate_json(RUN)
    assert isinstance(result.state, native.RunState)
    card = native.CardEntry.model_validate_json(CARD)
    return result.model_copy(
        update={
            "state": result.state.model_copy(
                update={
                    "deck": tuple(f"c{i}" for i in range(len(costs))),
                    "player": result.state.player.model_copy(
                        update={"base_draw": 2, "base_energy": 3}
                    ),
                }
            ),
            "objects": {
                f"c{i}": card.model_copy(
                    update={
                        "definition_id": f"CARD.{i}",
                        "cost": native.ResourceCosts(energy=cost),
                    }
                )
                for i, cost in enumerate(costs)
            },
        }
    )


def history(*cards: str) -> native.HistoryData:
    return native.HistoryData(
        cards_played_this_combat=tuple(
            native.NamedDefinition(name=card, definition_id=card) for card in cards
        ),
        cards_played_this_turn=(),
        cards_exhausted_this_turn=(),
    )


def test_current_deck_counts_are_independent_of_battle_history() -> None:
    current = observation(0, 1, 3, native.CostSymbol.X)
    statistics = DeckStatistics()
    stats, uses = statistics.view(current)
    assert stats == {
        "cards": 4,
        "attacks": 4,
        "skills": 0,
        "powers": 0,
        "basic_cards": 0,
        "curses_and_statuses": 0,
        "unplayable": 0,
        "upgraded": 0,
        "upgradeable": 4,
        "upgraded_pct": 0.0,
        "circulating": 4,
        "non_circulating": 0,
        "zero_cost_playable": 1,
        "high_cost_circulating": 1,
        "high_cost_powers": 0,
        "basic_and_curse_pct": 0.0,
        "circulating_avg_energy": 1.33,
        "base_draw": 2,
        "first_pass_turns": 2.0,
        "cycle_turns": 2.0,
        "base_energy": 3,
        "added": 0,
        "skipped": 0,
        "run_added": 0,
        "run_skipped": 0,
        "battles_observed": 0,
    }
    assert uses == {}
    battle = native.Observation.model_validate_json(COMBAT)
    assert isinstance(battle.state, native.CombatState)
    battle = battle.model_copy(
        update={
            "state": battle.state.model_copy(update={"deck": current.state.deck}),
            "objects": {**battle.objects, **current.objects},
        }
    )
    statistics.capture(battle, history("CARD.0", "CARD.0", "CARD.1"))
    statistics.capture(battle, history("CARD.0", "CARD.0", "CARD.1"))
    after, uses = statistics.view(current)
    assert after == {**stats, "battles_observed": 1}
    assert uses == {"CARD.0": 2, "CARD.1": 1, "CARD.2": 0, "CARD.3": 0}
    assert DeckStatistics().view(current)[0] == stats


def test_zero_cost_playable_excludes_positive_or_x_star_costs() -> None:
    current = observation(0, 0, 0, 0)
    objects = dict(current.objects)
    for ref, stars in {
        "c0": native.CostSymbol.NONE,
        "c1": 0,
        "c2": 3,
        "c3": native.CostSymbol.X,
    }.items():
        card = objects[ref]
        assert isinstance(card, native.CardEntry)
        objects[ref] = card.model_copy(update={"cost": native.ResourceCosts(energy=0, stars=stars)})

    stats, _ = DeckStatistics().view(current.model_copy(update={"objects": objects}))
    assert stats["zero_cost_playable"] == 2


def test_average_energy_counts_only_playable_circulating_copies_with_fixed_cost() -> None:
    current = observation(1, 1, 3, 8, 8, 8, 8, native.CostSymbol.X, native.CostSymbol.NONE, None)
    objects = dict(current.objects)
    for ref, updates in {
        "c1": {"definition_id": "CARD.0"},
        "c3": {"card_type": "power"},
        "c4": {"keywords": ("exhaust",)},
        "c5": {"keywords": ("unplayable",)},
        "c6": {"playable": False},
    }.items():
        card = objects[ref]
        assert isinstance(card, native.CardEntry)
        objects[ref] = card.model_copy(update=updates)

    stats, _ = DeckStatistics().view(current.model_copy(update={"objects": objects}))
    assert stats["circulating"] == 8
    assert stats["circulating_avg_energy"] == 1.67
    no_fixed_cost, _ = DeckStatistics().view(observation(native.CostSymbol.X, None))
    assert "circulating_avg_energy" not in no_fixed_cost


def test_circulating_excludes_each_one_shot_card_once_and_choices_reset_each_act() -> None:
    current = observation(1, 2, 0, native.CostSymbol.NONE)
    objects = dict(current.objects)
    for ref, updates in {
        "c0": {"card_type": "power", "keywords": ("exhaust",)},
        "c1": {"keywords": ("exhaust",)},
        "c2": {"keywords": ("unplayable", "ethereal")},
    }.items():
        card = objects[ref]
        assert isinstance(card, native.CardEntry)
        objects[ref] = card.model_copy(update=updates)
    assert isinstance(current.state, native.RunState)
    current = current.model_copy(
        update={
            "objects": objects,
            "state": current.state.model_copy(
                update={
                    "player": current.state.player.model_copy(update={"base_draw": 4}),
                }
            ),
        }
    )
    statistics = DeckStatistics()
    statistics.record_choice(current, True)
    statistics.record_choice(current, False)
    stats, _ = statistics.view(current)
    assert stats["circulating"] == 1
    assert stats["non_circulating"] == 3
    assert stats["first_pass_turns"] == 1.0
    assert stats["unplayable"] == 1
    assert (stats["added"], stats["skipped"]) == (1, 1)
    assert (stats["run_added"], stats["run_skipped"]) == (1, 1)
    next_act = current.model_copy(
        update={
            "state": current.state.model_copy(
                update={
                    "progress": current.state.progress.model_copy(update={"act": 2}),
                }
            )
        }
    )
    next_stats, _ = statistics.view(next_act)
    assert (next_stats["added"], next_stats["skipped"]) == (0, 0)
    assert (next_stats["run_added"], next_stats["run_skipped"]) == (1, 1)


def test_basic_cards_and_cycle_turns_reflect_rarity_and_base_draw() -> None:
    current = observation(1, 1, 1, 1, 1, 1, 1)
    objects = dict(current.objects)
    for ref, updates in {
        "c0": {"rarity": "basic"},
        "c1": {"rarity": "BASIC"},
        "c2": {"rarity": "common"},
        "c3": {"rarity": "uncommon"},
        "c4": {"rarity": "rare", "card_type": "power"},
        "c5": {"rarity": None},
    }.items():
        card = objects[ref]
        assert isinstance(card, native.CardEntry)
        objects[ref] = card.model_copy(update=updates)
    assert isinstance(current.state, native.RunState)
    with_draw = current.model_copy(
        update={
            "objects": objects,
            "state": current.state.model_copy(
                update={"player": current.state.player.model_copy(update={"base_draw": 4})}
            ),
        }
    )
    stats, _ = DeckStatistics().view(with_draw)
    assert stats["cards"] == 7
    assert stats["circulating"] == 6
    assert stats["basic_cards"] == 2
    assert stats["cycle_turns"] == 1.5

    empty_circulating = with_draw.model_copy(
        update={"state": with_draw.state.model_copy(update={"deck": ("c4",)})}
    )
    empty_stats, _ = DeckStatistics().view(empty_circulating)
    assert empty_stats["circulating"] == 0
    assert empty_stats["cycle_turns"] == 0.0

    zero_draw = with_draw.model_copy(
        update={
            "state": with_draw.state.model_copy(
                update={"player": with_draw.state.player.model_copy(update={"base_draw": 0})}
            )
        }
    )
    zero_stats, _ = DeckStatistics().view(zero_draw)
    assert zero_stats["basic_cards"] == 2
    assert "cycle_turns" not in zero_stats

    missing_draw = with_draw.model_copy(
        update={
            "state": with_draw.state.model_copy(
                update={"player": with_draw.state.player.model_copy(update={"base_draw": MISSING})}
            )
        }
    )
    missing_stats, _ = DeckStatistics().view(missing_draw)
    assert "cycle_turns" not in missing_stats


def test_curses_statuses_and_basic_and_curse_pct_track_junk_dilution() -> None:
    current = observation(1, 1, None, None, None, 1)
    objects = dict(current.objects)
    for ref, updates in {
        "c0": {"rarity": "basic"},
        "c1": {"rarity": "common"},
        "c2": {"card_type": "curse", "rarity": "curse", "keywords": ("unplayable",)},
        "c3": {"card_type": "status", "rarity": "status", "keywords": ("unplayable",)},
        # Unplayable + ethereal curse is counted in curses_and_statuses, not in circulating.
        "c4": {"card_type": "curse", "rarity": "curse", "keywords": ("unplayable", "ethereal")},
        "c5": {"card_type": "power", "rarity": "rare"},
    }.items():
        card = objects[ref]
        assert isinstance(card, native.CardEntry)
        objects[ref] = card.model_copy(update=updates)
    stats, _ = DeckStatistics().view(current.model_copy(update={"objects": objects}))
    assert stats["curses_and_statuses"] == 3
    assert stats["circulating"] == 4
    # Circulating cards: c0 (basic), c1 (common), c2 (curse), c3 (status) -> 3/4 = 75.0%
    assert stats["basic_and_curse_pct"] == 75.0

    # When circulating is 0, basic_and_curse_pct is omitted.
    assert isinstance(current.state, native.RunState)
    no_circulating = current.model_copy(
        update={
            "objects": objects,
            "state": current.state.model_copy(update={"deck": ("c4", "c5")}),
        }
    )
    empty_stats, _ = DeckStatistics().view(no_circulating)
    assert empty_stats["curses_and_statuses"] == 1
    assert empty_stats["circulating"] == 0
    assert "basic_and_curse_pct" not in empty_stats


def test_card_type_normalization_is_case_insensitive_across_all_counts() -> None:
    current = observation(1, 1, 2, None, None)
    objects = dict(current.objects)
    for ref, updates in {
        "c0": {"card_type": "ATTACK", "rarity": "common"},
        "c1": {"card_type": "Skill", "rarity": "common"},
        "c2": {"card_type": "POWER", "rarity": "rare"},
        "c3": {"card_type": "CURSE", "rarity": "curse", "keywords": ("unplayable",)},
        "c4": {"card_type": "Status", "rarity": "status", "keywords": ("unplayable",)},
    }.items():
        card = objects[ref]
        assert isinstance(card, native.CardEntry)
        objects[ref] = card.model_copy(update=updates)
    stats, _ = DeckStatistics().view(current.model_copy(update={"objects": objects}))
    assert stats["attacks"] == 1
    assert stats["skills"] == 1
    assert stats["powers"] == 1
    assert stats["zero_cost_playable"] == 0
    assert stats["high_cost_powers"] == 1
    assert stats["curses_and_statuses"] == 2
    assert stats["circulating"] == 4
    assert stats["basic_and_curse_pct"] == 50.0


def test_observe_records_post_battle_cards_played_including_one_turn_kills_and_final_turn() -> None:
    statistics = DeckStatistics()
    battle_turn1 = native.Observation.model_validate_json(COMBAT)
    # Mid-combat snapshot misses the killing turn on node "node".
    statistics.capture(battle_turn1, history("CARD.0"))

    post_battle = observation(1, 1)
    assert isinstance(post_battle.state, native.RunState)
    # Post-battle RunState on the same node includes the killing turn and overwrites the sample.
    settled = post_battle.model_copy(
        update={
            "state": post_battle.state.model_copy(
                update={
                    "battle_cards_played": (
                        native.NamedDefinition(name="Card 0", definition_id="CARD.0"),
                        native.NamedDefinition(name="Card 1", definition_id="CARD.1"),
                        native.NamedDefinition(name="Card 1", definition_id="CARD.1"),
                    )
                }
            )
        }
    )
    statistics.observe(settled)
    _, uses = statistics.view(settled)
    assert uses == {"CARD.0": 1, "CARD.1": 2}

    # A 1-turn kill with no capture() call still records via observe().
    one_turn_kill = settled.model_copy(
        update={
            "location": settled.location.model_copy(update={"node_id": "node-1tk"}),
            "state": settled.state.model_copy(
                update={
                    "battle_cards_played": (
                        native.NamedDefinition(name="Finisher", definition_id="CARD.FINISHER"),
                    )
                }
            ),
        }
    )
    statistics.observe(one_turn_kill)
    # Non-battle RunState omitting battle_cards_played does not disturb the window.
    shop = post_battle.model_copy(
        update={"location": post_battle.location.model_copy(update={"node_id": "shop"})}
    )
    statistics.observe(shop)
    _, uses = statistics.view(shop)
    assert uses == {"CARD.0": 1, "CARD.1": 2, "CARD.FINISHER": 1}

    # 5-battle rolling window evicts oldest battle once a 6th battle is observed.
    for index in range(4):
        extra = settled.model_copy(
            update={
                "location": settled.location.model_copy(update={"node_id": f"extra-{index}"}),
                "state": settled.state.model_copy(
                    update={
                        "battle_cards_played": (
                            native.NamedDefinition(name="Extra", definition_id="CARD.EXTRA"),
                        )
                    }
                ),
            }
        )
        statistics.observe(extra)
    _, uses = statistics.view(shop)
    assert uses == {"CARD.0": 0, "CARD.1": 0, "CARD.FINISHER": 1, "CARD.EXTRA": 4}


def test_execution_observes_post_battle_cards_played_automatically() -> None:
    import asyncio

    import httpx2 as httpx

    from sts2_harness.client import ModClient
    from sts2_harness.execution import Execution
    from sts2_harness.game import LiveGame

    run_obs = observation(1)
    assert isinstance(run_obs.state, native.RunState)
    post_battle = run_obs.model_copy(
        update={
            "state": run_obs.state.model_copy(
                update={
                    "battle_cards_played": (
                        native.NamedDefinition(name="Strike", definition_id="CARD.STRIKE"),
                        native.NamedDefinition(name="Bash", definition_id="CARD.BASH"),
                    )
                }
            )
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/state":
            return httpx.Response(
                200,
                content='{"status":"completed","observation":' + post_battle.to_json() + "}",
            )
        raise AssertionError(f"Unexpected path: {request.url.path}")

    async def scenario() -> None:
        stats = DeckStatistics()
        async with ModClient("http://mod", transport=httpx.MockTransport(handler)) as client:
            game = LiveGame(
                client,
                namespace="test",
                game_instance_id="game",
                run_id="run",
                wait_for_start=False,
            )
            execution = Execution(
                game,
                game_instance_id="game",
                run_id="run",
                deck_stats=stats,
            )
            observed = await execution.observe()
            _, uses = stats.view(observed)
            # First takeover post-battle keeps real play counts without guessing unplayed 0s.
            assert uses == {"CARD.STRIKE": 1, "CARD.BASH": 1}

    asyncio.run(scenario())


def test_newly_added_cards_do_not_receive_zero_observed_plays_until_fought() -> None:
    statistics = DeckStatistics()
    pre_battle = observation(1, 1)
    assert isinstance(pre_battle.state, native.RunState)
    statistics.observe(pre_battle)
    battle_one = pre_battle.model_copy(
        update={
            "location": pre_battle.location.model_copy(update={"node_id": "battle-1"}),
            "state": pre_battle.state.model_copy(
                update={
                    "battle_cards_played": (
                        native.NamedDefinition(name="Card 0", definition_id="CARD.0"),
                    )
                }
            ),
        }
    )
    statistics.observe(battle_one)
    _, uses_before_pick = statistics.view(battle_one)
    assert uses_before_pick == {"CARD.0": 1, "CARD.1": 0}

    # Draft CARD.NEW on the same rewards node while battle_cards_played is still present.
    card_template = battle_one.objects["c0"]
    assert isinstance(card_template, native.CardEntry)
    after_pick = battle_one.model_copy(
        update={
            "state": battle_one.state.model_copy(
                update={"deck": (*battle_one.state.deck, "c_new")}
            ),
            "objects": {
                **battle_one.objects,
                "c_new": card_template.model_copy(update={"definition_id": "CARD.NEW"}),
            },
        }
    )
    statistics.observe(after_pick)
    stats_after_pick, uses_after_pick = statistics.view(after_pick)
    assert stats_after_pick["battles_observed"] == 1
    assert uses_after_pick == {"CARD.0": 1, "CARD.1": 0}

    # A fresh session taking over directly on after_pick must not mark CARD.NEW as 0 plays.
    takeover_stats = DeckStatistics()
    takeover_stats.observe(after_pick)
    _, takeover_uses = takeover_stats.view(after_pick)
    assert takeover_uses == {"CARD.0": 1}

    # Once a subsequent battle completes with CARD.NEW owned and unplayed, it gets 0.
    battle_two = after_pick.model_copy(
        update={
            "location": after_pick.location.model_copy(update={"node_id": "battle-2"}),
            "state": after_pick.state.model_copy(
                update={
                    "battle_cards_played": (
                        native.NamedDefinition(name="Card 0", definition_id="CARD.0"),
                    )
                }
            ),
        }
    )
    statistics.observe(battle_two)
    stats_after_two, uses_after_two = statistics.view(battle_two)
    assert stats_after_two["battles_observed"] == 2
    assert uses_after_two == {"CARD.0": 2, "CARD.1": 0, "CARD.NEW": 0}


def test_case_statistics_preserves_omitted_new_cards_when_battles_observed_recorded() -> None:
    from sts2_harness_eval.decision_cases import HarnessState
    from sts2_harness_eval.decision_replay import CaseStatistics

    obs = observation(1, 1, 1)
    # Recorded modern state: CARD.0 played once, CARD.1 fought unplayed (0), CARD.2 newly added.
    modern_state = HarnessState(
        observed_plays={"CARD.0": 1, "CARD.1": 0},
        battles_observed=2,
    )
    modern_stats, modern_uses = CaseStatistics(modern_state, obs).view(obs)
    assert modern_stats["battles_observed"] == 2
    assert modern_uses == {"CARD.0": 1, "CARD.1": 0}

    # Legacy state without battles_observed still backfills 0 for playable cards when plays exist.
    legacy_state = HarnessState(observed_plays={"CARD.0": 1})
    legacy_stats, legacy_uses = CaseStatistics(legacy_state, obs).view(obs)
    assert legacy_stats["battles_observed"] == 1
    assert legacy_uses == {"CARD.0": 1, "CARD.1": 0, "CARD.2": 0}


def test_upgrade_density_tracks_upgraded_upgradeable_and_pct_including_replay() -> None:
    from sts2_harness_eval.decision_cases import HarnessState
    from sts2_harness_eval.decision_replay import CaseStatistics

    current = observation(1, 1, 2, None, 1)
    objects = dict(current.objects)
    for ref, updates in {
        # Base card: unupgraded, upgradeable.
        "c0": {"upgrades": 0, "is_upgradable": True},
        # Standard +1 card: upgraded, no longer upgradeable.
        "c1": {"upgrades": 1, "is_upgradable": False},
        # Multi-upgrade card (e.g., Searing Blow+2): 1 upgraded copy and still upgradeable.
        "c2": {"upgrades": 2, "is_upgradable": True},
        # Curse: neither upgraded nor upgradeable.
        "c3": {
            "card_type": "curse",
            "rarity": "curse",
            "upgrades": 0,
            "is_upgradable": False,
            "keywords": ("unplayable",),
        },
        # Unknown native upgrade metadata: neither upgraded nor upgradeable.
        "c4": {"upgrades": None, "is_upgradable": None},
    }.items():
        card = objects[ref]
        assert isinstance(card, native.CardEntry)
        objects[ref] = card.model_copy(update=updates)

    mixed = current.model_copy(update={"objects": objects})
    stats, _ = DeckStatistics().view(mixed)
    assert stats["cards"] == 5
    assert stats["upgraded"] == 2
    assert stats["upgradeable"] == 2
    assert stats["upgraded_pct"] == 40.0

    # CaseStatistics inherits stateless upgrade density directly in replay.
    replay_stats, _ = CaseStatistics(HarnessState(), mixed).view(mixed)
    assert replay_stats["upgraded"] == 2
    assert replay_stats["upgradeable"] == 2
    assert replay_stats["upgraded_pct"] == 40.0

    # Empty deck omits upgraded_pct.
    empty = observation()
    empty_stats, _ = DeckStatistics().view(empty)
    assert empty_stats["upgraded"] == 0
    assert empty_stats["upgradeable"] == 0
    assert "upgraded_pct" not in empty_stats
