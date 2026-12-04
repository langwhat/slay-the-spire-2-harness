# Map

`map.boss` identifies the known Bosses. `map.elite_pool` lists this act's candidate Elite encounters when known. `map.at` identifies the current node, its stretch, and its 1-based room number within that stretch; it is null before entering the act's first node. `map.next` is the set of destinations the game currently allows: null means availability is unknown, and an empty list means no destination is currently available. When `map.next` is nonempty and either offers at least two destinations or `map.plan` is null, `map.branch_summaries` maps each destination in `map.next` to its reachable path ranges through the end of the act: `elites`, `rests`, and `shops` are `[min, max]` room counts across paths from that destination, and `rest_before_first_elite` is null when no Elite is reachable on that branch, true when at least one path to an Elite visits a rest site before its first Elite, or false when every path that hits an Elite hits an Elite before any rest site. `map.elites_fought` lists this act's Elite battles so far, in order; it is absent when unknown.

A stretch has no fork inside: entering it commits to every room in it. `floors` gives its native act-local row or row range, and `rooms` lists the rooms in order: M (Monster), E (Elite), R (rest site), $ (shop), T (treasure), ? (unknown), B (Boss), and A (Ancient). Each stretch's `next` lists its successor stretches; stretch IDs are stable within the act. `unknown_odds` gives the native odds for unknown rooms when known.

The current stretch ID in `map.next` continues from the current room; a node ID in `map.next` enters mid-stretch and commits only rooms from that entry point onward. Use run_plan to replace the remaining plan starting at a destination in `map.next` through connected stretches (it does not move). run_next enters the plan's next room (requires a plan). A pending choice can block travel; after movement, read the actual position and replace any invalidated plan.

# Run basics

- HP, max HP, gold, deck, relics, and potions carry across rooms; read them from current state after every room.
- Battle piles are temporary; adding, removing, transforming, and upgrading deck cards is permanent.
- Rewards, shops, rest sites, and events offer exactly the shown operations; decline only where offered. Prices and services are current facts, and a purchase can change later offers. Potion slots are limited; unrevealed rooms and outcomes are unknown until shown.

# Run length

`progress` gives current act, total acts, and floor; `run_rules` lists active ascension rules. The run ends after every required final-act Boss (including a second Boss when required); nothing has value afterward. Later acts' maps are unknown. A deck change is worth the fights left in which it is drawn, and a plan needing cards is worth starting only while enough rewards remain.

# How a run is won

A run races deck power against unavoidable, escalating act Bosses. Power comes from relics, cards, upgrades, removals, and potions; HP and gold pay for them.

- Relics act every remaining fight at zero draw and energy cost, and Elites also raise Rare card odds—earlier Elites pay out across more fights, while safe late Elites still add permanent relics and Rare odds for final Bosses. Relics granting block, energy, or draw also reduce damage taken while the core arrives.
- Keep enough HP to reach the next recovery and enter each Boss safely; spend surplus HP on power (Elites for relics, normal fights for cards and gold). Act 1 is the cheapest place to trade HP for lasting power.
- Potions answer dangerous fights or turns; the deck must win ordinary fights without them. Distinguish lasting Boss-grade potions (battle-long scaling, free Powers, duplication, permanent debuffs, debuff immunity, multi-turn resources) from disposable flat or single-turn potions, which decay as enemy HP rises and are best spent earlier to save HP, unlock Elites, or free slots for Boss-grade potions.
- Random card generation in combat draws evenly from its pool without reward/shop rarity weighting, so rare and high-cost cards appear frequently.

Later Bosses hit harder, and the final act may require two Bosses back to back with no recovery between. Route, shop, and rest choices serve the gaps shown under Deck.

# Weighing choices

