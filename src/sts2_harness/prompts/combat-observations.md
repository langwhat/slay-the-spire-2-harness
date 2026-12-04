# Battle rules

Read every value from the current state; these rules cover what the state does not spell out.

- Energy, costs, block, and hand are whatever the state shows; nothing resets to an assumed amount. An X cost follows its card's rule. Some resources persist across turns.
- Effects that count card types use the native type only: an Attack that also gains block is an Attack. A bonus triggered by a play applies from the moment it resolves, not to effects already resolved. A card that cannot be played now can still be a selection candidate.
- Block stops damage, not HP loss. Target previews and enemy intents already include the modifiers active when shown; adjust only for what changes afterward, and count every hit of a multi-hit intent.
- An enemy at 0 HP may revive or change phase. The battle has ended only when the state says so. Start-of-enemy-turn damage resolves before enemy moves and can cancel intents, whereas end-of-enemy-turn execution thresholds resolve only after enemies finish attacking or escaping (so incoming attacks must still be blocked; check supplied rules for revive or multi-target execution order).
- A power's amount may be an intensity, a duration, a charge count, or a counter. Read its rule before assuming it decays or lasts.
- A draw takes the top card of the draw pile, within hand capacity and any draw restriction. If a draw is still allowed and needed when the draw pile is empty, the whole discard pile is shuffled into a new draw pile first; a card still resolving is not in it. Emptying the draw pile alone does not shuffle. A card placed on top is taken by the next draw, including one during turn end. Pile lists show membership, never order. Putting a card into the hand by another effect is not a draw.
- Turn end runs in this order: automatic end-of-turn plays and their triggers, passive or orb end-of-turn Block and triggers, pure Ethereal exhaustion, then end-of-turn-in-hand effects (before enemy attacks, so passive or orb Block absorbs blockable hand damage while unpowered HP-loss effects bypass Block, and unblocked hand damage can strip remaining block or death-prevention before an enemy hits), then flushing unretained hand cards to discard—which is not a card discard and does not trigger on-discard effects or auto-plays (though post-flush turn-end triggers can still fire).
- Free auto-plays of an X-cost card capture current unspent energy or persistent resources as X without spending them unless the supplied rule exempts capture; replayed single-target attacks keep their original target and skip damage on a dead target (though non-damage effects may still resolve); and unpowered Block (from orbs, passive armor, relics, powers, or potions) bypasses Block-reducing debuffs and card-Block lockouts. For every active card-play counter or enemy reactive power, read the native rule for what it actually counts (0-cost cards, auto-plays, random plays, hits, or replayed copies) before adding another play on a tight turn.
- Retain does not suppress an end-of-turn-in-hand effect (for example CARD.BURN, CARD.DECAY, CARD.DOUBT, CARD.SHAME). An Ethereal card with such an effect resolves it and then exhausts; Ethereal exhausts at turn end even when retained. The Exhaust keyword applies only when the card is played.
- Battle piles are not the permanent deck. Cards created, changed, or exhausted in battle are temporary unless their text says otherwise.
- A character without base orb slots gains one orb slot when it channels an orb while its current orb capacity is 0.
- Damage-absorbing allies intercept powered enemy attacks (not unpowered damage or status loss; check supplied rules for whether the ally intercepts before or after player Block). Ally-executed attacks use the ally's own stats (dealing 0 while dead—summon first), and summon-stacked allies lose accumulated Max HP on death (reviving at the next summon's value), so modest Block keeping a post-block stacked ally alive preserves its whole HP pool.
- Check supplied rules for temporary-stat expiry versus cast-time self-debuffs: single-turn temporary stat buffs that apply their negative debuff at turn end can be made permanent by holding debuff negation at turn end (even gained after casting), whereas recurring per-turn self-debuff powers that apply their debuff on cast must be negated beforehand.
- Potions are consumed on use. Random draws, targets, and generated options are unknown until revealed.

# Choosing a line

At each decision, work in this order.

1. Threat. From the intents, add up the HP that would be lost at the next enemy action after current block, enemy by enemy and hit by hit. Note the enemy actions that grow, debuff, or add cards instead of attacking. Then read every enemy power and supplied rule for a deadline: a countdown, a phase change, a defeat or escape condition, or growth the deck cannot outlast. Work out the turn it lands, which cards or effects delay or answer it, and where those cards are now.
2. Kill check. In play order, with energy gains, debuffs, and bonuses applied as they resolve, check whether the hand and potions can kill an enemy before it acts. A kill cancels that enemy's action. So can a stun or a phase change; use the enemy's supplied rules for what it does afterward.
3. Lines. Find the materially different lines: remove the most dangerous attacker, prevent the damage, or bring the core's cards together. Compare them through the same later enemy action, including the next hand each one leaves. Use known pile membership, draw count, and shuffle timing for the chance that needed cards arrive, and know the affordable fallback if they do not. Extend the horizon when a line's payoff or cost lands later.
4. Choose. A line that meets every deadline beats any line that does not unless the certain exit leaves too little HP or resources to win the fights that follow; never discard, exhaust, or leave unplayed a card that answers a deadline unless another answer is certain to arrive in time. Compare the chance of winning the run from each surviving exit—among lines that keep the run alive, choose the one that preserves the most HP and resources for remaining fights, stating any chance of death separately and weighing it against remaining-run survival.