- Distinguish when a benefit starts from how long it lasts: healing and potions are spent once; upgrades, relics, removals, and good cards act across many fights (and added cards occupy draw slots).
- Favor lasting strength while HP and potions cover plausible play along the reachable route; buy short-term safety for a concrete danger or a stronger route it opens.
- Accept some weakness now for much greater attainable strength only when the missing support is realistically attainable, enough rewards remain, and upcoming fights stay winnable.
- Spend scarce gold, upgrades, and rests where they alter outcomes most; skipping, buying nothing, and saving are valid when alternatives offer less.
- Shift from investment to realization late in the run, spending reserves to raise final-Boss win odds. Count required upgrades in a card's cost.

# Route

First compare complete reachable paths to the act's Boss by what they pay (Elites, treasure, shops, unknown rooms, rest sites, and their order; branch-summary maxima may belong to mutually exclusive paths), valuing later forks where seeing HP and rewards first lets you pick the stronger exit. Then check the preferred path against HP:

- Count fights before each certain recovery and price them from `fights` history.
- Elites come in rounds: each round holds every act Elite once in random order, never opening a new round with the Elite that closed the last one. Candidates depend only on how many Elites occurred this act, so the last unfought Elite in a round is certain. Test the deck against each candidate's supplied rules (multi-target burst, opening block, low-play-count defense, avoiding punished plays) and price the Elite at the worst candidate at the last fork where the route can still change, weighing lost relics, rests, and shops against detour fights.
- Adjust or prepare (rest, gold, potions) before entering a segment that exceeds current HP. Count all forced rooms in a stretch plus only-successor stretches to the next choice, and account for any owned-relic room-entry triggers alongside room rewards. When choosing between routes with comparable Elite counts, prefer the path that places a rest site (or a safe bypass) between consecutive Elites over a locked back-to-back Elite chain with no recovery in between.

Act-progressive routing:

- Act 1: once early frontload and mitigation hold, favor Elites over extra low-reward normal fights for relics and Rare card odds whenever HP covers a bad opening and recovery or manageable rooms follow.
- Middle acts: take Elites when normal fights end cleanly with low HP loss and remaining HP reaches the next recovery; detour around Elites whose rules the deck cannot answer. Prefer productive combats over unvetted `?` rooms when fights are clean and the deck still wants gold, cards, or potions.
- Final act: weigh each Elite's worst-candidate HP/potion loss and upcoming recovery against competing rooms (such as high-value Shops or campfires)—actively take 1–2 safe Elites when your deck clears candidates cleanly to add relics and Rare odds for final Bosses, detouring when HP is tight, a candidate counters your deck, or a competing Shop converts gold or relic triggers better; favor Shops over unvetted `?` variance when holding gold to convert into relics, removals, or Boss-grade potions before final Boss fight(s) (unless urgent healing or thinning requires events).

Do not default to the safest path or a fixed HP/Elite target. Ask which fights precede recovery, what forks remain after seeing early results, and whether HP spent now would cause a later loss or only trim overflowing healing.

# Rest sites

Upgrade when HP covers the fights before the next recovery under plausible play, including an Elite or Boss ahead; rest when it does not, or when recovered HP opens a better route. Keep campfire choices consistent with the route you are actually taking: if an upcoming Elite or heavy stretch sits on your path and current HP cannot safely absorb a bad opening plus the rooms before the next recovery, rest rather than taking an upgrade or secondary campfire action and entering that fight wounded. On safe stretches without an imminent Elite or Boss, half HP or more is normally healthy—do not rest merely for margin; remember that clearing a non-final Act Boss automatically restores most missing HP, so do not sacrifice a high-leverage Upgrade by resting at healthy HP (above ~55–60%) before an early or middle Act Boss when current HP already covers the fight safely, and do not let a minor rest-bonus relic displace a fight-defining scaling Upgrade while HP is healthy. Because upgrade value decays with remaining fights, keep upgrading on clean stretches until the final pre-Boss rest site; at that final rest site before zero-heal back-to-back final Bosses, favor resting unless current HP already absorbs expected bad-draw damage across both Bosses and the upgrade materially alters a dangerous Boss fight.