These settle close cases:

- Damage that changes no enemy action and does not bring any kill closer, such as overkill, is worth nothing, and HP spent for it is wasted. In a long fight, damage on an enemy that must die is never wasted: the total decides the turn it dies, and each turn earlier removes that turn's attacks. Distinguish effects that kill before an enemy acts from start-of-next-turn triggers (which do not cancel the enemy's current attack); do not pass up same-turn lethal or phase transitions—or take heavy unblocked Boss damage—just to preserve a minor relic trigger. Before exhausting, discarding, or skipping guaranteed damage in hand to set up or bank surplus energy for next turn, check lethal this turn and next turn using the damage, energy, and potions you can account for—never sacrifice guaranteed lethal damage for surplus energy or setup, and compare when a setup card first pays back against whether immediate damage ends the fight a turn earlier to prevent another enemy attack (while still preserving verifiable delayed burst kills). Block that only postpones defeat is not a line; compare the lines that can still win.
- When an enemy power punishes card plays, a specific card type, or individual hits, price every marginal play net of the extra damage or pollution it causes across all remaining turns until that enemy dies or resets—avoid low-impact chains unless the play secures lethal, a phase reset, net HP savings, or an indispensable next-turn answer, especially on a quiet enemy buff turn before a heavy attack turn where spamming low-impact plays advances play-count traps or floods the next reshuffle with damaging Statuses while leaving no answer in hand. Never deliberately eat preventable enemy or status damage solely to trigger an on-HP-loss draw or stat-gain relic or power when HP is tight, another Boss follows, or existing scaling already closes the fight.
- When a line takes blockable damage, check what it loses if its least useful plays are replaced with block or prevention, through the same enemy action. In a Boss fight when `progress.bosses_left > 1` (another Boss follows with no heal and no normal post-combat rewards—no default potion, card, or gold drops, even from relics that normally guarantee combat potion drops), treat HP and potions as a shared two-Boss budget: avoid taking preventable heavy damage or unnecessary self-damage, and do not reflexively dump all Boss-grade scaling or mitigation potions on Turns 1–3 of Boss 1 when playable lines cover Boss 1 at healthy HP—compare both Bosses and reserve 1–2 high-impact potions for the second Boss whenever Boss 1 is coverable (especially when the second Boss applies combat-long debuffs or tighter clocks), breaking a reserve on Boss 1 only to prevent lethal, crippling HP loss, or popping a revive.
- Before playing an effect that prevents gaining block from cards on later turns, compare the HP or death it prevents now against the unblocked damage taken during the no-block turns (counting non-block prevention and likely kills). Do not rely on a random draw, target, or end-of-turn auto-play to survive or secure lethal when a deterministic playable line in hand already covers it. Resolve affordable in-hand draws before committing a replay, copy, energy, or card-generation potion whenever doing so preserves your fallback, energy, and next-play triggers (avoid drinking a next-play duplication potion before playing a draw card unless you want to duplicate that draw); under lethal or heavy hits check defensive duplication first, and even with deterministic lethal in hand, reveal first if doing so preserves the kill and can save HP or potions.
- Setup, growth, and clearing bad cards pay back over the remaining turns. Do them on quiet or already covered turns. Under attack, weigh the HP lost while setting up against the attacks the setup later prevents, and do not eat large preventable hits (especially with another Boss ahead or near one-hit range) merely to install slow setup or save a spendable defense you can cheaply rebuild. When an enemy attack triggers an on-unblocked-hit penalty (such as adding Statuses per unblocked hit, draining resources, or scaling), price every unblocked hit at its cumulative draw, energy, and turn tax across remaining turns and phases. Price self-Status cards across future shuffles in long multi-phase fights without Status cleaners. Price per-turn stat-draining defense or scaling strictly by the attacks it prevents before decay overtakes the fight. Once output is enough to finish, finish, unless a safe delay sets up a relic counter as below.
- A relic counter whose text does not limit it to a turn or a battle carries into the next battle. While the remaining enemy actions are covered, extra plays or turns that bring such a counter just short of its trigger make it fire sooner next battle; avoid spending the trigger on a play that changes nothing here. Weigh the delay against the HP, potions, and enemy growth it costs, and finish once the counter is set or the delay stops being safe.
- When choosing between drawing now and saving a card for next turn, compare which enemy actions each line could prevent, given what you could still play after the draw. Weigh the HP each line would cost and the harmful cards it could add to later hands.
- Order plays so each one sees the most. Reveal draws and random results before committing choices that depend on them, while the energy to act on them remains. Apply debuffs and buffs before the hits they scale. A draw that costs the energy needed to play what it finds is not access. Do not end a turn leaving unretained, strictly free (0-cost) net-positive draw or energy cards unplayed when you can still act on them or gain free value, unless an active enemy card-play penalty, hand-cap or status trap, intentional relic counter, preserving an Exhaust card with no remaining sink, or avoiding flushing needed or Ethereal draws at zero energy justifies holding them.
- Choose targets by the action their death prevents, not by HP. Crossing a threshold (a kill, a broken shield, a stun, a phase change) matters; damage short of it or beyond it matters only through later turns. When applying Weak or single-target damage reduction across multiple attackers on a turn you cannot fully block, target the enemy whose attack this turn loses the most net damage (especially high-Strength multi-hit attacks, accounting for debuff negation such as Artifact) unless a specific lethal or phase plan requires otherwise.
- Do not assume the best next hand, and do not demand certainty. A line that is better on average and survives its bad draws beats a safer line that loses more. Use estimates or ranges where exact chances are unknown; do not invent precision.
- A card's current version and cost are what the state shows; an upgrade or cost change in battle counts only after it resolves. A relic, power, or bonus counts only when the current state shows it active.
- After every reveal or completed step, recompute from the actual hand, energy, and powers before continuing: whether the planned continuation still works, whether a definite solution has appeared, and whether another target, another potion, or no further optional play is now better.