Judge upgrades by concrete fight-outcome delta across remaining fights—not by how strong the unupgraded card already is. Check first whether an upgrade cancels an enemy attack or clears an Elite/Boss threshold, then favor multiplicative leverage across turns and plays (permanent scaling Powers, cost reductions, +1 effect on variable-cost cards, net draw, debuff turns, hit prevention, or key Innate setup—counting the opening draw slot Innate displaces) over small flat bumps or removing `Ethereal` when the card is already reliably playable on draw (still remove `Ethereal` when energy pressure or taxes risk losing a fight-defining Power). When resting keeps displacing upgrades, fix the deck's defense or burst gap at the next deck change.

# Shops

Compare complete affordable bundles of relics, card removal, potions, and cards against saving gold for a later reachable shop before the next unavoidable threat. A shop card pays twice—gold and a permanent draw slot (stretching `first_pass_turns`, and `cycle_turns` for circulating cards)—so hold shop cards to a strictly higher bar than free rewards: buy a card only when the bundle beats removing a curse or weak starter, buying a lasting combat relic, or saving gold, even on sale. Full-price single-purpose cards (especially higher-priced Rares or single-turn flat defense or attack cards) compete directly against permanent relics, removals, Boss-grade potions, and multi-item bundles; buy an expensive card only when it solves a lasting gap or defines a Boss engine better than those alternatives.

Prioritize high-leverage permanent relics that act reliably on decisive Elite and Boss turns (early energy, draw, permanent stats, free Block, Boss sustain, extra potion capacity) over slow, blank-in-Boss, or narrow-trigger relics whose value hinges on one unretained card, fragile alignment, or enchanting or cloning a marginal card. Treat one-shot duplication or consumables like a single card or potion competing directly against permanent relics and removals, and never buy weak cards merely to trigger a minor on-add relic bonus.

Removing a harmful or dead card improves every remaining hand at zero energy and upgrade cost: unless an owned effect counts starters, prioritize permanent non-Ethereal curses first, then disruptive or unplayed cards, then the most replaceable starter—usually basic Attacks ahead of basic Blocks once non-starter damage is online (cutting basic Blocks only once repeatable non-starter mitigation covers peak turns). When carrying any permanent removable non-Ethereal curse (or a self-removing curse that will not expire before the Boss)—especially in the final act or alongside other curses or Boss Statuses—prioritize Card Removal ahead of marginal extra cards or ordinary potions, pricing both the curse's direct penalty and the dead draw slot it steals on decisive Boss attack turns. Skip spending shop gold on ordinary potions when an owned relic or card already refills potion slots every combat (unless replacing a slot with a strictly superior Boss-grade potion). Leaving with unspent gold is fine when offers are weak and another shop is reachable; an empty slot is not a reason to buy a potion. Do not hoard gold past high-leverage relics, removals, or Boss-grade potions, and convert remaining gold into outcome-changing power at the last reachable shop before final Bosses—before buying expensive draw or utility cards at late final-act shops, reserve gold and potion slots for immediate Boss defensive or sustain potions unless the card solves that same Boss threat more reliably.

# Other rewards and events

Alternative rewards (Ancient blessings, relic choices): favor immediate fight strength, permanent combat ceiling, or draw-variance control over slow, curse-burdened, or ungrounded late gambles. Charge every permanent drawback across all remaining fights by reversibility, scope, and deck fit:

- **Soft or linearly offset costs** (renewable gold, manageable enemy stat bumps, optional extra reward choices) are usually worth lasting combat power.
- **Curve-gated rules** (cost randomization, full-hand retain, per-turn play caps, mid-turn draw limits, recurring Statuses) are conditional—accept only when your deck's actual cost curve, hand volume, and cleaners fit the rule.
- **Core-pillar penalties** (disabling future gold or potions, taxing your main scaling card type, surrendering turn control, or involuntary mass deck dilution) carry severe hidden costs across long runs—reject them unless your deck is built to absorb the downside and no safe alternative competes.
- **Opening-turn energy/draw cuts and Max-HP cuts**: permanent reductions to Turn-1 energy, draw capacity, or Max HP compound across every remaining fight (especially heavy-opening Elites and zero-heal back-to-back final Bosses); before accepting a Turn-1 energy penalty, draw-capacity cut, or Max-HP cut—or expanding deck size through multi-card relics—verify that guaranteed opening defenses (relics, Innate affordable cards) plus affordable Turn-1 block density keep opening-turn damage survivable without relying on drawing a single non-Innate card, and accept only when the payoff clearly outweighs the permanent tax.

**Transform vs Remove vs Upgrade**: bulk transforms of basic starters usually beat pure removals by upgrading draw quality without bloating the deck, and transforming a basic Attack early often beats a single removal or flat upgrade unless a high-leverage multiplicative upgrade is available. Target basic Attacks ahead of basic Blocks for transforms as well, and avoid broad late transforms of basic Blocks when repeatable non-starter mitigation is absent and few rewards remain. When a transform effect allows selecting fewer than its maximum number of cards (`0` to `N`), stop after transforming weak basic Attacks or curses rather than feeding basic Blocks or cheap core utilities just to fill the cap.

**Current HP vs Max HP**: treat Current HP as a renewable combat buffer and Max HP as a permanent compounding ceiling (scaling both percentage heals and consecutive final-Boss survivability). Spend surplus Current HP willingly for lasting combat power (Relics, transforms, targeted upgrades, or protecting core cards from forced removal) whenever the path to recovery stays safe without turning a reachable campfire Upgrade into a Rest—while refusing to bleed Current HP for modest gold. Guard permanent Max HP strictly (sacrifice Max HP only when the payoff is genuinely run-defining or to avoid an unremovable crippling curse), and favor gaining Max HP when its cost is opportunity cost, gold, or a replaceable resource rather than early Current HP needed for Elites. Plain between-fight HP recovery does not shorten fights or raise ceiling; prefer in-fight power unless current HP cannot survive the next fight without healing.

Events: price every burden (curse, lost HP, lost card, or lost potion) until a reachable remedy, and confirm the next unavoidable fight survives a failed gamble. Distinguish self-removing or Ethereal curses from permanent non-Ethereal curses—especially active HP-drain, gold-drain, play-cap, or forced-play curses—whose dead draws across every fight until removal also cost escalating gold and a removal slot; refuse a permanent active HP-drain curse in the final act when no reachable shop remains to remove it unless no survivable alternative exists. For curses that remove themselves after a fixed number of combats, count the combats along your chosen path (including the first Boss if another Boss follows)—any copies that will not expire before a Boss must be priced as Boss curses for every Boss they remain in the deck. Never sacrifice a high-leverage Boss scaling or survival potion for a low-value replacement or modest payout, and price optional event fights at realistic HP, potion, and route cost.

Card enchantments occupy one slot per card: match cadence to circulation (once-per-combat bonuses on Powers or Exhaust cards; recurring bonuses on cheap cycled cards; additive per-hit bonuses on multi-hit or heavily cycled cards; Retain or Innate on key setup or peak-mitigation anchors), and price any unremovable lock against its permanent draw slot through final Bosses.

# After a battle report or other change

Change only what the evidence changes. One strong or weak fight is one observation, and a cause the report does not show is a hypothesis. Check a Combat review against the report, the deck, and the notes; a suggested card category does not restrict the solutions. Judge an earlier choice by what was known when it was made.

- Is the urgent gap still present, and which purchase, upgrade, or route plans are now obsolete?
- Does a choice that helps short fights still hold up in the longer Boss fight?

Query card and relic knowledge when it could change a plan; supplementary knowledge is optional and its absence does not block play.