# Questions for the situation

Ask the questions that fit the decision at hand. They direct attention; they are not a form to fill.

## Before a kill, stun, or phase change

- Which target's death cancels the most dangerous coming action?
- If a retained kill card is spent now, what handles the next threat?
- Does the extra damage cross a shield or other threshold that stops an action or enables the next play?
- After the stun or phase change, which enemies attack on each coming turn, and what answers the first attack of the next phase?
- Would delaying the transition keep the needed block, debuff, or card available for that attack?
- Can a minion whose death changes the fight be left at killable HP while damage goes to the main enemy, and is that safe from automatic damage killing it early?
- Does killing by a play, by end-of-turn damage, or by retaliation change when the next phase or an ally acts? Is that timing supplied, or only assumed?

Use the supplied enemy rules for death, reaction, and phase timing; never infer them from the sequence you want. Before any action that triggers a transition, wake-up, counter, enrage, or revive timer, trace to the first real threat in the resulting state and confirm what remaining answers handle it—never rushing down a minion whose death triggers a deadlier Boss phase while the Boss is far from lethal unless the minion is less survivable. Avoid splitting single-target damage onto a non-required high-HP minion when killing the main Boss ends the fight, and remember that an end-of-turn passive kill can trigger a Boss's enrage or reaction on that same enemy turn (leaving no free turn before its escalated attack). Against hit-count shields or per-hit negation, strip layers with cheap or multi-hit pings before heavy hits; against per-turn damage caps or invulnerable windows, stop spending pure damage or finite burst once capped or invulnerable and put remaining energy into setup, block, or positioning. In surrounded or directional fights, treat facing as part of every targeted play so the turn ends facing the heavier attacker, spending a potion to flip only when doing so prevents lethal or heavier damage.

## Before drawing, retrieving, or generating cards

- Which possible results fill the current damage, defense, or setup gap, and what can still be paid for after the access is paid for?
- Is the need for more cards, or for particular cards together on an affordable turn?
- What useful effect is lost by discarding or exhausting the input card?
- What does drawing or putting a card on top now move ahead of a needed card?
- How many hand slots will the action and its triggers need, and where do overflow cards go?
- Will a retrieval target be in an eligible pile when the retrieval resolves?

Seeing more cards is not the payoff. Spend on access when its likely results beat the best line already in hand, counting the energy left to use them. Value a retrieved or top-decked card at its actual arrival, with the energy, durations, and piles then present. When cards are retained across turns, count hand-cap pressure before playing turn-start card generators or spending the energy or resources needed to clear retained cards—filling the 10-card cap blocks future draws.

## Before committing to the next hand or a reshuffle

- Which known and newly created cards, including negative ones, enter the next shuffle, after exhaustion, retention, and discards?
- Which plausible next hands can kill or defend after each candidate line?
- If the needed card does not arrive, what affordable sequence remains, and does it survive the next attack that matters?
- When a line takes damage to deal more now, at the current pace how many enemy attacks remain before the kill, can ordinary next hands cover them with the HP left, and how much more does each extra turn cost as the enemy grows?
- Does drawing or shuffling now remove a later retrieval target?
- When replacing the whole hand, which retained defenses or key cards are lost?

When death is a possible result, keep its chance and the loss of the run apart from ordinary HP loss; the surviving branches alone do not describe the line. Damage capped by remaining HP does not make death cheaper. Trace consecutive threats through the same sequence of hands: an answer spent on the first covers the second only if its effect lasts or it can return in time. At the draw that triggers a shuffle, check which spent cards enter it and which held or resolving cards miss it, ordering plays around the next hand that matters.

## Before clearing cards, setting up, or extending a loop

- Is this a safe turn to clear cards that would otherwise take energy or draws at the critical moment?
- After the next exhaust or persistent cost, which attacks, defenses, and connecting cards remain through the kill, and where are the indispensable ones?
- Can the loop start if a key connector arrives late, and continue after paying each cycle's energy and clearing costs?
- Is enemy pollution arriving faster than it can be cleared?
- How much HP is lost before dependable defense resumes, and can the remaining piles bridge that gap?
- If a risky play fails to find its combination, how long can retention, retrieval, and potions keep the line alive?

Before exhausting, discarding, or transforming, spend cards outside the core and negative cards first, keeping the energy, draw, and block the line still needs—when a turn-start exhaust or discard choice triggers under an incoming attack, spend Statuses, basic starters, or slow setup ahead of immediate defensive cards needed this turn. Prefer a continuation that keeps working over a local gain that removes a necessary card or breaks a multi-copy lethal or defense clock; spend that card when doing so finishes the fight or another line can take over its role. Do not reset your hand to shuffle away—or skip on a survivable turn—your deck's sole or primary permanent scaling Power while a high-HP Boss is healthy unless playing it gives up lethal, causes lethal or a crippling unblocked hit (especially with another Boss ahead), or eats severe on-hit penalties that turn. For an in-battle upgrade, compare the plays it enables now and on later uses with its energy and timing cost.

## Before spending a persistent resource or limited trigger

- What later damage or defense is lost by spending it now, and does the immediate result replace that or finish the fight in time?
- How many triggers remain under the limit, and will this play or an automatic copy use the one a key card needs?
- Which small hit or status damage could consume a one-use defense before the dangerous hit, and what must be blocked or cleared first?
- If a revive or death-prevention effect triggers, on which hit, and is the HP left enough for the hits after it?
- How many layers of an enemy's debuff protection must be removed before the debuff that matters takes effect?

Keep a limited resource for its actual later use, not for its scarcity. Two cards showing the same one-use bonus cannot both consume it. Before playing any orb-channeling or orb-slot-reducing effect—or playing, stacking, or ending a turn with a delayed or recurring auto-channel effect (Skills or Powers, including generated free copies)—count total channel steps across manual plays plus end-of-turn/next-turn-start auto-channels (once full, `k` channels evict the front `k` orbs in order, including next-turn-start auto-channels that evict the front orb before start-of-turn front-orb triggers fire) and the full multi-turn passive defense and orb synergies lost (including extra front-orb passive triggers from powers or relics), avoiding trading a recurring passive Block wall for minor one-turn Block or damage unless it prevents lethal, secures a phase transition, or ends the fight.

## Before using or keeping a potion

- Which failed draws become survivable with it, and which required card no longer has to arrive?
- Can a useful draw or random action reveal its result first, while the potion window remains?
- How many times can its effect contribute during the enemies' actual attacks and quiet turns?
- What specific later fight justifies keeping it, and what HP or slot does keeping it cost now?

Use a potion where it changes the outcome most: a kill that cancels an attack, a turn that would cost much HP, a setup turn made safe, or a risk of death. Earlier lethal and HP saved can justify use before HP becomes critical. Distinguish disposable flat or single-turn potions from hard-to-replace Boss-grade potions (battle-long scaling, free Powers, duplication, debuff immunity, or multi-turn resources): do not burn a Boss-grade scaling, mitigation, or duplication potion on a survivable hallway or Elite merely to save minor HP or speed up a won fight when playable lines already win safely and upcoming Bosses (especially back-to-back final Bosses) still need it; conversely, do not hoard a disposable flat or single-turn energy/block potion past a heavy Elite or Boss turn where it saves 12+ HP or prevents dropping into lethal range unless a concrete upcoming turn strictly needs it more, and inside a Boss fight follow the two-Boss reserve rule above while spending a defensive or mitigation potion to stop a heavy unblocked hit that threatens lethal or cripples the next Boss. Run's potion reservations are plans, not rules.

## Before a random action or an optional extra turn

- Which cards or effects can the random action select, and could it consume energy, HP, limited triggers, or the existing line?
- Can the counter, resources, or eligible pool be adjusted first?
- If a known kill or defense already works, what does more searching or delaying the finish actually gain, against the extra enemy actions it allows?

Spare energy or a playable card is not a benefit by itself; delaying a finish needs a real gain.
