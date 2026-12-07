#!/usr/bin/env python3
"""Compact, session-deduplicated CLI client for the STS2 Harness external HTTP backend.

Uses only the Python 3 standard library. Emits concise factual views of RawResult
responses while preserving actionable refs, dynamic numbers, previews, modifiers,
and changes. Pass --session <id> to deduplicate unchanged rules, descriptions,
relics, potions, non-hand combat piles, deck entries, and act map topology within
a conversation; pass --full to print a full compact snapshot and reset the delta
baseline for that session.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple, cast

DEFAULT_URL = os.environ.get("STS2_TOOL_URL", "http://127.0.0.1:17878")
DEFAULT_SESSION = os.environ.get("STS2_SESSION") or None
DEFAULT_MAX_BYTES = 14000
ROTATE_CALL_THRESHOLD = 48
RUN_ROTATE_CALL_THRESHOLD = 60
RUN_NOTES_CORE_MAX_ITEMS = 5
RUN_NOTES_PLAN_MAX_CHARS = 300
TAIL_GUARD_EXTRA_CALLS = 8
COMBAT_HAND_STALE_TURNS = 6
_GLORY_ACT_ID = "ACT.GLORY"
_ARCHITECT_EVENT_ID = "EVENT.THE_ARCHITECT"
_NATIVE_DEF_ID_RE = re.compile(r"[A-Z][A-Z0-9_]*\.[A-Z0-9_]+")
JsonObj = dict[str, object]
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class BudgetTooSmallError(ValueError):
    """Raised when --max-bytes is smaller than the minimal output receipt."""


def _str(value: object) -> str:
    return "" if value is None else str(value)


def _int(value: object, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value)
        except ValueError:
            return default
    return default


def _opt_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    return None


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes", "on")


def _env_optional_int(name: str) -> int | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return -1


def _env_relay_calls() -> int | None:
    return _env_optional_int("STS2_RELAY_CALLS")


def _env_max_bytes() -> int | None:
    raw = os.environ.get("STS2_MAX_BYTES", "").strip()
    if not raw:
        return DEFAULT_MAX_BYTES
    if raw.lower() in ("0", "none", "off", "false"):
        return None
    try:
        return int(raw)
    except ValueError:
        return -1


def _map_row(pos: str) -> int | None:
    if not pos.startswith("map:"):
        return None
    parts = pos.split(":")
    if len(parts) != 3:
        return None
    try:
        return int(parts[1])
    except ValueError:
        return None


def _as_dict(value: object) -> JsonObj:
    if not isinstance(value, dict):
        return {}
    raw = cast(dict[object, object], value)
    return {str(k): v for k, v in raw.items()}


def _as_list(value: object) -> list[object]:
    if not isinstance(value, list):
        return []
    return list(cast(list[object], value))


def _hash(obj: object) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _one_line(text: object) -> str:
    if not isinstance(text, str):
        return ""
    return " ".join(text.split())


def _cache_path(session: str) -> Path:
    # Use raw_ only for lowercase ASCII so case-insensitive filesystems (macOS APFS)
    # cannot alias distinct names like "Game" and "game".
    if re.fullmatch(r"[a-z0-9._-]{1,64}", session):
        return Path(tempfile.gettempdir()) / f"sts2_cli_session_raw_{session}.json"
    safe = re.sub(r"[^a-z0-9._-]", "_", session.lower())[:48]
    digest = hashlib.sha256(session.encode("utf-8")).hexdigest()[:16]
    return Path(tempfile.gettempdir()) / f"sts2_cli_session_enc_{safe}_{digest}.json"


_DEFAULT_CACHE_PATH = _cache_path


def _cache_path_for(session: str, url: str = "") -> Path:
    if url and _cache_path is _DEFAULT_CACHE_PATH:
        url_digest = hashlib.sha256(url.rstrip("/").encode("utf-8")).hexdigest()[:10]
        return _cache_path(f"{session}__{url_digest}")
    return _cache_path(session)


def _load_cache(session: str | None, *, url: str = "") -> JsonObj:
    if not session:
        return {}
    path = _cache_path_for(session, url)
    if not path.exists():
        return {}
    try:
        loaded: object = json.loads(path.read_text(encoding="utf-8"))
        return _as_dict(loaded)
    except (OSError, json.JSONDecodeError):
        return {}


def _save_cache(session: str | None, cache: JsonObj, *, url: str = "") -> None:
    if not session:
        return
    path = _cache_path_for(session, url)
    tmp_path: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=path.parent,
        )
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(cache, handle, ensure_ascii=False)
        os.replace(tmp_path, path)
        tmp_path = None
    except OSError:
        pass
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def _send_request(req: urllib.request.Request, *, timeout: int = 300) -> tuple[int, str]:
    host = (urllib.parse.urlparse(req.full_url).hostname or "").lower()
    opener = _NO_PROXY_OPENER if host in ("127.0.0.1", "localhost", "::1") else None
    try:
        resp = (
            opener.open(req, timeout=timeout)
            if opener is not None
            else urllib.request.urlopen(req, timeout=timeout)
        )
        with resp:
            status = _int(getattr(resp, "status", 200), 200)
            return status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        return err.code, err.read().decode("utf-8", errors="replace")
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as err:
        detail = getattr(err, "reason", err)
        return 0, f"Connection error: {detail}"


def _http_get(url: str) -> tuple[int, str]:
    return _send_request(urllib.request.Request(url, method="GET"))


def _http_post(url: str, body: str) -> tuple[int, str]:
    req = urllib.request.Request(
        url,
        data=body.encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    return _send_request(req)


def _fmt_cost(cost: object) -> str:
    d = _as_dict(cost)
    if not d:
        return ""
    parts: list[str] = []
    for k, v in d.items():
        if k != "energy" and v == "none":
            continue
        if k == "energy" and ((isinstance(v, int) and not isinstance(v, bool)) or v == "X"):
            parts.append(f"{v}E")
        elif k == "stars" and ((isinstance(v, int) and not isinstance(v, bool)) or v == "X"):
            parts.append(f"{v}S")
        else:
            parts.append(f"{k}={v}")
    if not parts:
        parts = [f"{k}={v}" for k, v in d.items()]
    return ",".join(parts)


def _is_shorthand_cost(cost_s: str) -> bool:
    return bool(cost_s) and all(
        part.endswith(("E", "S")) and "=" not in part for part in cost_s.split(",")
    )


_CARD_TYPE_SHORT: dict[str, str] = {
    "attack": "A",
    "skill": "S",
    "power": "P",
    "curse": "C",
    "status": "St",
}


def _fmt_compact_card_type(card_type: object) -> str:
    return _CARD_TYPE_SHORT.get(_str(card_type).lower(), "?")


def _fmt_compact_cost(entry: JsonObj) -> str:
    kws = {_str(k).lower() for k in _as_list(entry.get("keywords"))}
    if "unplayable" in kws:
        return "-"
    d = _as_dict(entry.get("cost"))
    energy = d.get("energy")
    stars = d.get("stars")
    has_energy = (
        isinstance(energy, int) and not isinstance(energy, bool) and energy >= 0
    ) or energy == "X"
    has_stars = (
        isinstance(stars, int) and not isinstance(stars, bool) and stars > 0
    ) or stars == "X"
    parts: list[str] = []
    if has_energy and not (energy == 0 and has_stars):
        parts.append(f"{energy}E")
    if has_stars:
        parts.append(f"{stars}S")
    return "+".join(parts) if parts else "-"


def _fmt_compact_modifier(mod: object, *, prefix: str = "") -> str:
    m = _as_dict(mod)
    if not m:
        return ""
    name = _str(m.get("name"))
    did = _str(m.get("definition_id"))
    amt = m.get("amount")
    status = m.get("status")
    base = f"{name}({did})" if name and did and name != did else (name or did)
    if not base:
        return ""
    if amt is not None:
        base += f"={amt}"
    status_s = _str(status)
    if status_s and status_s != "normal":
        base += f",{status_s}"
    return f"{prefix}{base}"


def _fmt_compact_deck_entry(ref0: str, ce0: JsonObj, count: int) -> str:
    did0 = _str(ce0.get("definition_id"))
    name0 = _str(ce0.get("name")) or did0 or ref0
    up0 = ce0.get("upgrades")
    up0_s = f"+{up0}" if isinstance(up0, int) and not isinstance(up0, bool) and up0 > 0 else ""
    cnt_s = f"{count}x " if count > 1 else ""
    cost_s = _fmt_compact_cost(ce0)
    ctype_s = _fmt_compact_card_type(ce0.get("card_type"))
    meta_parts = [p for p in (did0, cost_s, ctype_s) if p]
    meta_s = f"({','.join(meta_parts)})" if meta_parts else ""
    mods = [
        x
        for x in (
            _fmt_compact_modifier(ce0.get("enchantment")),
            _fmt_compact_modifier(ce0.get("affliction"), prefix="aff:"),
        )
        if x
    ]
    mod_s = f"[{';'.join(mods)}]" if mods else ""
    return f"{cnt_s}{name0}{up0_s}{meta_s}{mod_s}"


def _fmt_powers(powers: object) -> str:
    items = _as_list(powers)
    if not items:
        return ""
    out: list[str] = []
    for raw in items:
        p = _as_dict(raw)
        name = _str(p.get("name"))
        did = _str(p.get("definition_id"))
        disp = p.get("display_amount")
        amt = p.get("amount")
        if disp is not None:
            if "amount" in p and amt != disp:
                suffix = f"={disp}(amt={amt})"
            else:
                suffix = f"={disp}"
        elif "amount" in p:
            suffix = f"={amt}"
        else:
            suffix = ""
        out.append(f"{name}({did}){suffix}")
    return ", ".join(out)


_BOILERPLATE_INTENT_TYPES = frozenset({"attack", "defend", "stun", "sleep"})


def _fmt_intents(intents: object) -> str:
    items = _as_list(intents)
    if not items:
        return "none"
    out: list[str] = []
    for raw in items:
        it = _as_dict(raw)
        t = _str(it.get("type"))
        if t == "unknown":
            out.append("unknown")
            continue
        dmg = it.get("damage_per_hit")
        hits = it.get("hits")
        amt = it.get("amount")
        desc = _one_line(it.get("description"))
        pieces = [t]
        if dmg is not None:
            if "hits" in it and hits is None:
                pieces.append(f"{dmg}x?")
            elif hits is not None and hits != 1:
                pieces.append(f"{dmg}x{hits}")
            else:
                pieces.append(f"{dmg}")
        elif amt is not None:
            pieces.append(f"amt={amt}")
        t_lower = t.lower()
        omit_desc = t_lower in _BOILERPLATE_INTENT_TYPES and (
            t_lower != "attack" or dmg is not None
        )
        if desc and not omit_desc:
            pieces.append(f'"{desc}"')
        out.append(" ".join(pieces))
    return "; ".join(out)


def _fmt_modifier(label: str, mod: object, mod_text: object) -> str:
    m = _as_dict(mod)
    if not m:
        return ""
    name = _str(m.get("name"))
    did = _str(m.get("definition_id"))
    amt = m.get("amount")
    status = m.get("status")
    parts = [f"{label}:{name}({did})"]
    if amt is not None:
        parts.append(f"amt={amt}")
    if status is not None:
        parts.append(f"status={status}")
    txt = _one_line(mod_text)
    if txt:
        parts.append(f"[{txt}]")
    return " ".join(parts)


def _modifier_sig(mod: object) -> str:
    m = _as_dict(mod)
    if not m:
        return ""
    return f"{m.get('definition_id')}:{m.get('amount')}:{m.get('status')}"


def _card_key(entry: JsonObj, desc: object = None) -> str:
    did = _str(entry.get("definition_id"))
    up = entry.get("upgrades")
    key = did
    if isinstance(up, int) and up > 0:
        key += f"+{up}"
    ench = _modifier_sig(entry.get("enchantment"))
    aff = _modifier_sig(entry.get("affliction"))
    if ench:
        key += f"|E:{ench}"
    if aff:
        key += f"|A:{aff}"
    cost_s = _fmt_cost(entry.get("cost"))
    if cost_s:
        key += f"|C:{cost_s}"
    if entry.get("is_sly_this_turn") is True:
        key += "|SLY"
    txt = _one_line(desc)
    if txt:
        key += f"|T:{_hash(txt)[:8]}"
    return key


def _card_def_key(entry: JsonObj) -> str:
    did = _str(entry.get("definition_id"))
    up = entry.get("upgrades")
    key = did
    if isinstance(up, int) and up > 0:
        key += f"+{up}"
    ench = _modifier_sig(entry.get("enchantment"))
    aff = _modifier_sig(entry.get("affliction"))
    if ench:
        key += f"|E:{ench}"
    if aff:
        key += f"|A:{aff}"
    return key


def _fmt_upgrade_entry(up: object) -> str:
    u = _as_dict(up)
    status = _str(u.get("status"))
    if status != "available":
        return f"upgrade={status}" if status else ""
    c = _as_dict(u.get("card"))
    name = _str(c.get("name"))
    cost = _fmt_cost(c.get("cost"))
    kws = ",".join(_str(k) for k in _as_list(c.get("keywords")))
    txt = _one_line(c.get("text"))
    parts = [f"upgrade->{name}"]
    if cost:
        parts.append(f"cost({cost})")
    if kws:
        parts.append(f"kw({kws})")
    if txt:
        parts.append(f'"{txt}"')
    return " ".join(parts)


def _fmt_card_line(
    ref: str,
    entry: JsonObj,
    desc: object,
    mod_desc: JsonObj,
    upgrade: object,
    seen_defs: JsonObj,
    *,
    show_upgrade: bool = False,
    force_text: bool = False,
    omit_text: bool = False,
    no_impaled_arrow: bool = False,
    wither_status_draw_loop: bool = False,
) -> str:
    name = _str(entry.get("name"))
    did = _str(entry.get("definition_id"))
    up = entry.get("upgrades")
    up_tag = f"+{up}" if isinstance(up, int) and up > 0 else ""
    ctype = _str(entry.get("card_type"))
    rarity = _str(entry.get("rarity"))
    cost = _fmt_cost(entry.get("cost"))
    base_cost = _fmt_cost(entry.get("cost_without_global_effects"))
    playable = entry.get("playable")

    parts = [f"{ref} | {name}{up_tag} ({did})"]
    meta: list[str] = []
    if ctype:
        meta.append(ctype)
    if rarity and rarity not in ("basic", "common"):
        meta.append(rarity)
    if cost:
        meta.append(cost if _is_shorthand_cost(cost) else f"cost({cost})")
    if base_cost and base_cost != cost:
        meta.append(f"local_cost({base_cost})")
    if playable is False:
        meta.append("UNPLAYABLE")
    elif playable is None and "playable" in entry:
        meta.append("playable=unknown")
    if entry.get("should_retain_this_turn"):
        meta.append("RETAIN_THIS_TURN")
    if entry.get("exhaust_on_next_play"):
        meta.append("EXHAUST_NEXT")
    if entry.get("has_turn_end_in_hand_effect"):
        meta.append("TURN_END_EFFECT")
    if entry.get("is_sly_this_turn") is True:
        meta.append("SLY_THIS_TURN")
    if entry.get("needs_target") is True:
        meta.append("NEEDS_TARGET")
    if entry.get("is_upgradable") is False and show_upgrade:
        meta.append("not_upgradable")
    if entry.get("is_removable") is False:
        meta.append("unremovable")
    kws = _as_list(entry.get("keywords"))
    if kws:
        meta.append("kw(" + ",".join(_str(k) for k in kws) + ")")
    lkws_raw = entry.get("local_keywords")
    if isinstance(lkws_raw, list):
        lkws = _as_list(cast(object, lkws_raw))
        if lkws != kws:
            meta.append("local_kw(" + ",".join(_str(k) for k in lkws) + ")")
    if meta:
        parts.append("[" + " ".join(meta) + "]")

    ench_s = _fmt_modifier("ench", entry.get("enchantment"), mod_desc.get("enchantment"))
    aff_s = _fmt_modifier("aff", entry.get("affliction"), mod_desc.get("affliction"))
    if ench_s:
        parts.append(ench_s)
    if aff_s:
        parts.append(aff_s)

    txt = _one_line(desc)
    dkey = _card_def_key(entry)
    if txt:
        if not omit_text and (force_text or seen_defs.get(dkey) != txt):
            parts.append(f'"{txt}"')
            seen_defs[dkey] = txt
    elif desc is None:
        parts.append("text=null")

    previews = _as_list(entry.get("previews"))
    if previews:
        prev_strs: list[str] = []
        for pr in previews:
            pd = _as_dict(pr)
            ptxt = _one_line(pd.get("text"))
            if ptxt != txt:
                prev_strs.append(f'{pd.get("target")}->"{ptxt}"')
        if prev_strs:
            parts.append("previews{" + "; ".join(prev_strs) + "}")

    if entry.get("blocked_by_no_retrieved_arrow") is True:
        parts.append("[NO_RETRIEVED_ARROW: 0_DMG]")
    if no_impaled_arrow:
        parts.append("[NO_IMPALED_ARROW: 0_EFFECT]")
    if wither_status_draw_loop:
        parts.append("[STATUS_DRAW_TRIGGER: CARD.WITHER]")

    if show_upgrade and upgrade is not None:
        us = _fmt_upgrade_entry(upgrade)
        if us:
            parts.append("| " + us)

    return " ".join(parts)


def _fmt_hp(obj: JsonObj) -> str:
    hpd = obj.get("hp_display")
    hp = obj.get("hp")
    max_hp = obj.get("max_hp")
    if hpd in (None, "numeric"):
        return f"{hp}/{max_hp}"
    if hp is not None and max_hp is not None:
        return f"{hp}/{max_hp}({hpd})"
    return f"{hpd}"


def _fmt_end_turn_preview(preview: JsonObj) -> str:
    certainty = _str(preview.get("certainty")) or "unknown"
    bits = [
        certainty,
        f"incoming={preview.get('incoming_attack_damage')}",
        f"block_before_enemies={preview.get('block_before_enemies')}",
    ]
    for key, label in (
        ("hand_self_damage", "hand_self"),
        ("other_self_damage", "other_self"),
        ("osty_hp_loss", "osty_loss"),
    ):
        val = preview.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            bits.append(f"{label}={val}")
    bits.append(f"hp_loss={preview.get('player_hp_loss')}")
    hp_after_raw = preview.get("player_hp_after")
    bits.append(f"hp_after={hp_after_raw}")
    next_start_self = _opt_int(preview.get("next_turn_start_self_damage"))
    if next_start_self is not None and next_start_self > 0:
        hp_after_int = _opt_int(hp_after_raw)
        if hp_after_int is not None:
            bits.append(
                f"next_turn_start_self={next_start_self} "
                f"post_start_hp={max(0, hp_after_int - next_start_self)}"
            )
            if hp_after_int > 0 and hp_after_int <= next_start_self:
                bits.append("NEXT_START_LETHAL!")
        else:
            bits.append(f"next_turn_start_self={next_start_self}")
    retained = preview.get("retained_block")
    if isinstance(retained, int) and not isinstance(retained, bool) and retained > 0:
        bits.append(f"retained_block={retained}")
    lethal = preview.get("lethal")
    if isinstance(lethal, bool):
        bits.append(f"lethal={'true' if lethal else 'false'}")
    factors = [_one_line(f) for f in _as_list(preview.get("uncertain_factors")) if _one_line(f)]
    if factors:
        bits.append("uncertain=[" + "; ".join(factors) + "]")
    return " ".join(bits)


def _fmt_enemy_line(en: JsonObj) -> str:
    epow = _fmt_powers(en.get("powers"))
    ep_s = f" powers=[{epow}]" if epow else ""
    nm = en.get("next_move_id")
    nm_s = f" next_move={nm}" if isinstance(nm, str) and nm else ""
    recent = [m for m in _as_list(en.get("recent_moves")) if isinstance(m, str) and m][-3:]
    prev_s = f" prev=[{','.join(recent)}]" if recent else ""
    hp_s = _fmt_hp(en)
    return (
        f"  {en.get('ref')} | {en.get('name')} ({en.get('definition_id')}) "
        f"HP={hp_s} blk={en.get('block')}{nm_s}{prev_s} "
        f"intent=[{_fmt_intents(en.get('intents'))}]{ep_s}"
    )


def _fmt_item_or_bundle(
    cref: str,
    objects: JsonObj,
    descriptions: JsonObj,
    mod_descriptions: JsonObj,
    upgrades: JsonObj,
    seen_defs: JsonObj,
    *,
    indent: str,
    force_card_text: bool = True,
    omit_card_text: bool = False,
) -> list[str]:
    ce = _as_dict(objects.get(cref))
    kind = _str(ce.get("kind"))
    if kind == "card":
        return [
            indent
            + _fmt_card_line(
                cref,
                ce,
                descriptions.get(cref),
                _as_dict(mod_descriptions.get(cref)),
                upgrades.get(cref),
                seen_defs,
                show_upgrade=True,
                force_text=force_card_text,
                omit_text=omit_card_text,
            )
        ]
    if kind == "bundle":
        members = [_str(m) for m in _as_list(ce.get("members"))]
        out = [f"{indent}{cref} | bundle {ce.get('name')} members=[{','.join(members)}]"]
        for mref in members:
            out.extend(
                _fmt_item_or_bundle(
                    mref,
                    objects,
                    descriptions,
                    mod_descriptions,
                    upgrades,
                    seen_defs,
                    indent=indent + "  ",
                    force_card_text=force_card_text,
                    omit_card_text=omit_card_text,
                )
            )
        return out
    cdesc = _one_line(descriptions.get(cref))
    did = f" ({ce.get('definition_id')})" if ce.get("definition_id") else ""
    return [f"{indent}{cref} | {kind} {ce.get('name')}{did}" + (f' "{cdesc}"' if cdesc else "")]


_ODDS_LABELS: dict[str, str] = {
    "monster": "mon",
    "elite": "elite",
    "event": "event",
    "shop": "shop",
    "treasure": "treas",
}


def _fmt_odds(odds: JsonObj) -> str:
    return "{" + ",".join(f"{_ODDS_LABELS.get(k, k)}:{v}" for k, v in odds.items()) + "}"


type _BranchDP = tuple[int, int, int, int, int, int, bool, bool, int | None, bool]


def _fmt_map_branches(m: JsonObj) -> list[str]:
    legal = [_str(x) for x in _as_list(m.get("legal_destinations")) if x is not None]
    if not legal:
        return []
    nodes_by_pos: dict[str, JsonObj] = {}
    for raw in _as_list(m.get("nodes")):
        node = _as_dict(raw)
        pos = _str(node.get("position"))
        if pos:
            nodes_by_pos[pos] = node
    if not nodes_by_pos:
        return []

    boss_positions = {
        p for p, n in nodes_by_pos.items() if _str(n.get("room_type")).lower() == "boss"
    }
    non_boss_rows = [
        r for p in nodes_by_pos if p not in boss_positions and (r := _map_row(p)) is not None
    ]
    max_non_boss_row = max(non_boss_rows) if non_boss_rows else None

    # Memoized DAG DP:
    # (min_e, max_e, min_r, max_r, min_s, max_s, has_elite, rest_before_elite,
    #  min_rest_hops, has_mid_rest)
    # rest_before_elite is True if any path from pos to an elite hits a rest before its first elite.
    # min_rest_hops is the minimum hops from pos to any reachable rest node (0 if pos is a rest).
    # has_mid_rest is True if any reachable rest node is not a pre-boss campfire.
    memo: dict[str, _BranchDP] = {}
    visiting: set[str] = set()

    def solve(pos: str) -> _BranchDP:
        if pos in memo:
            return memo[pos]
        if pos in visiting or pos not in nodes_by_pos:
            return (0, 0, 0, 0, 0, 0, False, False, None, False)
        visiting.add(pos)
        node = nodes_by_pos[pos]
        rt = _str(node.get("room_type")).lower()
        is_e = 1 if rt == "elite" else 0
        is_r = 1 if rt in ("restsite", "rest_site", "rest") else 0
        is_s = 1 if rt == "shop" else 0
        children = [_str(c) for c in _as_list(node.get("children")) if _str(c) in nodes_by_pos]
        is_pre_boss_r = bool(is_r) and (
            (bool(children) and all(c in boss_positions for c in children))
            or (
                bool(boss_positions)
                and max_non_boss_row is not None
                and _map_row(pos) == max_non_boss_row
            )
        )
        is_mid_r = bool(is_r) and not is_pre_boss_r
        if not children:
            min_hops: int | None = 0 if is_r else None
            res: _BranchDP = (
                is_e,
                is_e,
                is_r,
                is_r,
                is_s,
                is_s,
                bool(is_e),
                False,
                min_hops,
                is_mid_r,
            )
        else:
            child_vals = [solve(c) for c in children]
            min_e = min(v[0] for v in child_vals) + is_e
            max_e = max(v[1] for v in child_vals) + is_e
            min_r = min(v[2] for v in child_vals) + is_r
            max_r = max(v[3] for v in child_vals) + is_r
            min_s = min(v[4] for v in child_vals) + is_s
            max_s = max(v[5] for v in child_vals) + is_s
            child_has_e = any(v[6] for v in child_vals)
            has_e = bool(is_e) or child_has_e
            if is_e:
                rbe = False
            elif is_r:
                rbe = child_has_e
            else:
                rbe = any(v[7] for v in child_vals)
            if is_r:
                min_hops = 0
            else:
                child_hops = [v[8] for v in child_vals if v[8] is not None]
                min_hops = min(child_hops) + 1 if child_hops else None
            has_mid_rest = is_mid_r or any(v[9] for v in child_vals)
            res = (min_e, max_e, min_r, max_r, min_s, max_s, has_e, rbe, min_hops, has_mid_rest)
        visiting.discard(pos)
        memo[pos] = res
        return res

    out: list[str] = []
    for dest in legal:
        if dest not in nodes_by_pos:
            continue
        dest_rt = _str(nodes_by_pos[dest].get("room_type"))
        dest_rt_s = f" [{dest_rt}]" if dest_rt else ""
        min_e, max_e, min_r, max_r, min_s, max_s, has_e, rbe, min_hops, has_mid_rest = solve(dest)
        rbe_s = "null" if not has_e else ("true" if rbe else "false")
        next_rest_s = "none" if min_hops is None else str(min_hops)
        pre_boss_s = (
            " (pre_boss_only)" if min_hops is not None and min_hops > 0 and not has_mid_rest else ""
        )
        out.append(
            f"  branch {dest}{dest_rt_s} -> elites=[{min_e},{max_e}] rests=[{min_r},{max_r}] "
            f"shops=[{min_s},{max_s}] rest_before_first_elite={rbe_s} "
            f"next_rest={next_rest_s}{pre_boss_s}"
        )
    return out


def _fmt_deck_stats(deck_refs: list[str], objects: JsonObj, base_draw: int = 5) -> str:
    if not deck_refs:
        return ""
    counts = {"attack": 0, "skill": 0, "power": 0, "curse": 0, "status": 0}
    cost_sum = 0
    cost_n = 0
    zero_cost = 0
    for ref in deck_refs:
        ce = _as_dict(objects.get(ref))
        ct = _str(ce.get("card_type")).lower()
        if ct in counts:
            counts[ct] += 1
        cost = _as_dict(ce.get("cost"))
        energy = cost.get("energy")
        stars = cost.get("stars")
        has_star_cost = (
            ("stars" in cost and stars is None)
            or (isinstance(stars, int) and not isinstance(stars, bool) and stars > 0)
            or (isinstance(stars, str) and stars.lower() not in ("", "none", "0"))
        )
        kws = {_str(k).lower() for k in _as_list(ce.get("keywords"))}
        if isinstance(energy, int) and not isinstance(energy, bool):
            cost_sum += energy
            cost_n += 1
            if (
                energy == 0
                and not has_star_cost
                and "unplayable" not in kws
                and ce.get("playable") is not False
            ):
                zero_cost += 1
    avg_cost = f"{cost_sum / cost_n:.2f}" if cost_n else "0.00"
    draw_denom = base_draw if base_draw > 0 else 5
    first_pass = len(deck_refs) / draw_denom
    extra = f" C={counts['curse']}" if counts["curse"] else ""
    if counts["status"]:
        extra += f" St={counts['status']}"
    return (
        f"DECK_STATS: total={len(deck_refs)} "
        f"(A={counts['attack']} S={counts['skill']} P={counts['power']}{extra}) "
        f"avg_cost={avg_cost} zero_cost={zero_cost} first_pass=~{first_pass:.1f}T"
    )


_DRAW_SUMMARY_TYPES: dict[str, str] = {
    "attack": "A",
    "skill": "S",
    "power": "P",
    "status": "St",
    "curse": "Cur",
}


def _fmt_draw_summary(draw_refs: list[str], objects: JsonObj, base_draw: int = 5) -> str:
    n = len(draw_refs)
    if n <= 0 or n > 12:
        return ""
    buckets: dict[str, int] = {"A": 0, "S": 0, "P": 0, "St": 0, "Cur": 0, "O": 0}
    for ref in draw_refs:
        ce = _as_dict(objects.get(ref))
        ct = _str(ce.get("card_type")).lower()
        buckets[_DRAW_SUMMARY_TYPES.get(ct, "O")] += 1
    counts_s = " ".join(f"{k}={v}" for k, v in buckets.items() if v > 0)
    draw_denom = base_draw if base_draw > 0 else 5
    empties_turns = (n + draw_denom - 1) // draw_denom
    shuffle_turns = (n // draw_denom) + 1
    return (
        f"DRAW_SUMMARY: n={n} ({counts_s}) empties_in={empties_turns}T shuffle_in~{shuffle_turns}T"
    )


def _fmt_combat_constraints(
    state: JsonObj,
    objects: JsonObj,
    prog: JsonObj,
    player: JsonObj,
) -> str:
    parts: list[str] = []
    bosses_left = _opt_int(prog.get("bosses_left"))
    if (
        _str(prog.get("room_type")).lower() == "boss"
        and bosses_left is not None
        and bosses_left > 1
    ):
        parts.append(f"BOSSES_LEFT={bosses_left}(NO_HEAL_BETWEEN_BOSSES)")

    hand_refs = [_str(r) for r in _as_list(_as_dict(state.get("piles")).get("hand"))]
    piles_dict = _as_dict(state.get("piles"))
    relic_dids = {
        _str(_as_dict(objects.get(_str(r))).get("definition_id"))
        for r in _as_list(state.get("relics"))
    }
    potion_dids = {
        _str(_as_dict(objects.get(_str(r))).get("definition_id"))
        for r in _as_list(state.get("potions"))
    }
    player_powers = [_as_dict(raw_p) for raw_p in _as_list(player.get("powers"))]
    cur_turn = _opt_int(state.get("turn")) or 1
    # Native Hook.ModifyHandDraw iterates Powers before Relics (CombatState.IterateHookListeners).
    base_next_draw = 5
    has_retain_hand_power = False
    sandpit_amt: int | None = None
    for p in player_powers:
        pdid = _str(p.get("definition_id"))
        pamt = _opt_int(p.get("amount")) or 0
        if pdid in (
            "POWER.TOOLS_OF_THE_TRADE_POWER",
            "POWER.TYRANNY_POWER",
            "POWER.DEMESNE_POWER",
            "POWER.MACHINE_LEARNING_POWER",
            "POWER.DRAW_CARDS_NEXT_TURN_POWER",
            "POWER.ENNUI_POWER",
        ):
            base_next_draw += pamt
        elif pdid == "POWER.CLARITY_POWER" and pamt > 0:
            base_next_draw += 1
        elif pdid == "POWER.MIND_ROT_POWER":
            base_next_draw = max(0, base_next_draw - pamt)
        elif pdid == "POWER.RETAIN_HAND_POWER" and pamt > 0:
            has_retain_hand_power = True
        elif pdid == "POWER.SANDPIT_POWER" and pamt > 0:
            sandpit_amt = pamt
    base_next_draw = max(0, base_next_draw)
    if "RELIC.FIDDLE" in relic_dids:
        base_next_draw += 2
    if "RELIC.SNECKO_EYE" in relic_dids:
        base_next_draw += 2
    if "RELIC.PAELS_BLOOD" in relic_dids:
        base_next_draw += 1
    if "RELIC.RING_OF_THE_DRAKE" in relic_dids and cur_turn in (1, 2):
        base_next_draw += 2
    has_retain_pot = "POTION.STABLE_SERUM" in potion_dids
    has_pyramid = "RELIC.RUNIC_PYRAMID" in relic_dids
    non_ethereal_hand = 0
    retained_hand = 0
    sadness_hand = 0
    for r in hand_refs:
        hobj = _as_dict(objects.get(r))
        hkw = {_str(k).lower() for k in _as_list(hobj.get("keywords"))}
        leaves_at_turn_end = "ethereal" in hkw or hobj.get("has_turn_end_in_hand_effect") is True
        if not leaves_at_turn_end:
            non_ethereal_hand += 1
            if "retain" in hkw or hobj.get("should_retain_this_turn") is True:
                retained_hand += 1
            if _str(hobj.get("definition_id")) == "CARD.SADNESS":
                sadness_hand += 1
    drawable_pool = len(_as_list(piles_dict.get("draw"))) + len(_as_list(piles_dict.get("discard")))
    effective_next_draw = (
        min(base_next_draw, drawable_pool) if drawable_pool > 0 else base_next_draw
    )
    flushed_hand = max(0, non_ethereal_hand - retained_hand)
    post_flush_pool = drawable_pool + flushed_hand
    effective_next_draw_post_flush = (
        min(base_next_draw, post_flush_pool) if post_flush_pool > 0 else base_next_draw
    )
    if len(hand_refs) >= 8:
        parts.append(f"HAND={len(hand_refs)}/10")
    if (has_retain_pot or has_retain_hand_power or has_pyramid) and (
        non_ethereal_hand + effective_next_draw > 10
    ):
        retain_max = max(0, 10 - effective_next_draw)
        parts.append(
            f"HAND_CAP(hand={non_ethereal_hand}/10,next_draw={effective_next_draw},"
            f"retain_max={retain_max})"
        )
    elif retained_hand > 0 and retained_hand + effective_next_draw_post_flush > 10:
        free_slots = max(0, 10 - retained_hand)
        parts.append(
            f"HAND_CAP(retained={retained_hand}/10,"
            f"next_draw={effective_next_draw_post_flush},free_slots={free_slots})"
        )
    if sadness_hand >= 2:
        parts.append(f"SADNESS={sadness_hand}(RETAIN_UNPLAYABLE)")

    facing = _str(player.get("facing")).strip()
    if facing:
        parts.append(f"FACING={facing}(rear_+50%)")

    arrows = _as_list(state.get("arrow_slots"))
    if arrows:
        retrieved = sum(1 for raw_a in arrows if _str(_as_dict(raw_a).get("status")) == "retrieved")
        if retrieved == 0:
            parts.append(f"ARROWS=0/{len(arrows)}(SHOOT=0_DMG)")

    aff_counts: dict[str, int] = {}
    for ref in hand_refs:
        aff = _as_dict(_as_dict(objects.get(ref)).get("affliction"))
        if aff:
            aff_name = _str(aff.get("name"))
            aff_did = _str(aff.get("definition_id"))
            if aff_name and aff_did and aff_name != aff_did:
                label = f"{aff_name}({aff_did})"
            else:
                label = aff_name or aff_did or "afflicted"
            aff_counts[label] = aff_counts.get(label, 0) + 1
    if aff_counts:
        aff_s = ",".join(f"{lbl}={cnt}" for lbl, cnt in aff_counts.items())
        parts.append(f"AFFLICTED_HAND({aff_s})")

    enemies = [_as_dict(raw_en) for raw_en in _as_list(state.get("enemies"))]
    exhaust_refs = [_str(r) for r in _as_list(_as_dict(state.get("piles")).get("exhaust"))]
    has_exhausted_bombardment = any(
        _str(_as_dict(objects.get(r)).get("definition_id")) == "CARD.BOMBARDMENT"
        for r in exhaust_refs
    )
    wither_at_one = False
    reattach_hps: list[int] = []
    dampen_threats: list[tuple[str, int]] = []
    queen_hp_pair: tuple[int, int] | None = None
    amalgam_ehp: int | None = None
    painful_stabs_attack = False
    for en in enemies:
        en_alive = en.get("alive") is not False
        en_did = _str(en.get("definition_id"))
        en_hp = _opt_int(en.get("hp"))
        en_mhp = _opt_int(en.get("max_hp"))
        en_blk = _opt_int(en.get("block")) or 0
        if en_alive and en_hp is not None and en_hp > 0:
            if en_did == "MONSTER.QUEEN" and en_mhp is not None:
                queen_hp_pair = (en_hp, en_mhp)
            elif en_did == "MONSTER.TORCH_HEAD_AMALGAM":
                amalgam_ehp = en_hp + en_blk
        if (
            en_alive
            and en_did == "MONSTER.MAGI_KNIGHT"
            and _str(en.get("next_move_id")) == "DAMPEN_MOVE"
            and en_hp is not None
            and en_hp > 0
        ):
            dampen_threats.append((_str(en.get("ref")), en_hp + en_blk))
        en_attacking = (
            en_alive
            and en_hp is not None
            and en_hp > 0
            and any(
                (
                    _as_dict(it).get("damage_per_hit") is not None
                    or _as_dict(it).get("hits") is not None
                    or _str(_as_dict(it).get("type")).lower() == "attack"
                )
                for it in _as_list(en.get("intents"))
            )
        )
        for raw_p in _as_list(en.get("powers")):
            p = _as_dict(raw_p)
            pdid = _str(p.get("definition_id"))
            pdisp = _opt_int(p.get("display_amount"))
            pamt = pdisp if pdisp is not None else _opt_int(p.get("amount"))
            if pdid == "POWER.WITHERING_PRESENCE_POWER" and pamt == 1:
                wither_at_one = True
            elif pdid == "POWER.REATTACH_POWER" and en_hp is not None:
                reattach_hps.append(en_hp)
            elif pdid == "POWER.SANDPIT_POWER" and pamt is not None and pamt > 0:
                sandpit_amt = pamt if sandpit_amt is None else min(sandpit_amt, pamt)
            elif (
                pdid == "POWER.PAINFUL_STABS_POWER"
                and pamt is not None
                and pamt > 0
                and en_attacking
            ):
                painful_stabs_attack = True
    if wither_at_one:
        tag = (
            "WITHER_NEXT_PLAY(BOMBARDMENT_AUTO_PLAY)"
            if has_exhausted_bombardment
            else "WITHER_NEXT_PLAY"
        )
        parts.append(tag)
    if queen_hp_pair is not None and amalgam_ehp is not None:
        parts.append(
            f"AMALGAM_ALIVE(queen_hp={queen_hp_pair[0]}/{queen_hp_pair[1]},"
            f"amalgam_ehp={amalgam_ehp},amalgam_death_enrages_queen)"
        )
    if painful_stabs_attack:
        parts.append("PAINFUL_STABS(unblocked_hit_adds_WOUND)")
    for dref, dehp in dampen_threats:
        parts.append(f"DAMPEN_NEXT({dref},EHP={dehp})")
    if sandpit_amt is not None:
        esc_hand = sum(
            1
            for r in hand_refs
            if _str(_as_dict(objects.get(r)).get("definition_id")) == "CARD.FRANTIC_ESCAPE"
        )
        esc_total = esc_hand + sum(
            1
            for pname in ("draw", "discard")
            for r in _as_list(piles_dict.get(pname))
            if _str(_as_dict(objects.get(_str(r))).get("definition_id")) == "CARD.FRANTIC_ESCAPE"
        )
        parts.append(f"SANDPIT={sandpit_amt}(FORCE_KILL_AT_0,escapes={esc_hand}/{esc_total})")
    if len(reattach_hps) >= 2:
        downed = sum(1 for h in reattach_hps if h <= 0)
        live = [h for h in reattach_hps if h > 0]
        spread = (max(live) - min(live)) if len(live) >= 2 else 0
        if downed > 0 or spread >= 20:
            hp_s = "/".join(str(h) for h in reattach_hps)
            parts.append(f"REATTACH_SYNC(downed={downed}/{len(reattach_hps)},hp={hp_s})")

    focus_amt: int | None = None
    bias_decay: int | None = None
    for raw_p in _as_list(player.get("powers")):
        p = _as_dict(raw_p)
        pdid = _str(p.get("definition_id"))
        if pdid == "POWER.FOCUS_POWER":
            focus_amt = _opt_int(p.get("amount"))
        elif pdid == "POWER.BIASED_COGNITION_POWER":
            bias_decay = _opt_int(p.get("amount"))
    if bias_decay is not None and bias_decay > 0:
        cur_f = focus_amt if focus_amt is not None else 0
        parts.append(f"DECAYING_FOCUS(focus={cur_f},-{bias_decay}/T)")

    if not parts:
        return ""
    return "CONSTRAINTS: " + " | ".join(parts)


_SHOP_REMOVAL_OFFER_KINDS = frozenset({"service", "card_removal", "removal"})


def _fmt_shop_budget(state: JsonObj, player: JsonObj) -> str:
    gold = _opt_int(player.get("gold"))
    if gold is None:
        return ""
    actions_by_ref = {
        _str(_as_dict(a).get("ref")): _as_dict(a)
        for a in _as_list(state.get("actions"))
        if _as_dict(a).get("ref") is not None
    }
    removal_price: int | None = None
    for raw_of in _as_list(state.get("offers")):
        of = _as_dict(raw_of)
        if _str(of.get("kind")).lower() not in _SHOP_REMOVAL_OFFER_KINDS:
            continue
        if of.get("stocked") is False:
            continue
        price = _opt_int(of.get("price"))
        if price is None or price < 0:
            continue
        if gold >= price:
            of_act_refs = [_str(r) for r in _as_list(of.get("actions")) if r is not None]
            matched_acts = [actions_by_ref[r] for r in of_act_refs if r in actions_by_ref]
            if matched_acts and not any(bool(a.get("enabled", True)) for a in matched_acts):
                continue
        if removal_price is None or price < removal_price:
            removal_price = price
    if removal_price is None:
        return f"SHOP_BUDGET: gold={gold}"
    if gold >= removal_price:
        return (
            f"SHOP_BUDGET: gold={gold} | remove={removal_price}g "
            f"(after_rem={gold - removal_price}g)"
        )
    return f"SHOP_BUDGET: gold={gold} | remove={removal_price}g (short {removal_price - gold}g)"


_REST_HEAL_LABELS = frozenset({"rest", "heal", "休息", "休憩", "휴식"})
_REST_PCT_HEAL_RE = re.compile(r"\d+%\s*(?:[^.。!！\n]{0,24}?)[(（]\s*(\d+)\s*[)）]")
_REST_DIRECT_HEAL_RE = re.compile(
    r"(?:heal|回复|回復|恢复|恢復)\D{0,10}(\d+)\s*(?:点|點)?\s*(?:HP|hp|生命)",
    re.IGNORECASE,
)
_REST_BONUS_HEAL_RE = re.compile(
    r"(?:\+\s*(\d+)\s*(?:点|點)?\s*(?:HP|hp|生命)(?!\s*(?:上限|最大|max))"
    r"|[(（]\s*\+\s*(\d+)(?!\s*[%％])\b([^)）]*)[)）])",
    re.IGNORECASE,
)
_REST_MAX_PREFIX_RE = re.compile(r"(?:max(?:\s*hp)?|最大(?:生命)?)\s*$", re.IGNORECASE)
_REST_NON_HEAL_PAREN_RE = re.compile(
    r"(?:[%％]|\b(?:max|gold|strength|dexterity|energy|draw|cards?)\b|最大|上限|金币|金幣|力量|敏捷)",
    re.IGNORECASE,
)


def _rest_heal_preview(label: str, sdesc: str, player: JsonObj) -> str:
    """Compute post-heal HP preview for supported Rest labels (EN/ZH/JA/KO).

    Recognizes single percentage-with-numeric-HP parenthetical heals and direct flat HP
    heals, plus flat HP bonuses (rejecting percentage or non-HP parenthetical bonuses).
    """
    if not sdesc or label.strip().lower() not in _REST_HEAL_LABELS:
        return ""
    hp = _opt_int(player.get("hp"))
    max_hp = _opt_int(player.get("max_hp"))
    if hp is None or max_hp is None or max_hp <= 0 or hp < 0 or hp > max_hp:
        return ""

    pct_matches = list(_REST_PCT_HEAL_RE.finditer(sdesc))
    base_heal: int | None = None
    bonus_tail = ""
    if len(pct_matches) == 1:
        base_heal = int(pct_matches[0].group(1))
        bonus_tail = sdesc[pct_matches[0].end() :]
    elif not pct_matches:
        direct_matches = [
            int(m.group(1))
            for m in _REST_DIRECT_HEAL_RE.finditer(sdesc)
            if not _REST_MAX_PREFIX_RE.search(sdesc[: m.start()])
        ]
        if len(direct_matches) == 1:
            base_heal = direct_matches[0]
    if base_heal is None or not (1 <= base_heal <= max_hp):
        return ""

    bonus_heal = 0
    if bonus_tail:
        for m in _REST_BONUS_HEAL_RE.finditer(bonus_tail):
            prefix = bonus_tail[max(0, m.start() - 16) : m.start()]
            if _REST_MAX_PREFIX_RE.search(prefix):
                continue
            if m.group(1) is not None:
                bonus_heal += int(m.group(1))
            elif m.group(2) is not None:
                paren_rest = m.group(3) or ""
                if not _REST_NON_HEAL_PAREN_RE.search(paren_rest):
                    bonus_heal += int(m.group(2))

    total_heal = base_heal + bonus_heal
    if total_heal < 1:
        return ""
    after = min(max_hp, hp + total_heal)
    pct = round(after * 100 / max_hp)
    return f"-> HP {after}/{max_hp} ({pct}%)"


def _combat_card_text_sig(entry: JsonObj, desc_val: object, mod_desc: JsonObj) -> str:
    return _hash(
        {
            "txt": _one_line(desc_val),
            "ench": _one_line(mod_desc.get("enchantment")),
            "aff": _one_line(mod_desc.get("affliction")),
            "cost": _fmt_cost(entry.get("cost")),
            "upgrades": entry.get("upgrades"),
        }
    )


def _load_combat_hand_defs(raw: object) -> dict[str, tuple[str, int | None]]:
    out: dict[str, tuple[str, int | None]] = {}
    for k, v in _as_dict(raw).items():
        if isinstance(v, str) and v:
            out[k] = (v, None)
        elif isinstance(v, dict):
            vd = _as_dict(cast(object, v))
            sig = _str(vd.get("sig"))
            if sig:
                out[k] = (sig, _opt_int(vd.get("turn")))
    return out


def _dump_combat_hand_defs(defs: dict[str, tuple[str, int | None]]) -> JsonObj:
    out: JsonObj = {}
    for k, (sig, turn) in defs.items():
        entry: JsonObj = {"sig": sig}
        if turn is not None:
            entry["turn"] = turn
        out[k] = entry
    return out


def _map_nodes_without_odds(m: JsonObj) -> list[JsonObj]:
    out: list[JsonObj] = []
    for raw in _as_list(m.get("nodes")):
        node = _as_dict(raw)
        if "odds" in node:
            out.append({k: v for k, v in node.items() if k != "odds"})
        else:
            out.append(node)
    return out


def _split_modal_odds(nodes: list[JsonObj]) -> tuple[str, list[tuple[str, str]]]:
    per_node: list[tuple[str, str]] = []
    counts: dict[str, int] = {}
    for n in nodes:
        odds = _as_dict(n.get("odds"))
        if odds:
            formatted = _fmt_odds(odds)
            counts[formatted] = counts.get(formatted, 0) + 1
            per_node.append((_str(n.get("position")), formatted))
    if not counts:
        return "", []
    if len(counts) == 1:
        return next(iter(counts)), []
    modal_odds, modal_count = max(counts.items(), key=lambda kv: kv[1])
    if modal_count >= 2:
        exceptions = [(pos, o) for pos, o in per_node if o != modal_odds]
        return modal_odds, exceptions
    return "", per_node


def _map_odds_summary(m: JsonObj) -> str:
    nodes = [_as_dict(raw) for raw in _as_list(m.get("nodes"))]
    modal_odds, exceptions = _split_modal_odds(nodes)
    if not modal_odds and not exceptions:
        return ""
    if modal_odds and not exceptions:
        return modal_odds
    if modal_odds:
        exc_s = ", ".join(f"{pos}:{odds}" for pos, odds in exceptions)
        return f"{modal_odds} (except {exc_s})"
    return ", ".join(f"{pos}:{odds}" for pos, odds in exceptions)


def _fmt_map_pool_summary(m: JsonObj) -> str:
    parts: list[str] = []
    elites_fought_list = _as_list(m.get("elites_fought_this_act"))
    elite_pool_raw = _as_list(m.get("elite_pool"))
    if elites_fought_list and elite_pool_raw:
        fought_ids = [_str(x) for x in elites_fought_list if x]
        if fought_ids:
            pool_dicts = [_as_dict(e) for e in elite_pool_raw]
            cycle_start = (len(fought_ids) // len(pool_dicts)) * len(pool_dicts)
            fought_in_cycle = set(fought_ids[cycle_start:])
            remaining = [
                e for e in pool_dicts if _str(e.get("definition_id")) not in fought_in_cycle
            ]
            if not remaining:
                remaining = pool_dicts
            rem_labels = [
                f"{e.get('name')}({e.get('definition_id')})"
                if e.get("name") and e.get("definition_id")
                else _str(e.get("definition_id") or e.get("name"))
                for e in remaining
            ]
            parts.append(f"elites_left=[{', '.join(rem_labels)}]")

    normal_combats = _opt_int(m.get("normal_combats_this_act"))
    weak_total = _opt_int(m.get("weak_encounters_in_act"))
    if normal_combats is not None and weak_total is not None and weak_total > 0:
        if normal_combats < weak_total:
            parts.append(f"weak={normal_combats}/{weak_total}")
        else:
            parts.append("hard_pool")
    return " ".join(parts)


def _fmt_pre_boss_hp_math(
    m: JsonObj,
    prog: JsonObj,
    player: JsonObj,
    state: JsonObj,
    objects: JsonObj,
) -> str:
    """Emit factual pre-boss Rest HP budget on final-act forks with an optional pre-boss Elite."""
    act = _opt_int(prog.get("act"))
    acts = _opt_int(prog.get("acts"))
    if act is None or (acts is not None and act < acts) or (acts is None and act < 3):
        return ""
    legal = [_str(x) for x in _as_list(m.get("legal_destinations")) if x is not None]
    if len(legal) < 2:
        return ""
    branch_lines = _fmt_map_branches(m)
    has_pre_boss_elite = any(
        "[elite]" in line and "next_rest=1 (pre_boss_only)" in line for line in branch_lines
    )
    has_non_elite_alt = any("[elite]" not in line for line in branch_lines)
    if not (has_pre_boss_elite and has_non_elite_alt):
        return ""
    cur_hp = _opt_int(player.get("hp"))
    max_hp = _opt_int(player.get("max_hp"))
    if cur_hp is None or max_hp is None or max_hp <= 0:
        return ""
    relic_dids = {
        _str(_as_dict(objects.get(_str(r))).get("definition_id"))
        for r in _as_list(state.get("relics"))
    }
    if "RELIC.NIGHT_TERRORS" in relic_dids:
        return ""
    rest_heal = int(max_hp * 0.30) + (15 if "RELIC.REGAL_PILLOW" in relic_dids else 0)
    post_max = max_hp + (5 if "RELIC.STONE_HUMIDIFIER" in relic_dids else 0)
    post_heal = rest_heal + (5 if "RELIC.STONE_HUMIDIFIER" in relic_dids else 0)
    cushion = max(0, (cur_hp + post_heal) - post_max)
    hp_at_zero = min(post_max, cur_hp + post_heal)
    return (
        f"  PRE_BOSS_HP_MATH: cur={cur_hp}/{max_hp} rest=+{post_heal} "
        f"(0-dmg_F48={hp_at_zero}/{post_max}, dmg_above_{cushion}_cuts_boss_HP_1for1)"
    )


def _fmt_map(
    m: JsonObj,
    *,
    include_nodes: bool = True,
    reachable_only: bool = False,
    current_position: str = "",
) -> list[str]:
    lines: list[str] = []
    bosses = [
        f"{_as_dict(b).get('name')}({_as_dict(b).get('definition_id')})"
        for b in _as_list(m.get("bosses"))
    ]
    elites = [
        f"{_as_dict(e).get('name')}({_as_dict(e).get('definition_id')})"
        for e in _as_list(m.get("elite_pool"))
    ]
    elite_s = f" elite_pool=[{', '.join(elites)}]" if elites else ""
    pool_s = _fmt_map_pool_summary(m)
    pool_hdr = f" {pool_s}" if pool_s else ""
    nodes = [_as_dict(raw) for raw in _as_list(m.get("nodes"))]
    shared_odds, _ = _split_modal_odds(nodes)
    odds_hdr = f" unknown_odds={shared_odds}" if shared_odds else ""
    legal_s = json.dumps(m.get("legal_destinations"), ensure_ascii=False)
    lines.append(
        f"Map: bosses=[{', '.join(bosses)}]{elite_s}{pool_hdr}{odds_hdr} "
        f"legal_destinations={legal_s}"
    )
    lines.extend(_fmt_map_branches(m))
    if include_nodes and nodes:
        nodes_to_emit = nodes
        if reachable_only:
            nodes_by_pos: dict[str, JsonObj] = {}
            for n in nodes:
                pos = _str(n.get("position"))
                if pos:
                    nodes_by_pos[pos] = n
            seeds = [
                pos
                for raw in _as_list(m.get("legal_destinations"))
                if raw is not None and (pos := _str(raw)) in nodes_by_pos
            ]
            use_cur_node_only = False
            if not seeds and current_position and current_position in nodes_by_pos:
                seeds = [
                    ch
                    for ch_raw in _as_list(nodes_by_pos[current_position].get("children"))
                    if (ch := _str(ch_raw)) in nodes_by_pos
                ]
                if not seeds:
                    use_cur_node_only = True
            if seeds:
                reachable: set[str] = set()
                stack: list[str] = list(seeds)
                while stack:
                    cur = stack.pop()
                    if cur in reachable or cur not in nodes_by_pos:
                        continue
                    reachable.add(cur)
                    for ch_raw in _as_list(nodes_by_pos[cur].get("children")):
                        ch = _str(ch_raw)
                        if ch in nodes_by_pos and ch not in reachable:
                            stack.append(ch)
                nodes_to_emit = [n for n in nodes if _str(n.get("position")) in reachable]
            elif use_cur_node_only:
                nodes_to_emit = [nodes_by_pos[current_position]]
        node_strs: list[str] = []
        for n in nodes_to_emit:
            pos = _str(n.get("position"))
            rt = _str(n.get("room_type"))
            ch = ",".join(_str(c) for c in _as_list(n.get("children")))
            odds = _as_dict(n.get("odds"))
            formatted_odds = _fmt_odds(odds) if odds else ""
            odds_s = formatted_odds if formatted_odds and formatted_odds != shared_odds else ""
            node_strs.append(f"{pos}:{rt}{odds_s}->[{ch}]")
        lines.append("  nodes: " + " | ".join(node_strs))
    return lines


def _node_key(state: JsonObj, payload: JsonObj | None = None) -> str:
    loc = _as_dict(payload.get("location")) if payload is not None else {}
    gid = _str(loc.get("game_instance_id"))
    rid = _str(loc.get("run_id"))
    nid = _str(loc.get("node_id"))
    if gid and rid and nid:
        return f"{gid}:{rid}:{nid}"
    prog = _as_dict(state.get("progress"))
    return f"{prog.get('act')}:{prog.get('floor')}:{prog.get('position')}"


def _append_guard(items: list[str], key: str, *, limit: int = 32) -> list[str]:
    out = [x for x in items if x != key]
    out.append(key)
    return out[-limit:]


def _reset_session_if_new_run(payload: JsonObj, cache: JsonObj) -> bool:
    """Reset cache when a new run begins (location change, or heuristic fallback)."""
    state = _as_dict(payload.get("state"))
    if not state:
        return False
    loc = _as_dict(payload.get("location"))
    loc_gid = _str(loc.get("game_instance_id"))
    loc_rid = _str(loc.get("run_id"))
    last_gid = _str(cache.get("game_instance_id"))
    last_rid = _str(cache.get("run_id"))

    phase = _str(state.get("phase"))
    prog = _as_dict(state.get("progress"))
    act = _int(prog.get("act"), -1)
    floor = _int(prog.get("floor"), -1)
    player = _as_dict(state.get("player"))
    player_did = _str(player.get("definition_id"))

    last_act = _int(cache.get("last_act"), -1)
    last_floor = _int(cache.get("last_floor"), -1)
    last_player = _str(cache.get("player_definition_id"))
    was_terminal = cache.get("was_terminal") is True

    if loc_gid and loc_rid and last_gid and last_rid:
        is_new_run = (loc_gid, loc_rid) != (last_gid, last_rid) or (
            was_terminal and phase != "terminal"
        )
    else:
        is_new_run = (
            (was_terminal and phase != "terminal")
            or (bool(last_player) and bool(player_did) and player_did != last_player)
            or (act >= 0 and last_act >= 0 and act < last_act)
            or (floor >= 0 and last_floor >= 0 and floor < last_floor)
        )
    if is_new_run:
        cache.clear()

    if loc_gid:
        cache["game_instance_id"] = loc_gid
    if loc_rid:
        cache["run_id"] = loc_rid
    if act >= 0:
        cache["last_act"] = act
    if floor >= 0:
        cache["last_floor"] = floor
    bosses_left = _opt_int(prog.get("bosses_left"))
    if bosses_left is not None:
        cache["last_bosses_left"] = bosses_left
    if player_did:
        cache["player_definition_id"] = player_did
    cache["was_terminal"] = phase == "terminal"
    return is_new_run


def _record_observed_auto_guards(
    payload: JsonObj,
    cache: JsonObj,
    skipped_card_actions: set[str] | None = None,
) -> None:
    """Track visited shop entrances and opened/skipped card reward offers across calls."""
    pending_skipped = {_str(x) for x in _as_list(cache.get("pending_skipped_card_actions")) if x}
    if skipped_card_actions:
        pending_skipped.update(skipped_card_actions)

    state = _as_dict(payload.get("state"))
    if not state:
        if pending_skipped:
            cache["pending_skipped_card_actions"] = sorted(pending_skipped)[-32:]
        return
    if state.get("phase") != "run":
        cache.pop("pending_skipped_card_actions", None)
        return

    nkey = _node_key(state, payload)
    actions = [_as_dict(a) for a in _as_list(state.get("actions"))]
    enabled = [a for a in actions if a.get("enabled", True)]
    enabled_ops = {_str(a.get("operation")) for a in enabled if a.get("operation") is not None}
    offers = [_as_dict(o) for o in _as_list(state.get("offers"))]

    # If the shop panel is currently open (close_shop enabled or shop offers shown), mark visited.
    if "close_shop" in enabled_ops or (state.get("screen") == "shop" and offers):
        opened_shops = [_str(x) for x in _as_list(cache.get("opened_shops"))]
        cache["opened_shops"] = _append_guard(opened_shops, nkey)

    # Resolve any batched [interact(openA), select([])] skips (including deferred ones whose
    # original response returned state: null) once the rewards screen is observed.
    if state.get("screen") == "rewards" and pending_skipped:
        opened_cards = [_str(x) for x in _as_list(cache.get("opened_card_offers"))]
        for of in offers:
            if of.get("kind") != "card":
                continue
            of_acts = {_str(a) for a in _as_list(of.get("actions")) if a is not None}
            if of_acts & pending_skipped:
                logical_ref = _str(of.get("parent_offer_ref")) or _str(of.get("ref"))
                opened_cards = _append_guard(opened_cards, f"{nkey}:{logical_ref}")
        cache["opened_card_offers"] = opened_cards
        cache.pop("pending_skipped_card_actions", None)
    elif state.get("screen") != "rewards":
        cache.pop("pending_skipped_card_actions", None)

    # If a rewards selection is currently open, prefer explicit selection.offer_ref and
    # offer.parent_offer_ref to identify the logical reward group; fall back to strict
    # candidate set equality only when offer_ref is absent.
    selection = _as_dict(state.get("selection"))
    if state.get("screen") == "rewards" and selection:
        opened_cards = [_str(x) for x in _as_list(cache.get("opened_card_offers"))]
        card_offers = [of for of in offers if of.get("kind") == "card"]
        sel_offer_ref = _str(selection.get("offer_ref"))
        matched = False
        if sel_offer_ref:
            for of in card_offers:
                of_ref = _str(of.get("ref"))
                parent_ref = _str(of.get("parent_offer_ref"))
                if sel_offer_ref in (of_ref, parent_ref):
                    logical_ref = parent_ref or of_ref
                    opened_cards = _append_guard(opened_cards, f"{nkey}:{logical_ref}")
                    matched = True
            if not matched:
                opened_cards = _append_guard(opened_cards, f"{nkey}:{sel_offer_ref}")
                matched = True
        else:
            cand_set = {_str(c) for c in _as_list(selection.get("candidates")) if c is not None}
            if cand_set:
                for of in card_offers:
                    of_contents = {_str(c) for c in _as_list(of.get("contents")) if c is not None}
                    if of_contents and of_contents == cand_set:
                        logical_ref = _str(of.get("parent_offer_ref")) or _str(of.get("ref"))
                        opened_cards = _append_guard(opened_cards, f"{nkey}:{logical_ref}")
                        matched = True
        if not matched and len(card_offers) == 1:
            logical_ref = _str(card_offers[0].get("parent_offer_ref")) or _str(
                card_offers[0].get("ref")
            )
            opened_cards = _append_guard(opened_cards, f"{nkey}:{logical_ref}")
        cache["opened_card_offers"] = opened_cards


def _sole_claim_action(of: JsonObj, enabled_by_ref: dict[str, JsonObj]) -> JsonObj | None:
    if of.get("requires_selection") is True:
        return None
    of_actions = _as_list(of.get("actions"))
    if len(of_actions) != 1:
        return None
    act = enabled_by_ref.get(_str(of_actions[0]))
    if act is None:
        return None
    subject = act.get("subject")
    if subject is not None and subject != of.get("ref"):
        return None
    return act


def _has_relic(state: JsonObj, objects: JsonObj, definition_id: str) -> bool:
    return any(
        _as_dict(objects.get(_str(rref))).get("definition_id") == definition_id
        for rref in _as_list(state.get("relics"))
    )


def _auto_gold_blocked(state: JsonObj, objects: JsonObj) -> bool:
    return _has_relic(state, objects, "RELIC.ECTOPLASM")


def _auto_potion_blocked(state: JsonObj, objects: JsonObj) -> bool:
    return _has_relic(state, objects, "RELIC.BELT_BUCKLE") or _has_relic(
        state, objects, "RELIC.SOZU"
    )


def _next_auto_step(
    payload: JsonObj,
    *,
    opened_shops: set[str],
    opened_card_offers: set[str],
    allow_stateful_auto: bool,
    skip_card_open: bool,
    stop_before_travel: bool = False,
) -> tuple[JsonObj, str, tuple[str, str] | None] | None:
    """Return one strictly mechanical, zero-branch Run step, or None if a decision is needed."""
    outcome = _as_dict(payload.get("outcome"))
    if outcome.get("status") != "completed":
        return None
    state = _as_dict(payload.get("state"))
    if (
        state.get("phase") != "run"
        or state.get("control") != "ready"
        or state.get("selection") is not None
    ):
        return None
    screen = _str(state.get("screen"))
    prog = _as_dict(state.get("progress"))
    room_type = _str(prog.get("room_type"))
    nkey = _node_key(state, payload)
    player = _as_dict(state.get("player"))
    empty_potions = _int(player.get("empty_potion_slot_count"))
    objects = _as_dict(payload.get("objects"))
    actions = [_as_dict(a) for a in _as_list(state.get("actions"))]
    enabled = [a for a in actions if a.get("enabled", True)]
    enabled_by_ref = {_str(a.get("ref")): a for a in enabled}
    offers = [_as_dict(o) for o in _as_list(state.get("offers"))]

    # 1. Battle rewards: claim unambiguous relics, gold, and fitting potions before card choice,
    # or open the sole card offer once those rewards are settled.
    if screen == "rewards" and room_type in ("monster", "elite", "boss") and offers:
        potion_offers = [of for of in offers if of.get("kind") == "potion"]
        claim_kinds = ["relic"]
        if not _auto_gold_blocked(state, objects):
            claim_kinds.append("gold")
        if not _auto_potion_blocked(state, objects) and 0 < len(potion_offers) <= empty_potions:
            claim_kinds.append("potion")
        for kind in claim_kinds:
            for of in offers:
                if of.get("kind") == kind:
                    act = _sole_claim_action(of, enabled_by_ref)
                    if act is not None:
                        return (
                            {"kind": "interact", "action": _str(act.get("ref"))},
                            f"claim {kind}: {_str(act.get('label'))}",
                            None,
                        )
        if (
            allow_stateful_auto
            and not skip_card_open
            and len(offers) == 1
            and offers[0].get("kind") == "card"
            and offers[0].get("requires_selection") is True
        ):
            of = offers[0]
            of_actions = _as_list(of.get("actions"))
            logical_ref = _str(of.get("parent_offer_ref")) or _str(of.get("ref"))
            oref = f"{nkey}:{logical_ref}"
            if len(of_actions) == 1 and oref not in opened_card_offers:
                act = enabled_by_ref.get(_str(of_actions[0]))
                if act is not None and act.get("subject") == of.get("ref"):
                    return (
                        {"kind": "interact", "action": _str(act.get("ref"))},
                        f"open card reward: {_str(act.get('label'))}",
                        ("card", oref),
                    )

    # 2. Event reward potions when all offered potions fit into empty slots.
    if (
        screen == "rewards"
        and room_type == "event"
        and offers
        and not _auto_potion_blocked(state, objects)
    ):
        if 0 < len(offers) <= empty_potions:
            claims = {_str(a.get("ref")): a for a in enabled if a.get("operation") != "proceed"}
            if len(claims) == len(offers) and all(
                of.get("kind") == "potion"
                and len(_as_list(of.get("actions"))) == 1
                and _str(_as_list(of.get("actions"))[0]) in claims
                and claims[_str(_as_list(of.get("actions"))[0])].get("subject") == of.get("ref")
                for of in offers
            ):
                act = claims[_str(_as_list(offers[0].get("actions"))[0])]
                return (
                    {"kind": "interact", "action": _str(act.get("ref"))},
                    f"claim event potion: {_str(act.get('label'))}",
                    None,
                )

    # 2b. After an explicit card-reward skip (select []), if the rewards screen has only a
    # single already-declined card offer and the only other enabled action is proceed, click
    # proceed in the same --auto call. Require len(offers) == 1 so multi-offer screens
    # (e.g., two card offers that were both opened earlier) can never be abandoned.
    if allow_stateful_auto and skip_card_open and screen == "rewards" and len(offers) == 1:
        of = offers[0]
        if of.get("kind") == "card" and of.get("requires_selection") is True:
            of_ref = _str(of.get("ref"))
            parent_ref = _str(of.get("parent_offer_ref"))
            logical_ref = parent_ref or of_ref
            if f"{nkey}:{logical_ref}" in opened_card_offers:
                declined_offer_refs: set[str] = {r for r in (of_ref, parent_ref) if r}
                declined_action_refs: set[str] = {
                    _str(a_ref) for a_ref in _as_list(of.get("actions")) if a_ref is not None
                }
                proceed_acts = [a for a in enabled if a.get("operation") == "proceed"]
                other_acts = [a for a in enabled if a.get("operation") != "proceed"]
                if len(proceed_acts) == 1 and all(
                    _str(a.get("ref")) in declined_action_refs
                    or (
                        _str(a.get("subject")) != ""
                        and _str(a.get("subject")) in declined_offer_refs
                    )
                    for a in other_acts
                ):
                    act = proceed_acts[0]
                    return (
                        {"kind": "interact", "action": _str(act.get("ref"))},
                        f"proceed after card skip: {_str(act.get('label'))}",
                        None,
                    )

    if offers:
        return None

    # 3. Unopened real shop entrance (at most once per map node; use POTION.FOUL_POTION
    # first if usable). Require room_type == "shop" so FakeMerchant events never auto-fight.
    all_ops = {_str(a.get("operation")) for a in actions if a.get("operation") is not None}
    enabled_ops = {_str(a.get("operation")) for a in enabled if a.get("operation") is not None}
    shop_ops = {"open_shop", "close_shop", "leave_shop"}
    is_shop_entrance = (
        room_type == "shop"
        and {"open_shop", "leave_shop"} <= all_ops
        and "close_shop" not in enabled_ops
        and all(_str(a.get("operation")) in shop_ops for a in enabled)
    )
    if allow_stateful_auto and nkey not in opened_shops and is_shop_entrance:
        opening = next((a for a in enabled if a.get("operation") == "open_shop"), None)
        if opening is not None:
            if not _auto_gold_blocked(state, objects):
                for pref_raw in _as_list(state.get("potions")):
                    pref = _str(pref_raw)
                    pot = _as_dict(objects.get(pref))
                    if (
                        pot.get("kind") == "potion"
                        and pot.get("definition_id") == "POTION.FOUL_POTION"
                        and pot.get("usable") is True
                        and pot.get("needs_target") is False
                    ):
                        return (
                            {"kind": "use_potion", "potion": pref},
                            f"use merchant potion: {_str(pot.get('name'))}",
                            None,
                        )
            return (
                {"kind": "interact", "action": _str(opening.get("ref"))},
                f"open shop: {_str(opening.get('label'))}",
                ("shop", nkey),
            )

    # 4. Single legal map destination.
    if screen == "map" and not stop_before_travel:
        dest_acts = [a for a in enabled if a.get("destination") is not None]
        top_map = _as_dict(payload.get("map"))
        legal = _as_list(top_map.get("legal_destinations"))
        if len(legal) == 1 and len(dest_acts) == 1 and dest_acts[0].get("destination") == legal[0]:
            act = dest_acts[0]
            return (
                {"kind": "interact", "action": _str(act.get("ref"))},
                f"travel sole path -> {legal[0]}",
                None,
            )

    # 5. Treasure chest open or sole unambiguous chest relic claim.
    if screen == "treasure":
        chests = [a for a in enabled if a.get("operation") == "open_chest"]
        if len(chests) == 1:
            act = chests[0]
            return (
                {"kind": "interact", "action": _str(act.get("ref"))},
                f"open chest: {_str(act.get('label'))}",
                None,
            )
        if room_type == "treasure":
            avail = [a for a in enabled if a.get("operation") != "proceed"]
            if len(avail) == 1:
                act = avail[0]
                subj = _str(act.get("subject"))
                relic_refs = {_str(r) for r in _as_list(state.get("relics"))}
                if subj and subj not in relic_refs:
                    obj = _as_dict(objects.get(subj))
                    if obj.get("kind") == "relic":
                        return (
                            {"kind": "interact", "action": _str(act.get("ref"))},
                            f"claim chest relic: {_str(obj.get('name'))}",
                            None,
                        )

    # 6. Sole proceed action.
    if len(enabled) == 1 and enabled[0].get("operation") == "proceed":
        act = enabled[0]
        return (
            {"kind": "interact", "action": _str(act.get("ref"))},
            f"proceed: {_str(act.get('label'))}",
            None,
        )

    # 7. Post-final-boss Architect epilogue: single-option pure-continue dialogue pages whose
    # native EventOptions omit operation="proceed" until WinRun completes the run.
    ev = _as_dict(state.get("event"))
    act_num = prog.get("act")
    acts_num = prog.get("acts")
    bosses_left = prog.get("bosses_left")
    if (
        screen == "event"
        and room_type == "event"
        and ev.get("definition_id") == _ARCHITECT_EVENT_ID
        and isinstance(act_num, int)
        and not isinstance(act_num, bool)
        and isinstance(acts_num, int)
        and not isinstance(acts_num, bool)
        and act_num == acts_num
        and isinstance(bosses_left, int)
        and not isinstance(bosses_left, bool)
        and bosses_left == 0
        and prog.get("definition_id") == _GLORY_ACT_ID
        and len(enabled) == 1
    ):
        act = enabled[0]
        op = act.get("operation")
        if (
            act.get("destination") is None
            and act.get("cost") is None
            and not _as_list(act.get("targets"))
            and op in (None, "proceed")
        ):
            return (
                {"kind": "interact", "action": _str(act.get("ref"))},
                f"architect epilogue: {_str(act.get('label'))}",
                None,
            )

    return None


def _uncertain_auto_reply(message: str) -> JsonObj:
    return {
        "outcome": {
            "status": "unknown",
            "reason": {"code": "execution_unconfirmed", "message": message},
            "suggested_actions": [
                {"message": "Inspect the current state before submitting another action."}
            ],
        },
        "state": None,
    }


def _is_intermediate_auto_step(
    current: JsonObj,
    step: JsonObj,
    desc: str,
    *,
    opened_card_offers: set[str],
    allow_stateful_auto: bool,
    skip_card_open: bool,
) -> bool:
    """Return True only when another strictly auto-advanceable step is guaranteed to follow."""
    if desc.startswith(("use merchant potion:", "architect epilogue:")):
        return True
    if not desc.startswith(("claim gold:", "claim potion:", "claim event potion:")):
        return False
    state = _as_dict(current.get("state"))
    if state.get("screen") != "rewards":
        return False
    claimed_act = _str(step.get("action"))
    if not claimed_act:
        return False
    prog = _as_dict(state.get("progress"))
    room_type = _str(prog.get("room_type"))
    nkey = _node_key(state, current)
    player = _as_dict(state.get("player"))
    empty_potions = _int(player.get("empty_potion_slot_count"))
    if desc.startswith(("claim potion:", "claim event potion:")):
        empty_potions = max(0, empty_potions - 1)
    objects = _as_dict(current.get("objects"))
    actions = [_as_dict(a) for a in _as_list(state.get("actions"))]
    enabled = [a for a in actions if a.get("enabled", True)]
    rem_enabled = [a for a in enabled if _str(a.get("ref")) != claimed_act]
    rem_by_ref = {_str(a.get("ref")): a for a in rem_enabled}
    offers = [_as_dict(o) for o in _as_list(state.get("offers"))]
    other_offers = [
        of
        for of in offers
        if claimed_act not in {_str(a) for a in _as_list(of.get("actions")) if a is not None}
    ]
    if not other_offers:
        return len(rem_enabled) == 1 and rem_enabled[0].get("operation") == "proceed"
    if room_type == "event":
        if _auto_potion_blocked(state, objects) or not (0 < len(other_offers) <= empty_potions):
            return False
        claims = {_str(a.get("ref")): a for a in rem_enabled if a.get("operation") != "proceed"}
        return len(claims) == len(other_offers) and all(
            of.get("kind") == "potion"
            and len(_as_list(of.get("actions"))) == 1
            and _str(_as_list(of.get("actions"))[0]) in claims
            and claims[_str(_as_list(of.get("actions"))[0])].get("subject") == of.get("ref")
            for of in other_offers
        )
    if room_type not in ("monster", "elite", "boss"):
        return False
    rem_potions = [of for of in other_offers if of.get("kind") == "potion"]
    claim_kinds = ["relic"]
    if not _auto_gold_blocked(state, objects):
        claim_kinds.append("gold")
    if not _auto_potion_blocked(state, objects) and 0 < len(rem_potions) <= empty_potions:
        claim_kinds.append("potion")
    for kind in claim_kinds:
        for of in other_offers:
            if of.get("kind") == kind and _sole_claim_action(of, rem_by_ref) is not None:
                return True
    if (
        allow_stateful_auto
        and not skip_card_open
        and len(other_offers) == 1
        and other_offers[0].get("kind") == "card"
        and other_offers[0].get("requires_selection") is True
    ):
        of = other_offers[0]
        of_actions = _as_list(of.get("actions"))
        logical_ref = _str(of.get("parent_offer_ref")) or _str(of.get("ref"))
        oref = f"{nkey}:{logical_ref}"
        if len(of_actions) == 1 and oref not in opened_card_offers:
            act = rem_by_ref.get(_str(of_actions[0]))
            if act is not None and act.get("subject") == of.get("ref"):
                return True
    return False


def _is_boss2_map_boundary(
    state: JsonObj,
    map_obj: JsonObj,
    *,
    dest: str | None = None,
) -> bool:
    if _str(state.get("phase")) != "run":
        return False
    prog = _as_dict(state.get("progress"))
    if _opt_int(prog.get("bosses_left")) != 1:
        return False
    if _str(prog.get("room_type")).lower() != "boss":
        return False
    if len(_as_list(map_obj.get("bosses"))) >= 2:
        return True
    nodes_by_pos = {
        _str(_as_dict(raw).get("position")): _str(_as_dict(raw).get("room_type")).lower()
        for raw in _as_list(map_obj.get("nodes"))
        if _as_dict(raw).get("position") is not None
    }
    if dest is not None:
        return nodes_by_pos.get(dest) == "boss"
    legal_dests = [_str(x) for x in _as_list(map_obj.get("legal_destinations")) if x is not None]
    return bool(legal_dests) and all(nodes_by_pos.get(d) == "boss" for d in legal_dests)


def _is_boss2_boundary(
    state: JsonObj,
    map_obj: JsonObj,
    *,
    seen_bosses_gt1: bool,
    allow_map_evidence: bool = True,
    dest: str | None = None,
) -> bool:
    if _str(state.get("phase")) != "run":
        return False
    prog = _as_dict(state.get("progress"))
    if _opt_int(prog.get("bosses_left")) != 1:
        return False
    if seen_bosses_gt1:
        return True
    if not allow_map_evidence:
        return False
    return _is_boss2_map_boundary(state, map_obj, dest=dest)


def _is_travel_to_boss2(
    current: JsonObj,
    step_desc: str,
    *,
    seen_bosses_gt1: bool,
    allow_map_evidence: bool = True,
) -> bool:
    if not step_desc.startswith("travel sole path -> "):
        return False
    dest = step_desc.removeprefix("travel sole path -> ").strip()
    return _is_boss2_boundary(
        _as_dict(current.get("state")),
        _extract_map_obj(current),
        seen_bosses_gt1=seen_bosses_gt1,
        dest=dest,
        allow_map_evidence=allow_map_evidence,
    )


def _map_boss_row(map_obj: JsonObj) -> int | None:
    nodes = [_as_dict(raw) for raw in _as_list(map_obj.get("nodes"))]
    if not nodes:
        return None
    all_rows: list[int] = []
    boss_rows: list[int] = []
    for node in nodes:
        row = _map_row(_str(node.get("position")))
        if row is None:
            continue
        all_rows.append(row)
        if _str(node.get("room_type")).lower() == "boss":
            boss_rows.append(row)
    if boss_rows:
        return min(boss_rows)
    return max(all_rows) if all_rows else None


def _extract_map_obj(payload: JsonObj) -> JsonObj:
    top_map = _as_dict(payload.get("map"))
    if top_map:
        return top_map
    return _as_dict(_as_dict(payload.get("data")).get("map"))


def _resolve_boss_row(
    state: JsonObj,
    map_obj: JsonObj,
    cache: JsonObj | None = None,
) -> int | None:
    boss_row = _map_boss_row(map_obj)
    if boss_row is not None:
        return boss_row
    if cache is not None:
        cur_act = _opt_int(_as_dict(state.get("progress")).get("act"))
        cached_mbr = _as_dict(cache.get("map_boss_row"))
        if cur_act is not None and _opt_int(cached_mbr.get("act")) == cur_act:
            return _opt_int(cached_mbr.get("row"))
    return None


def _near_hard_relay_boundary(
    state: JsonObj,
    map_obj: JsonObj,
    cache: JsonObj | None = None,
    *,
    stop_on_act_change: bool = False,
    stop_before_boss2: bool = False,
    boss2_stopping: bool = False,
) -> bool:
    if not (stop_on_act_change or stop_before_boss2):
        return False
    prog = _as_dict(state.get("progress"))
    act = _opt_int(prog.get("act"))
    acts = _opt_int(prog.get("acts"))
    current_row = _map_row(_str(prog.get("position")))
    boss_row = _resolve_boss_row(state, map_obj, cache)
    in_boss_room = _str(prog.get("room_type")).lower() == "boss" or (
        boss_row is not None and current_row is not None and current_row >= boss_row
    )
    if in_boss_room and not boss2_stopping:
        return True
    if (
        act is not None
        and acts is not None
        and acts >= 1
        and act == acts
        and boss_row is not None
        and current_row is not None
        and boss_row - 3 <= current_row < boss_row - 1
    ):
        return True
    return False


def _should_relay_recommend(
    state: JsonObj,
    map_obj: JsonObj,
    cache: JsonObj | None,
    *,
    calls: int,
    relay_calls: int | None,
    stop_on_act_change: bool,
    stop_before_boss2: bool,
    act_change_stopping: bool = False,
    boss2_stopping: bool = False,
    relay_before_boss: int | None = None,
    relay_before_elite: int | None = None,
) -> bool:
    if _str(state.get("phase")) != "run" or state.get("selection") is not None:
        return False
    if act_change_stopping or boss2_stopping:
        return False
    if _str(state.get("screen")) == "map" and map_obj:
        legal_dests = [
            _str(x) for x in _as_list(map_obj.get("legal_destinations")) if x is not None
        ]
        if legal_dests:
            room_types_by_pos: dict[str, str] = {}
            for raw_node in _as_list(map_obj.get("nodes")):
                node = _as_dict(raw_node)
                npos = _str(node.get("position"))
                if npos:
                    room_types_by_pos[npos] = _str(node.get("room_type")).lower()
            if (
                relay_before_boss is not None
                and relay_before_boss > 0
                and calls >= relay_before_boss
                and all(room_types_by_pos.get(dest) == "boss" for dest in legal_dests)
            ):
                return True
            cur_act = _int(_as_dict(state.get("progress")).get("act"), -1)
            if (
                relay_before_elite is not None
                and relay_before_elite > 0
                and cur_act >= 2
                and calls >= relay_before_elite
                and len(legal_dests) == 1
                and room_types_by_pos.get(legal_dests[0]) == "elite"
            ):
                return True
    if relay_calls is None or relay_calls <= 0 or calls < relay_calls:
        return False
    if calls < relay_calls + TAIL_GUARD_EXTRA_CALLS and _near_hard_relay_boundary(
        state,
        map_obj,
        cache,
        stop_on_act_change=stop_on_act_change,
        stop_before_boss2=stop_before_boss2,
        boss2_stopping=boss2_stopping,
    ):
        return False
    return True


def _relic_extras(re_obj: JsonObj) -> list[str]:
    extras: list[str] = []
    relic_fields = (
        "counter",
        "status",
        "stack_count",
        "used_this_combat",
        "is_used_up",
        "is_melted",
    )
    for k in relic_fields:
        val = re_obj.get(k)
        if (
            val is not None
            and val is not False
            and not (k == "stack_count" and val == 1)
            and not (k == "status" and val == "normal")
        ):
            extras.append(f"{k}={val}")
    return extras


def _run_auto_advance(
    url: str,
    payload: JsonObj,
    cache: JsonObj,
    *,
    allow_stateful_auto: bool,
    skip_card_open: bool,
    max_steps: int = 12,
    stop_on_act_change: bool = False,
    initial_prev_act: int = -1,
    stop_before_boss2: bool = False,
    initial_prev_bosses_left: int | None = None,
    handoff_trim: bool = False,
    relay_calls: int | None = None,
    relay_before_boss: int | None = None,
    relay_before_elite: int | None = None,
) -> tuple[JsonObj, list[str]]:
    """Advance strictly deterministic mechanical Run steps after a completed call."""
    _reset_session_if_new_run(payload, cache)
    _record_observed_auto_guards(payload, cache)
    next_calls = _int(cache.get("calls")) + 1
    opened_shops_list = [_str(x) for x in _as_list(cache.get("opened_shops"))]
    opened_card_offers_list = [_str(x) for x in _as_list(cache.get("opened_card_offers"))]
    log: list[str] = []
    current = payload
    endpoint = f"{url.rstrip('/')}/tools/run_act"
    last_skipped_guidance = False

    def _record_guard(guard: tuple[str, str] | None) -> None:
        nonlocal opened_shops_list, opened_card_offers_list
        if guard is None:
            return
        gkind, gkey = guard
        if gkind == "shop":
            opened_shops_list = _append_guard(opened_shops_list, gkey)
        elif gkind == "card":
            opened_card_offers_list = _append_guard(opened_card_offers_list, gkey)

    caller_outcome = _as_dict(payload.get("outcome"))
    caller_completed_steps = caller_outcome.get("completed_steps")
    initial_nkey = _node_key(_as_dict(payload.get("state")), payload)
    cur_prog = _as_dict(_as_dict(current.get("state")).get("progress"))
    cur_act = _int(cur_prog.get("act"), -1)
    cur_bosses_left = _opt_int(cur_prog.get("bosses_left"))
    seen_bosses_gt1 = (initial_prev_bosses_left is not None and initial_prev_bosses_left > 1) or (
        cur_bosses_left is not None and cur_bosses_left > 1
    )
    if stop_on_act_change and initial_prev_act >= 0 and cur_act > initial_prev_act:
        cache["opened_shops"] = opened_shops_list[-32:]
        cache["opened_card_offers"] = opened_card_offers_list[-32:]
        return current, log

    for step_idx in range(max_steps):
        cur_state_step = _as_dict(current.get("state"))
        cur_nkey = _node_key(cur_state_step, current)
        cur_map_step = _extract_map_obj(current)
        cur_prog_step = _as_dict(cur_state_step.get("progress"))
        cur_act_step = _int(cur_prog_step.get("act"), -1)
        if cur_map_step and cur_act_step >= 0:
            step_boss_row = _map_boss_row(cur_map_step)
            if step_boss_row is not None:
                cache["map_boss_row"] = {"act": cur_act_step, "row": step_boss_row}
        cur_boss2_stopping = stop_before_boss2 and _is_boss2_boundary(
            cur_state_step,
            cur_map_step,
            seen_bosses_gt1=seen_bosses_gt1,
            allow_map_evidence=(initial_prev_bosses_left is None),
        )
        stop_before_travel = _should_relay_recommend(
            cur_state_step,
            cur_map_step,
            cache,
            calls=next_calls,
            relay_calls=relay_calls,
            stop_on_act_change=stop_on_act_change,
            stop_before_boss2=stop_before_boss2,
            boss2_stopping=cur_boss2_stopping,
            relay_before_boss=relay_before_boss,
            relay_before_elite=relay_before_elite,
        )
        step_skip_card_open = skip_card_open and cur_nkey == initial_nkey
        nxt = _next_auto_step(
            current,
            opened_shops=set(opened_shops_list),
            opened_card_offers=set(opened_card_offers_list),
            allow_stateful_auto=allow_stateful_auto,
            skip_card_open=step_skip_card_open,
            stop_before_travel=stop_before_travel,
        )
        if nxt is None:
            break
        step, desc, guard = nxt
        if stop_before_boss2 and _is_travel_to_boss2(
            current,
            desc,
            seen_bosses_gt1=seen_bosses_gt1,
            allow_map_evidence=(initial_prev_bosses_left is None),
        ):
            log.append("stopped before boss 2")
            break
        body = json.dumps({"steps": [step]}, ensure_ascii=False)
        is_intermediate = step_idx + 1 < max_steps and _is_intermediate_auto_step(
            current,
            step,
            desc,
            opened_card_offers=set(opened_card_offers_list),
            allow_stateful_auto=allow_stateful_auto,
            skip_card_open=step_skip_card_open,
        )
        if is_intermediate:
            step_endpoint = f"{endpoint}?guidance=0"
        elif handoff_trim:
            step_endpoint = f"{endpoint}?guidance=same_role"
        else:
            step_endpoint = endpoint
        code, text = _http_post(step_endpoint, body)
        if code != 200:
            _record_guard(guard)
            if caller_outcome.get("status") == "completed" and caller_completed_steps is not None:
                log.insert(0, f"caller_completed_steps={caller_completed_steps}")
            log.append(f"uncertain (HTTP {code}) during {desc}")
            current = _uncertain_auto_reply(
                f"Auto-advance step '{desc}' got HTTP {code}; state is unconfirmed."
            )
            last_skipped_guidance = False
            break
        try:
            next_payload = _as_dict(json.loads(text))
        except json.JSONDecodeError:
            _record_guard(guard)
            if caller_outcome.get("status") == "completed" and caller_completed_steps is not None:
                log.insert(0, f"caller_completed_steps={caller_completed_steps}")
            log.append(f"uncertain (bad JSON) during {desc}")
            current = _uncertain_auto_reply(
                f"Auto-advance step '{desc}' returned invalid JSON; state is unconfirmed."
            )
            last_skipped_guidance = False
            break
        next_outcome = _as_dict(next_payload.get("outcome"))
        out_status = _str(next_outcome.get("status"))
        if out_status != "completed":
            # Only burn a one-shot guard if execution may have occurred; never on rejected
            # or on stopped with 0 completed steps.
            no_exec = out_status == "rejected" or (
                out_status == "stopped" and _int(next_outcome.get("completed_steps")) == 0
            )
            if not no_exec:
                _record_guard(guard)
            if caller_outcome.get("status") == "completed" and caller_completed_steps is not None:
                log.insert(0, f"caller_completed_steps={caller_completed_steps}")
            reason_code = _str(_as_dict(next_outcome.get("reason")).get("code"))
            suffix = f" ({reason_code})" if reason_code else ""
            # Propagate the latest payload (including state: null on busy/paused);
            # render_reply reports CALLER_OUTCOME separately so caller receipts stay intact.
            current = next_payload
            last_skipped_guidance = False
            log.append(f"auto stopped on {desc}: {out_status}{suffix}")
            break
        _record_guard(guard)
        if next_payload.get("state") == current.get("state"):
            log.append(f"no-progress on {desc}")
            break
        log.append(desc)
        current = next_payload
        last_skipped_guidance = is_intermediate
        _record_observed_auto_guards(current, cache)
        for x in _as_list(cache.get("opened_shops")):
            opened_shops_list = _append_guard(opened_shops_list, _str(x))
        for x in _as_list(cache.get("opened_card_offers")):
            opened_card_offers_list = _append_guard(opened_card_offers_list, _str(x))
        next_prog = _as_dict(_as_dict(current.get("state")).get("progress"))
        next_act = _int(next_prog.get("act"), -1)
        next_bosses_left = _opt_int(next_prog.get("bosses_left"))
        if next_bosses_left is not None and next_bosses_left > 1:
            seen_bosses_gt1 = True
        if stop_on_act_change and cur_act >= 0 and next_act > cur_act:
            log.append(f"act changed ({cur_act} -> {next_act})")
            break
        if next_act >= 0:
            cur_act = next_act

    cur_outcome = _as_dict(current.get("outcome"))
    cur_state = _as_dict(current.get("state"))
    if (
        last_skipped_guidance
        and cur_outcome.get("status") == "completed"
        and cur_state
        and _str(cur_state.get("phase")) != "terminal"
    ):
        icode, itext = _http_post(f"{url.rstrip('/')}/tools/run_inspect", '{"area":"state"}')
        if icode == 200:
            try:
                inspected = _as_dict(json.loads(itext))
            except json.JSONDecodeError:
                inspected = {}
            if (
                _as_dict(inspected.get("outcome")).get("status") == "completed"
                and "guidance" in inspected
            ):
                current = dict(current)
                current["guidance"] = inspected["guidance"]

    if (
        log
        and current is not payload
        and caller_outcome.get("status") == "completed"
        and caller_completed_steps is not None
        and not log[0].startswith("caller_completed_steps=")
    ):
        log.insert(0, f"caller_completed_steps={caller_completed_steps}")
    cache["opened_shops"] = opened_shops_list[-32:]
    cache["opened_card_offers"] = opened_card_offers_list[-32:]
    return current, log


def _active_selection_offer_info(state: JsonObj, sel: JsonObj) -> tuple[set[str], set[str], bool]:
    """Return (active_offer_refs, active_action_refs, can_reroll) for an open selection."""
    if not sel:
        return set(), set(), False
    offers = [_as_dict(o) for o in _as_list(state.get("offers"))]
    sel_offer_ref = _str(sel.get("offer_ref"))
    cand_set = {_str(c) for c in _as_list(sel.get("candidates")) if c is not None}
    matched: list[JsonObj] = []
    if sel_offer_ref:
        for of in offers:
            if sel_offer_ref in (_str(of.get("ref")), _str(of.get("parent_offer_ref"))):
                matched.append(of)
    elif cand_set:
        for of in offers:
            if of.get("kind") != "card":
                continue
            of_contents = {_str(c) for c in _as_list(of.get("contents")) if c is not None}
            if of_contents and of_contents == cand_set:
                matched.append(of)
    if not matched and not sel_offer_ref and state.get("screen") == "rewards":
        card_offers = [
            of for of in offers if of.get("kind") == "card" and of.get("requires_selection") is True
        ]
        if len(card_offers) == 1:
            of_contents = {
                _str(c) for c in _as_list(card_offers[0].get("contents")) if c is not None
            }
            if not of_contents or not cand_set or of_contents == cand_set:
                matched.append(card_offers[0])

    active_offer_refs: set[str] = set()
    active_action_refs: set[str] = set()
    can_reroll = False
    if sel_offer_ref:
        active_offer_refs.add(sel_offer_ref)
    for of in matched:
        oref = _str(of.get("ref"))
        pref = _str(of.get("parent_offer_ref"))
        if oref:
            active_offer_refs.add(oref)
        if pref:
            active_offer_refs.add(pref)
        for act_ref in _as_list(of.get("actions")):
            if act_ref is not None:
                active_action_refs.add(_str(act_ref))
        if of.get("can_reroll") is True:
            can_reroll = True
    return active_offer_refs, active_action_refs, can_reroll


def _guidance_subjects(g: JsonObj) -> list[str]:
    subjects: list[str] = []
    for raw in _as_list(g.get("subjects")):
        if isinstance(raw, str) and raw:
            if raw not in subjects:
                subjects.append(raw)
        elif isinstance(raw, dict):
            did = _str(_as_dict(cast(object, raw)).get("definition_id"))
            if did and did not in subjects:
                subjects.append(did)
    if subjects:
        return subjects
    gname = _str(g.get("name"))
    if gname and _NATIVE_DEF_ID_RE.fullmatch(gname):
        return [gname]
    gbody = _str(g.get("body")).lstrip("` \t\r\n")
    m_lead = _NATIVE_DEF_ID_RE.match(gbody)
    if m_lead:
        return [m_lead.group(0)]
    return []


def _collect_object_dids(refs: list[object], objects: JsonObj) -> set[str]:
    out: set[str] = set()
    visited: set[str] = set()

    def _visit(ref: str) -> None:
        if not ref or ref in visited:
            return
        visited.add(ref)
        obj = _as_dict(objects.get(ref))
        did = _str(obj.get("definition_id"))
        if did:
            out.add(did)
        if obj.get("kind") == "bundle":
            for mref in _as_list(obj.get("members")):
                _visit(_str(mref))

    for raw in refs:
        _visit(_str(raw))
    return out


class _DeferredGuidanceEntry(NamedTuple):
    line: str
    priority: int
    order: int
    gid: str
    prev_seen_present: bool
    prev_seen_val: object
    new_hash: str
    added_first_act: bool
    added_subjects: bool
    first_act: int | None
    subjects: tuple[str, ...]


class _DeferredDefEntry(NamedTuple):
    line: str
    dkey: str
    prev_present: bool
    prev_val: object
    new_val: str


class _DeferredGenEntry(NamedTuple):
    line: str
    gsig: str


class _DeferredMechEntry(NamedTuple):
    line: str
    msig: str
    priority: int
    order: int
    is_static: bool = False
    prev_in_static: bool = False


def _map_encounter_ids(map_obj: JsonObj, field: str) -> set[str]:
    out: set[str] = set()
    for raw in _as_list(map_obj.get(field)):
        did = _str(_as_dict(raw).get("definition_id"))
        if did:
            out.add(did)
    return out


def _collect_immediate_decision_ids(
    state: JsonObj,
    objects: JsonObj,
    encounter: JsonObj,
) -> set[str]:
    """Return definition IDs for immediate decision targets (excluding map pools and player)."""
    immediate_ids: set[str] = set()
    ev_did = _str(_as_dict(state.get("event")).get("definition_id"))
    if ev_did:
        immediate_ids.add(ev_did)
    offer_refs: list[object] = []
    for raw_of in _as_list(state.get("offers")):
        offer_refs.extend(_as_list(_as_dict(raw_of).get("contents")))
    immediate_ids.update(_collect_object_dids(offer_refs, objects))
    sel_obj = _as_dict(state.get("selection"))
    immediate_ids.update(_collect_object_dids(_as_list(sel_obj.get("candidates")), objects))
    action_subjs = [_as_dict(a).get("subject") for a in _as_list(state.get("actions"))]
    immediate_ids.update(_collect_object_dids(action_subjs, objects))
    enc_did = _str(encounter.get("definition_id"))
    if enc_did:
        immediate_ids.add(enc_did)
    for raw_en in _as_list(state.get("enemies")) + _as_list(state.get("inactive_enemies")):
        edid = _str(_as_dict(raw_en).get("definition_id"))
        if edid:
            immediate_ids.add(edid)
    return immediate_ids


def _collect_guidance_scope(
    state: JsonObj,
    objects: JsonObj,
    encounter: JsonObj,
    map_obj: JsonObj,
) -> tuple[set[str], set[str]]:
    """Return (active_screen_ids, owned_passive_ids) for segment-start guidance pruning."""
    active_screen_ids = _collect_immediate_decision_ids(state, objects, encounter)
    player_did = _str(_as_dict(state.get("player")).get("definition_id"))
    if player_did:
        active_screen_ids.add(player_did)
    active_screen_ids.update(_map_encounter_ids(map_obj, "bosses"))
    owned_refs = _as_list(state.get("deck")) + _as_list(state.get("relics"))
    owned_passive_ids = _collect_object_dids(owned_refs, objects) - active_screen_ids
    return active_screen_ids, owned_passive_ids


class _Unset:
    pass


_UNSET = _Unset()

_OVERFLOW_CATEGORY_HEADERS: dict[str, str] = {
    "guidance": "GUIDANCE (deferred):",
    "pile_rules": "PILE_CARD_RULES (deferred):",
    "generated": "GENERATED (deferred):",
    "mechanisms": "MECHANISMS (deferred):",
    "body": "BODY (deferred):",
}


def _split_utf8_prefix(text: str, max_utf8_bytes: int) -> tuple[str, str]:
    if max_utf8_bytes <= 0:
        return "", text
    encoded = text.encode("utf-8")
    if len(encoded) <= max_utf8_bytes:
        return text, ""
    cut = max_utf8_bytes
    while cut > 0 and (encoded[cut] & 0xC0) == 0x80:
        cut -= 1
    if cut <= 0:
        return "", text
    prefix = encoded[:cut].decode("utf-8")
    return prefix, text[len(prefix) :]


def _load_overflow_items(cache: JsonObj) -> list[JsonObj]:
    items: list[JsonObj] = []
    for raw in _as_list(cache.get("overflow_items")):
        d = _as_dict(raw)
        cat = _str(d.get("cat"))
        line = d.get("line")
        if cat in _OVERFLOW_CATEGORY_HEADERS and isinstance(line, str):
            items.append(
                {
                    "cat": cat,
                    "key": _str(d.get("key")) or _hash(line),
                    "line": line,
                    "mark": _as_dict(d.get("mark")),
                }
            )
    return items


def _is_overflow_item_seen(
    item: JsonObj,
    *,
    seen_guidance: JsonObj,
    seen_defs: JsonObj,
    seen_gen: set[str],
    seen_mechs: set[str],
) -> bool:
    cat = _str(item.get("cat"))
    mark = _as_dict(item.get("mark"))
    if cat == "guidance":
        gid = _str(mark.get("gid"))
        ghash = _str(mark.get("hash"))
        return bool(gid) and bool(ghash) and seen_guidance.get(gid) == ghash
    if cat == "pile_rules":
        dkey = _str(mark.get("dkey"))
        dval = _str(mark.get("val"))
        return bool(dkey) and bool(dval) and seen_defs.get(dkey) == dval
    if cat == "generated":
        gsig = _str(mark.get("gsig"))
        return bool(gsig) and gsig in seen_gen
    if cat == "mechanisms":
        msig = _str(mark.get("msig"))
        return bool(msig) and msig in seen_mechs
    return False


def _merge_overflow_items(existing: list[JsonObj], new_items: list[JsonObj]) -> list[JsonObj]:
    merged: list[JsonObj] = list(existing)
    index_by_id: dict[tuple[str, str], int] = {
        (_str(it.get("cat")), _str(it.get("key"))): idx for idx, it in enumerate(merged)
    }
    for item in new_items:
        ident = (_str(item.get("cat")), _str(item.get("key")))
        if ident in index_by_id:
            merged[index_by_id[ident]] = item
        else:
            index_by_id[ident] = len(merged)
            merged.append(item)
    return merged


def _apply_overflow_item_mark(item: JsonObj, cache: JsonObj) -> None:
    cat = _str(item.get("cat"))
    mark = _as_dict(item.get("mark"))
    if not mark:
        return
    if cat == "guidance":
        gid = _str(mark.get("gid"))
        ghash = _str(mark.get("hash"))
        if gid and ghash:
            seen_guidance = dict(_as_dict(cache.get("guidance")))
            seen_guidance[gid] = ghash
            cache["guidance"] = seen_guidance
        first_act = mark.get("first_act")
        if gid and isinstance(first_act, int) and not isinstance(first_act, bool):
            gfa = dict(_as_dict(cache.get("guidance_first_act")))
            if gid not in gfa:
                gfa[gid] = first_act
            cache["guidance_first_act"] = gfa
        subjs = [_str(s) for s in _as_list(mark.get("subjects")) if _str(s)]
        if gid and subjs:
            gsubs = dict(_as_dict(cache.get("guidance_subjects")))
            gsubs[gid] = subjs
            cache["guidance_subjects"] = gsubs
    elif cat == "pile_rules":
        dkey = _str(mark.get("dkey"))
        dval = _str(mark.get("val"))
        if dkey and dval:
            seen_defs = dict(_as_dict(cache.get("defs")))
            seen_defs[dkey] = dval
            cache["defs"] = seen_defs
    elif cat == "generated":
        gsig = _str(mark.get("gsig"))
        if gsig:
            seen_gen = {_str(x) for x in _as_list(cache.get("gen")) if _str(x)}
            seen_gen.add(gsig)
            cache["gen"] = sorted(seen_gen)
    elif cat == "mechanisms":
        msig = _str(mark.get("msig"))
        if msig:
            seen_mechs = {_str(x) for x in _as_list(cache.get("mechs")) if _str(x)}
            seen_mechs.add(msig)
            cache["mechs"] = sorted(seen_mechs)
            if mark.get("is_static") is True:
                seen_static = {_str(x) for x in _as_list(cache.get("static_mechs")) if _str(x)}
                seen_static.add(msig)
                cache["static_mechs"] = sorted(seen_static)


def _format_overflow_notice(
    deferred_guidance: list[_DeferredGuidanceEntry],
    deferred_pile_rules: list[_DeferredDefEntry],
    deferred_gen: list[_DeferredGenEntry],
    deferred_mechs: list[_DeferredMechEntry],
    deferred_body: list[str] | None = None,
    *,
    has_session: bool = True,
    compact: bool = False,
) -> str:
    body_count = len(deferred_body) if deferred_body else 0
    if compact:
        if has_session:
            return "OVERFLOW: deferred -> `sts2_cli overflow`"
        return "OVERFLOW: omitted (--session / --no-budget)"
    parts: list[str] = []
    if deferred_guidance:
        gids = [entry.gid for entry in reversed(deferred_guidance)]
        if len(gids) <= 3:
            gid_s = ", ".join(gids)
        else:
            gid_s = f"{', '.join(gids[:3])}, +{len(gids) - 3} more"
        parts.append(f"{len(gids)} guidance ({gid_s})")
    if deferred_pile_rules:
        parts.append(f"{len(deferred_pile_rules)} pile_card_rules")
    if deferred_gen:
        parts.append(f"{len(deferred_gen)} generated")
    if deferred_mechs:
        parts.append(f"{len(deferred_mechs)} mechanisms")
    if body_count:
        label = "body line" if body_count == 1 else "body lines"
        parts.append(f"{body_count} {label}")
    summary = ", ".join(parts)
    if not has_session:
        return (
            f"OVERFLOW: omitted {summary} "
            "(pass --session <id> for `sts2_cli overflow`, or raise --max-bytes / --no-budget)."
        )
    if body_count:
        return (
            f"OVERFLOW: deferred {summary} -> read with `sts2_cli overflow` (same --url/--session)."
        )
    return (
        f"OVERFLOW: deferred {summary} "
        "-> auto-emitted next turn or `sts2_cli overflow` (same --url/--session)."
    )


def render_reply(
    payload: JsonObj,
    cache: JsonObj,
    *,
    full: bool = False,
    segment_start: bool = False,
    tool_name: str = "",
    force_map_topology: bool = False,
    handoff_trim: bool = False,
    include_mechanisms: bool = True,
    include_act_mechanisms: bool = False,
    max_bytes: int | None = DEFAULT_MAX_BYTES,
    auto_log: list[str] | None = None,
    caller_outcome: JsonObj | None = None,
    relay_calls: int | None = None,
    relay_before_boss: int | None = None,
    relay_before_elite: int | None = None,
    stop_on_act_change: bool = False,
    stop_before_boss2: bool = False,
    prev_act: int | None = None,
    prev_bosses_left: int | None | _Unset = _UNSET,
    notes: JsonObj | None = None,
    clip_notice: str | None = None,
    has_session: bool = True,
) -> str:
    effective_prev_act = prev_act if prev_act is not None else _int(cache.get("last_act"), -1)
    effective_prev_bosses_left: int | None = (
        _opt_int(cache.get("last_bosses_left"))
        if isinstance(prev_bosses_left, _Unset)
        else prev_bosses_left
    )
    if _reset_session_if_new_run(payload, cache):
        if not segment_start:
            full = True
        effective_prev_act = -1
        effective_prev_bosses_left = None
    chunks: list[tuple[str, list[str]]] = []
    lines: list[str] = []
    pile_rule_entries: list[_DeferredDefEntry] = []
    guidance_entries: list[_DeferredGuidanceEntry] = []
    gen_entries: list[_DeferredGenEntry] = []
    mech_entries: list[_DeferredMechEntry] = []
    calls = 1 if segment_start else (_int(cache.get("calls")) + 1)

    state = _as_dict(payload.get("state"))
    phase_for_rotate = _str(state.get("phase"))
    is_combat_session = tool_name.startswith("combat_") or (
        not tool_name and phase_for_rotate == "combat"
    )
    rotate_threshold = ROTATE_CALL_THRESHOLD if is_combat_session else RUN_ROTATE_CALL_THRESHOLD
    data = payload.get("data")
    data_dict = _as_dict(data)
    top_map = _as_dict(payload.get("map"))
    map_obj = top_map or _as_dict(data_dict.get("map"))
    prog = _as_dict(state.get("progress"))
    cur_act = _int(prog.get("act"), -1)
    act_changed = bool(state) and effective_prev_act >= 0 and cur_act > effective_prev_act
    seen_bosses_gt1 = effective_prev_bosses_left is not None and effective_prev_bosses_left > 1
    boss2_next = _is_boss2_boundary(
        state,
        map_obj,
        seen_bosses_gt1=seen_bosses_gt1,
        allow_map_evidence=(effective_prev_bosses_left is None),
    )
    act_change_handoff = not segment_start and act_changed and stop_on_act_change
    boss2_handoff = not segment_start and boss2_next and stop_before_boss2
    act_change_stopping = not full and act_change_handoff
    boss2_stopping = not full and boss2_handoff

    outcome = _as_dict(payload.get("outcome"))
    if clip_notice:
        lines.append(clip_notice)
    if auto_log and caller_outcome and caller_outcome != outcome:
        caller_bits = [f"status={_str(caller_outcome.get('status'))}"]
        for k in ("completed_steps", "next_step", "confirmed_steps", "uncertain_step"):
            if k in caller_outcome and caller_outcome[k] is not None:
                caller_bits.append(f"{k}={caller_outcome[k]}")
        lines.append("CALLER_OUTCOME: " + " ".join(caller_bits))
    if auto_log:
        lines.append("AUTO_ADVANCED: " + " -> ".join(auto_log))

    out_status = _str(outcome.get("status"))
    out_bits = [f"status={out_status}"]
    for k in ("completed_steps", "next_step", "confirmed_steps", "uncertain_step"):
        if k in outcome and outcome[k] is not None:
            out_bits.append(f"{k}={outcome[k]}")
    reason = _as_dict(outcome.get("reason"))
    if reason:
        out_bits.append(f"reason={reason.get('code')}: {_one_line(reason.get('message'))}")
    out_bits.append(f"session_calls={calls}")
    if handoff_trim and calls >= rotate_threshold:
        out_bits.append("ROTATE_RECOMMENDED")
    near_hard_boundary = _near_hard_relay_boundary(
        state,
        map_obj,
        cache,
        stop_on_act_change=stop_on_act_change,
        stop_before_boss2=stop_before_boss2,
        boss2_stopping=boss2_handoff,
    )
    relay_recommended = _should_relay_recommend(
        state,
        map_obj,
        cache,
        calls=calls,
        relay_calls=relay_calls,
        stop_on_act_change=stop_on_act_change,
        stop_before_boss2=stop_before_boss2,
        act_change_stopping=act_change_handoff,
        boss2_stopping=boss2_handoff,
        relay_before_boss=relay_before_boss,
        relay_before_elite=relay_before_elite,
    )
    if relay_recommended:
        out_bits.append("RELAY_RECOMMENDED")
    elif (
        phase_for_rotate == "run"
        and relay_calls is not None
        and relay_calls > 0
        and not act_change_handoff
        and not boss2_handoff
    ):
        remaining_calls = relay_calls - calls
        if 1 <= remaining_calls <= 2 and not near_hard_boundary:
            out_bits.append(f"RELAY_SOON(left={remaining_calls})")
        elif (
            state.get("selection") is not None
            and calls >= relay_calls
            and (not near_hard_boundary or calls >= relay_calls + TAIL_GUARD_EXTRA_CALLS)
        ):
            out_bits.append("RELAY_SOON(left=0)")
    lines.append("OUTCOME: " + " ".join(out_bits))
    reason_code = _str(reason.get("code"))
    reason_msg = _one_line(reason.get("message"))
    is_paused_rejection = reason_code == "control_unavailable" and "paused" in reason_msg.lower()
    if reason_code == "control_unavailable":
        if is_paused_rejection:
            lines.append(
                "CONTROL: PAUSED (game actions and run_notes writes are blocked until unpaused "
                "via in-game Start; read-only inspects still work)"
            )
        else:
            lines.append(
                "CONTROL: UNAVAILABLE (game actions and run_notes writes are blocked until "
                "control returns)"
            )
    for sug in _as_list(outcome.get("suggested_actions")):
        msg = _one_line(_as_dict(sug).get("message"))
        if msg:
            lines.append(f"  suggestion: {msg}")

    def _over_budget(text: str) -> bool:
        if max_bytes is None:
            return False
        # Reserve 1 byte for print()'s trailing newline so stdout stays <= max_bytes.
        return len(text.encode("utf-8")) + 1 > max_bytes

    if not state:
        lines.append("STATE: null")
        null_body: list[str] = []
        if data is not None:
            null_body.append("DATA: " + json.dumps(data, ensure_ascii=False))
        deferred_null_body: list[str] = []
        rendered_null = "\n".join(lines + null_body)
        if _over_budget(rendered_null):
            while _over_budget(rendered_null) and null_body:
                deferred_null_body.append(null_body.pop())
                notice_null = _format_overflow_notice(
                    [], [], [], [], deferred_null_body, has_session=has_session
                )
                rendered_null = "\n".join(lines + null_body + [notice_null])
            if _over_budget(rendered_null) and deferred_null_body:
                notice_null = _format_overflow_notice(
                    [],
                    [],
                    [],
                    [],
                    deferred_null_body,
                    has_session=has_session,
                    compact=True,
                )
                rendered_null = "\n".join(lines + null_body + [notice_null])
            if _over_budget(rendered_null):
                needed = len(rendered_null.encode("utf-8")) + 1
                raise BudgetTooSmallError(
                    f"--max-bytes ({max_bytes}) is too small for the minimal receipt "
                    f"(needs at least {needed} bytes); increase --max-bytes or pass --no-budget."
                )
        cache["calls"] = calls
        if has_session and deferred_null_body:
            existing_ovf = [] if full else _load_overflow_items(cache)
            new_null_items: list[JsonObj] = []
            seen_body_hashes: dict[str, int] = {}
            for body_line in reversed(deferred_null_body):
                bh = _hash(body_line)
                occ = seen_body_hashes.get(bh, 0)
                seen_body_hashes[bh] = occ + 1
                new_null_items.append(
                    {
                        "cat": "body",
                        "key": f"{bh}#{occ}",
                        "line": body_line,
                        "mark": {},
                    }
                )
            cache["overflow_items"] = _merge_overflow_items(existing_ovf, new_null_items)
        elif full:
            cache.pop("overflow_items", None)
        return rendered_null

    _record_observed_auto_guards(payload, cache)

    objects = _as_dict(payload.get("objects"))
    descriptions = _as_dict(payload.get("descriptions"))
    mod_descriptions = _as_dict(payload.get("modifier_descriptions"))
    upgrades = _as_dict(payload.get("upgrades"))
    generated = _as_dict(payload.get("generated"))
    mechanisms = _as_list(payload.get("mechanisms"))

    nkey = _node_key(state, payload)
    if full:
        seen_defs: JsonObj = {}
        static_mechs: set[str] = set()
        seen_mechs: set[str] = set()
        seen_gen: set[str] = set()
        seen_relics: JsonObj = {}
        seen_guidance: JsonObj = {}
        guidance_first_act: dict[str, int] = {}
        guidance_subjects: dict[str, list[str]] = {}
        last_segment_start_act = -1
        last_potions_hash = ""
        last_potions_no_usable_hash = ""
        last_piles_hash: JsonObj = {}
        last_piles_node = ""
        combat_hand_defs: dict[str, tuple[str, int | None]] = {}
        last_deck_counts: JsonObj = {}
        last_map_topo_hash = ""
        last_map_odds = ""
        last_orbs_shown = False
        last_melodies_shown = False
        last_turn_activity_shown = False
        last_end_turn_hash = ""
        last_end_turn_shown = False
        last_combat_turn: object = None
        last_base_draw = _int(cache.get("last_base_draw"), 0)
    elif segment_start:
        # Fresh conversation starting: reset conversation-local dedup state while
        # preserving run-level guards, static keyword/MACRO mechanisms, map topology hash,
        # segment act, and owned-passive guidance pruning inputs.
        seen_defs = {}
        static_mechs = {_str(x) for x in _as_list(cache.get("static_mechs")) if _str(x)}
        seen_mechs = set(static_mechs)
        seen_gen = set()
        seen_relics = {}
        seen_guidance = dict(_as_dict(cache.get("guidance")))
        guidance_first_act = {
            k: v
            for k, v in _as_dict(cache.get("guidance_first_act")).items()
            if isinstance(v, int) and not isinstance(v, bool)
        }
        guidance_subjects = {
            k: [_str(s) for s in _as_list(v) if _str(s)]
            for k, v in _as_dict(cache.get("guidance_subjects")).items()
        }
        last_segment_start_act = _int(cache.get("last_segment_start_act"), -1)
        last_potions_hash = ""
        last_potions_no_usable_hash = ""
        last_piles_hash = {}
        last_piles_node = ""
        combat_hand_defs = {}
        last_deck_counts = {}
        last_map_topo_hash = _str(cache.get("map_topo_hash"))
        last_map_odds = _str(cache.get("map_odds"))
        last_orbs_shown = False
        last_melodies_shown = False
        last_turn_activity_shown = False
        last_end_turn_hash = ""
        last_end_turn_shown = False
        last_combat_turn = None
        last_base_draw = _int(cache.get("last_base_draw"), 0)
    else:
        seen_defs = dict(_as_dict(cache.get("defs")))
        static_mechs = {_str(x) for x in _as_list(cache.get("static_mechs")) if _str(x)}
        seen_mechs = {_str(x) for x in _as_list(cache.get("mechs")) if _str(x)} | static_mechs
        seen_gen = set(_str(x) for x in _as_list(cache.get("gen")))
        seen_relics = dict(_as_dict(cache.get("relics")))
        seen_guidance = dict(_as_dict(cache.get("guidance")))
        guidance_first_act = {
            k: v
            for k, v in _as_dict(cache.get("guidance_first_act")).items()
            if isinstance(v, int) and not isinstance(v, bool)
        }
        guidance_subjects = {
            k: [_str(s) for s in _as_list(v) if _str(s)]
            for k, v in _as_dict(cache.get("guidance_subjects")).items()
        }
        last_segment_start_act = _int(cache.get("last_segment_start_act"), -1)
        last_potions_hash = _str(cache.get("potions_hash"))
        last_potions_no_usable_hash = _str(cache.get("potions_no_usable_hash"))
        last_piles_hash = dict(_as_dict(cache.get("piles_hash")))
        last_piles_node = _str(cache.get("piles_node"))
        combat_hand_defs = _load_combat_hand_defs(cache.get("combat_hand_defs"))
        last_deck_counts = dict(_as_dict(cache.get("deck_counts")))
        last_map_topo_hash = _str(cache.get("map_topo_hash"))
        last_map_odds = _str(cache.get("map_odds"))
        last_orbs_shown = bool(cache.get("orbs_shown"))
        last_melodies_shown = bool(cache.get("melodies_shown"))
        last_turn_activity_shown = bool(cache.get("turn_activity_shown"))
        last_end_turn_hash = _str(cache.get("end_turn_hash"))
        last_end_turn_shown = bool(cache.get("end_turn_shown"))
        last_combat_turn = cache.get("combat_turn")
        last_base_draw = _int(cache.get("last_base_draw"), 0)

    entering_combat_node = last_piles_node != nkey
    if entering_combat_node:
        last_piles_hash = {}
        combat_hand_defs = {}
        last_orbs_shown = False
        last_melodies_shown = False
        last_turn_activity_shown = False
        last_end_turn_hash = ""
        last_end_turn_shown = False
        last_combat_turn = None

    phase = _str(state.get("phase"))
    run_entered_combat = (
        handoff_trim and tool_name.startswith("run_") and phase == "combat" and not full
    )
    combat_exit = handoff_trim and tool_name.startswith("combat_") and phase == "run" and not full
    cross_phase_handoff = run_entered_combat or combat_exit
    control = _str(state.get("control"))
    screen = _str(state.get("screen"))
    mid_combat_state = (
        phase == "combat" and not entering_combat_node and not segment_start and not full
    )
    act_str = f"{prog.get('act')}/{prog.get('acts')}"
    if prog.get("name"):
        act_did = f"({prog.get('definition_id')})" if prog.get("definition_id") else ""
        act_str += f"[{prog.get('name')}{act_did}]"
    hdr = [
        f"phase={phase}",
        f"control={control}",
        f"screen={screen}",
    ]
    run_rules = _as_dict(payload.get("run_rules"))
    encounter = _as_dict(payload.get("encounter"))
    if not mid_combat_state:
        hdr.extend(
            [
                f"act={act_str}",
                f"floor={prog.get('floor')}",
                f"pos={prog.get('position')}",
                f"room={prog.get('room_type')}",
            ]
        )
        if prog.get("bosses_left") is not None:
            hdr.append(f"bosses_left={prog.get('bosses_left')}")
        if run_rules.get("ascension") is not None:
            hdr.append(f"asc={run_rules.get('ascension')}")
        if encounter.get("definition_id") or encounter.get("name"):
            enc_did = (
                f"({encounter.get('definition_id')})" if encounter.get("definition_id") else ""
            )
            hdr.append(f"encounter={encounter.get('name') or ''}{enc_did}")
    if state.get("turn") is not None:
        hdr.append(f"turn={state.get('turn')}")
    if state.get("battle_turns") is not None:
        hdr.append(f"battle_turns={state.get('battle_turns')}")
    if state.get("last_observed_turn") is not None:
        hdr.append(f"last_turn={state.get('last_observed_turn')}")
    if state.get("result") is not None:
        hdr.append(f"result={state.get('result')}")
    if state.get("card_rarity_offset") is not None:
        hdr.append(f"rarity_offset={state.get('card_rarity_offset')}")
    pot_odds_raw = state.get("potion_reward_odds")
    if isinstance(pot_odds_raw, (int, float)) and not isinstance(pot_odds_raw, bool):
        hdr.append(f"pot_odds={round(pot_odds_raw * 100)}%")
    rem_cost = _opt_int(_as_dict(state.get("player")).get("next_shop_removal_cost"))
    if phase == "run" and rem_cost is not None:
        hdr.append(f"rem_cost={rem_cost}g")
    if is_paused_rejection and control == "ready":
        hdr.append("paused=true")
    lines.append("STATE: " + " ".join(hdr))
    if act_changed:
        lines.append(f"ACT_CHANGED: {effective_prev_act} -> {cur_act}")
    if boss2_next:
        lines.append("BOSS2_NEXT: bosses_left=1")
    notes_call = tool_name == "run_notes" and not full and not segment_start
    relay_stopping = (
        not full
        and not segment_start
        and (relay_recommended or act_change_stopping or boss2_stopping)
    )
    defer_guidance = relay_stopping or notes_call
    defer_generated_and_mechs = act_change_stopping or boss2_stopping or notes_call
    is_new_act_segment = (
        segment_start
        and cur_act >= 0
        and last_segment_start_act >= 0
        and cur_act > last_segment_start_act
    )
    is_mid_act_segment_start = (
        segment_start
        and cur_act >= 0
        and last_segment_start_act >= 0
        and cur_act == last_segment_start_act
    )
    if (
        phase != "terminal"
        and control
        and control != "ready"
        and reason_code != "control_unavailable"
    ):
        lines.append(
            f"CONTROL: state.control={control} "
            "(wait for control=ready before submitting game actions)"
        )
    chunks.append(("receipt", lines))
    lines = []

    player = _as_dict(state.get("player"))
    p_bits = [
        f"{player.get('name')}({player.get('definition_id')})",
        f"HP={player.get('hp')}/{player.get('max_hp')}",
        f"gold={player.get('gold')}",
        f"potion_slots={player.get('potion_slot_count')}"
        f"(empty={player.get('empty_potion_slot_count')})",
    ]
    if player.get("block") is not None:
        p_bits.append(f"block={player.get('block')}")
    if player.get("facing"):
        p_bits.append(f"facing={player.get('facing')}")
    res = _as_dict(player.get("resources"))
    if res:
        p_bits.append("res(" + ",".join(f"{k}={v}" for k, v in res.items()) + ")")
    if player.get("base_draw") is not None or player.get("base_energy") is not None:
        p_bits.append(
            f"base(draw={player.get('base_draw')},"
            f"energy={player.get('base_energy')},orbs={player.get('base_orb_slots')})"
        )
    ppow = _fmt_powers(player.get("powers"))
    if ppow:
        p_bits.append(f"powers=[{ppow}]")
    lines.append("PLAYER: " + " ".join(p_bits))

    player_base_draw = _opt_int(player.get("base_draw"))
    if player_base_draw is not None and player_base_draw > 0:
        last_base_draw = player_base_draw
    effective_base_draw = last_base_draw if last_base_draw > 0 else 5

    if phase == "combat" and not run_entered_combat:
        constraints_line = _fmt_combat_constraints(state, objects, prog, player)
        if constraints_line:
            lines.append(constraints_line)

    # Potions (deduplicated when refs, usability, targeting, usage, and descriptions are unchanged)
    potions = [_str(r) for r in _as_list(state.get("potions"))]
    if cross_phase_handoff:
        if not potions:
            lines.append("POTIONS: none")
        else:
            pot_parts = [f"{ref}={_str(_as_dict(objects.get(ref)).get('name'))}" for ref in potions]
            lines.append(f"POTIONS: [{', '.join(pot_parts)}]")
    else:
        pot_sig = _hash(
            [(ref, _as_dict(objects.get(ref)), _one_line(descriptions.get(ref))) for ref in potions]
        )
        pot_sig_no_usable = _hash(
            [
                (
                    ref,
                    {k: v for k, v in _as_dict(objects.get(ref)).items() if k != "usable"},
                    _one_line(descriptions.get(ref)),
                )
                for ref in potions
            ]
        )
        is_combat_card_sel = phase == "combat" and screen == "card_selection"
        pot_unchanged = (
            not full
            and not segment_start
            and (
                (
                    is_combat_card_sel
                    and bool(last_potions_no_usable_hash)
                    and pot_sig_no_usable == last_potions_no_usable_hash
                )
                or pot_sig == last_potions_hash
            )
        )
        if not potions:
            lines.append("POTIONS: none")
            last_potions_hash = pot_sig
            last_potions_no_usable_hash = pot_sig_no_usable
        elif pot_unchanged:
            lines.append(f"POTIONS: unchanged ({len(potions)})")
            if not is_combat_card_sel:
                last_potions_hash = pot_sig
                last_potions_no_usable_hash = pot_sig_no_usable
        else:
            lines.append("POTIONS:")
            for ref in potions:
                pe = _as_dict(objects.get(ref))
                name = _str(pe.get("name"))
                did = _str(pe.get("definition_id"))
                flags: list[str] = []
                if pe.get("usable") is not None:
                    flags.append(f"usable={pe.get('usable')}")
                if pe.get("needs_target"):
                    flags.append(f"target={pe.get('target_type')}")
                if pe.get("usage"):
                    flags.append(f"usage={pe.get('usage')}")
                desc = _one_line(descriptions.get(ref))
                dkey = f"POT:{did}"
                txt_part = ""
                if desc and seen_defs.get(dkey) != desc:
                    txt_part = f' "{desc}"'
                    seen_defs[dkey] = desc
                lines.append(f"  {ref} | {name} ({did}) [{' '.join(flags)}]{txt_part}")
            last_potions_hash = pot_sig
            last_potions_no_usable_hash = pot_sig_no_usable

    # Relics (deduplicated; handles duplicates and explicitly names removals/swaps)
    relic_refs = [_str(r) for r in _as_list(state.get("relics"))]
    if cross_phase_handoff:
        lines.append(f"RELICS: {len(relic_refs)} (handoff trimmed)")
    elif segment_start and not full:
        new_relic_map: JsonObj = {}
        relic_lines: list[str] = []
        did_counts: dict[str, int] = {}
        for ref in relic_refs:
            re_obj = _as_dict(objects.get(ref))
            did = _str(re_obj.get("definition_id")) or ref
            did_counts[did] = did_counts.get(did, 0) + 1
            rkey = f"{did}#{did_counts[did]}"
            desc = _one_line(descriptions.get(ref))
            sig = _hash({"o": re_obj, "d": desc})
            raw_name = _str(re_obj.get("name"))
            name = raw_name or did
            label_id = f"{name} ({did})"
            new_relic_map[rkey] = {"sig": sig, "label": label_id}
            extras = _relic_extras(re_obj)
            ex_s = f"[{','.join(extras)}]" if extras else ""
            relic_hdr = f"{raw_name}({did})" if raw_name and raw_name != did else did
            dkey = f"REL:{did}"
            txt_part = ""
            if desc and seen_defs.get(dkey) != desc:
                txt_part = f': "{desc}"'
                seen_defs[dkey] = desc
            relic_lines.append(f"  {relic_hdr}{ex_s}{txt_part}")
        if relic_lines:
            lines.append(f"RELICS ({len(relic_refs)}):")
            lines.extend(relic_lines)
        else:
            lines.append("RELICS (0): none")
        seen_relics = new_relic_map
    else:
        new_relic_map = {}
        changed_relic_lines: list[str] = []
        changed_relic_compact: list[str] = []
        all_existing_no_desc = not full and bool(seen_relics)
        did_counts = {}
        for ref in relic_refs:
            re_obj = _as_dict(objects.get(ref))
            did = _str(re_obj.get("definition_id")) or ref
            did_counts[did] = did_counts.get(did, 0) + 1
            rkey = f"{did}#{did_counts[did]}"
            desc = _one_line(descriptions.get(ref))
            sig = _hash({"o": re_obj, "d": desc})
            raw_name = _str(re_obj.get("name"))
            label_id = f"{re_obj.get('name')} ({did})"
            new_relic_map[rkey] = {"sig": sig, "label": label_id}
            prev_entry = _as_dict(seen_relics.get(rkey))
            if full or prev_entry.get("sig") != sig:
                extras = _relic_extras(re_obj)
                ex_s = f" [{' '.join(extras)}]" if extras else ""
                dkey = f"REL:{did}"
                txt_part = ""
                if desc and seen_defs.get(dkey) != desc:
                    txt_part = f' "{desc}"'
                    seen_defs[dkey] = desc
                if rkey not in seen_relics or txt_part != "":
                    all_existing_no_desc = False
                relic_hdr = f"{raw_name}({did})" if raw_name and raw_name != did else did
                compact_ex = f"[{','.join(extras)}]" if extras else ""
                changed_relic_compact.append(f"{relic_hdr}{compact_ex}")
                changed_relic_lines.append(f"  {ref} | {label_id}{ex_s}{txt_part}")
        removed_relics = [
            _str(_as_dict(seen_relics.get(rk)).get("label") or rk)
            for rk in seen_relics
            if rk not in new_relic_map
        ]
        if changed_relic_lines or removed_relics:
            if all_existing_no_desc and not removed_relics and changed_relic_compact:
                lines.append("RELICS Δ: " + ", ".join(changed_relic_compact))
            else:
                label = (
                    "RELICS:"
                    if full or not seen_relics
                    else f"RELICS (updated; total {len(relic_refs)}):"
                )
                lines.append(label)
                lines.extend(changed_relic_lines)
                for rem in removed_relics:
                    lines.append(f"  -removed: {rem}")
        else:
            lines.append(f"RELICS: unchanged ({len(relic_refs)})")
        seen_relics = new_relic_map

    if notes is not None and not cross_phase_handoff:
        core_items = [_str(x) for x in _as_list(notes.get("core")) if _str(x)]
        plan_str = _one_line(notes.get("plan"))
        other_str = _one_line(notes.get("other"))
        if core_items or plan_str or other_str:
            lines.append("NOTES:")
            if core_items:
                lines.append("  core: " + ", ".join(core_items))
            if plan_str:
                lines.append(f"  plan: {plan_str}")
            if other_str:
                lines.append(f"  other: {other_str}")
        else:
            lines.append("NOTES: empty")

    sel = _as_dict(state.get("selection"))
    hand_refs: set[str] = set()
    hand_printed_refs: set[str] = set()
    hand_printed_dkeys: dict[str, str] = {}
    cur_turn_int = _opt_int(state.get("turn"))

    # Combat sections (keep brief only in handoff mode when a run_* call just entered combat)
    if phase == "combat" and run_entered_combat:
        en_names = [
            f"{_as_dict(e).get('name')}({_as_dict(e).get('definition_id')})"
            for e in _as_list(state.get("enemies"))
        ]
        lines.append(f"COMBAT_ENTERED: enemies=[{', '.join(en_names)}]")
    elif phase == "combat":
        orbs = _as_dict(state.get("orbs"))
        if orbs:
            cap = _int(orbs.get("capacity"))
            raw_slots = _as_list(orbs.get("slots"))
            if cap > 0 or raw_slots:
                slots: list[str] = []
                passive_totals: dict[str, int] = {}
                for raw_o in raw_slots:
                    o = _as_dict(raw_o)
                    oname = _str(o.get("name"))
                    odid = f"({o.get('definition_id')})" if o.get("definition_id") else ""
                    p_val = o.get("passive")
                    slots.append(f"{oname}{odid}(p={p_val},e={o.get('evoke')})")
                    if isinstance(p_val, int) and not isinstance(p_val, bool):
                        label_k = oname or _str(o.get("definition_id")) or "orb"
                        passive_totals[label_k] = passive_totals.get(label_k, 0) + p_val
                filled = len(raw_slots)
                empty = max(0, cap - filled)
                orb_meta = f"cap={cap}, filled={filled}/{cap}, empty={empty}"
                if filled >= cap > 0 and slots:
                    orb_meta += f", next_evoke={slots[0]}"
                if passive_totals:
                    pt_s = ",".join(f"{k}={v}" for k, v in passive_totals.items())
                    orb_meta += f", passive_totals=({pt_s})"
                lines.append(f"ORBS ({orb_meta}): [{', '.join(slots)}]")
                last_orbs_shown = True
            elif not full and last_orbs_shown:
                lines.append("ORBS: none (cap=0)")
                last_orbs_shown = False
        elif not full and last_orbs_shown:
            lines.append("ORBS: none (cap=0)")
            last_orbs_shown = False
        arrows = _as_list(state.get("arrow_slots"))
        if arrows:
            as_s: list[str] = []
            for a in arrows:
                ad = _as_dict(a)
                st = _str(ad.get("status"))
                imp = ad.get("impaled_target_ref")
                as_s.append(f"{st}({imp})" if imp else st)
            lines.append("ARROWS: [" + ", ".join(as_s) + "]")
        raw_melodies = state.get("melodies")
        if isinstance(raw_melodies, list):
            melodies = [_str(m) for m in _as_list(cast(object, raw_melodies))]
            if melodies:
                lines.append("MELODIES: [" + ", ".join(melodies) + "]")
                last_melodies_shown = True
            else:
                lines.append("MELODIES: none")
                last_melodies_shown = False
        elif not full and last_melodies_shown:
            lines.append("MELODIES: none")
            last_melodies_shown = False
        turn_activity = _as_dict(state.get("turn_activity"))
        if turn_activity:
            ta_order = (
                "cards_played",
                "attacks_played",
                "skills_played",
                "powers_played",
                "cards_exhausted",
                "cards_discarded",
            )
            ta_keys = [k for k in ta_order if k in turn_activity] + sorted(
                k for k in turn_activity if k not in ta_order
            )
            ta_present = [k for k in ta_keys if turn_activity[k] is not None]
            ta_nonzero = [
                f"{k}={turn_activity[k]}"
                for k in ta_present
                if not (
                    isinstance(turn_activity[k], int)
                    and not isinstance(turn_activity[k], bool)
                    and turn_activity[k] == 0
                )
            ]
            if ta_nonzero:
                lines.append("TURN_ACTIVITY: " + " ".join(ta_nonzero))
            elif ta_present:
                lines.append("TURN_ACTIVITY: 0")
            else:
                lines.append("TURN_ACTIVITY: none")
            last_turn_activity_shown = bool(ta_present)
        elif not full and last_turn_activity_shown:
            lines.append("TURN_ACTIVITY: none")
            last_turn_activity_shown = False
        cur_turn = state.get("turn")
        if cur_turn != last_combat_turn:
            last_end_turn_hash = ""
            last_end_turn_shown = False
        last_combat_turn = cur_turn
        end_turn = _as_dict(state.get("end_turn_preview"))
        if end_turn:
            et_sig = _hash(end_turn)
            if not full and not segment_start and et_sig == last_end_turn_hash:
                lines.append("END_TURN: unchanged")
            else:
                lines.append("END_TURN: " + _fmt_end_turn_preview(end_turn))
            last_end_turn_hash = et_sig
            last_end_turn_shown = True
        elif not full and last_end_turn_shown:
            lines.append("END_TURN: none")
            last_end_turn_hash = ""
            last_end_turn_shown = False
        allies = _as_list(state.get("allies"))
        if allies:
            lines.append("ALLIES:")
            for raw in allies:
                al = _as_dict(raw)
                apow = _fmt_powers(al.get("powers"))
                ap_s = f" powers=[{apow}]" if apow else ""
                adid = f" ({al.get('definition_id')})" if al.get("definition_id") else ""
                ahp_s = _fmt_hp(al)
                lines.append(
                    f"  {al.get('ref')} | {al.get('name')}{adid} "
                    f"HP={ahp_s} blk={al.get('block')} alive={al.get('alive')}{ap_s}"
                )

        lines.append("ENEMIES:")
        for raw in _as_list(state.get("enemies")):
            lines.append(_fmt_enemy_line(_as_dict(raw)))
        inactive = _as_list(state.get("inactive_enemies"))
        if inactive:
            lines.append("INACTIVE_ENEMIES:")
            for raw in inactive:
                lines.append(_fmt_enemy_line(_as_dict(raw)))

        hittable_enemy_refs: set[str] = set()
        has_any_impaled_enemy = False
        for raw_e in _as_list(state.get("enemies")):
            ed = _as_dict(raw_e)
            if ed.get("alive") is False or ed.get("hittable") is False:
                continue
            eref = _str(ed.get("ref"))
            if eref:
                hittable_enemy_refs.add(eref)
            if any(
                _str(_as_dict(raw_p).get("definition_id")) == "POWER.IMPALED_POWER"
                for raw_p in _as_list(ed.get("powers"))
            ):
                has_any_impaled_enemy = True
        arrow_slots_list = _as_list(state.get("arrow_slots"))
        has_player_impaled_enemy = any(
            _str(_as_dict(raw_a).get("impaled_target_ref")) in hittable_enemy_refs
            for raw_a in arrow_slots_list
            if _str(_as_dict(raw_a).get("impaled_target_ref"))
        )
        if has_player_impaled_enemy:
            has_any_impaled_enemy = True
        elif not arrow_slots_list:
            has_player_impaled_enemy = has_any_impaled_enemy
        piles = _as_dict(state.get("piles"))
        has_wither_threat = any(
            _as_dict(raw_e).get("alive") is not False
            and any(
                _str(_as_dict(raw_p).get("definition_id")) == "POWER.WITHERING_PRESENCE_POWER"
                for raw_p in _as_list(_as_dict(raw_e).get("powers"))
            )
            for raw_e in _as_list(state.get("enemies"))
        ) or any(
            _str(_as_dict(objects.get(_str(ref))).get("definition_id")) == "CARD.WITHER"
            for pname in ("hand", "draw", "discard")
            for ref in _as_list(piles.get(pname))
        )
        hand = [_str(r) for r in _as_list(piles.get("hand"))]
        lines.append(f"HAND ({len(hand)}):")
        for ref in hand:
            hand_refs.add(ref)
            ce = _as_dict(objects.get(ref))
            desc_val = descriptions.get(ref)
            m_desc = _as_dict(mod_descriptions.get(ref))
            txt = _one_line(desc_val)
            dkey = _card_def_key(ce)
            full_text_sig = _combat_card_text_sig(ce, desc_val, m_desc)
            prev_hand_entry = combat_hand_defs.get(dkey)
            is_stale_hand_def = (
                prev_hand_entry is not None
                and cur_turn_int is not None
                and (
                    prev_hand_entry[1] is None
                    or (cur_turn_int - prev_hand_entry[1]) >= COMBAT_HAND_STALE_TURNS
                )
            )
            should_show_text = full or (
                bool(txt)
                and (
                    prev_hand_entry is None
                    or prev_hand_entry[0] != full_text_sig
                    or is_stale_hand_def
                )
            )
            cdid = _str(ce.get("definition_id"))
            needs_impaled_missing = (cdid == "CARD.NAIL" and not has_any_impaled_enemy) or (
                cdid in ("CARD.WREST", "CARD.UPROOT", "CARD.RECALL")
                and not has_player_impaled_enemy
            )
            lines.append(
                "  "
                + _fmt_card_line(
                    ref,
                    ce,
                    desc_val,
                    m_desc,
                    upgrades.get(ref),
                    seen_defs,
                    force_text=should_show_text,
                    omit_text=bool(txt) and not should_show_text,
                    no_impaled_arrow=needs_impaled_missing,
                    wither_status_draw_loop=(has_wither_threat and cdid == "CARD.ITERATION"),
                )
            )
            if txt and should_show_text:
                combat_hand_defs[dkey] = (full_text_sig, cur_turn_int)
                hand_printed_refs.add(ref)
                hand_printed_dkeys[dkey] = txt
        new_piles_hash: JsonObj = {}
        for pname in ("draw", "discard", "exhaust", "other"):
            prefs = [_str(r) for r in _as_list(piles.get(pname))]
            if not prefs and pname == "other":
                continue
            grouped: dict[str, list[str]] = {}
            sig_items: list[tuple[str, str]] = []
            for ref in prefs:
                ce = _as_dict(objects.get(ref))
                desc_val = descriptions.get(ref)
                m_desc = _as_dict(mod_descriptions.get(ref))
                up = ce.get("upgrades")
                up_s = f"+{up}" if isinstance(up, int) and up > 0 else ""
                cost_s = _fmt_cost(ce.get("cost"))
                label = f"{ce.get('name')}{up_s}"
                if cost_s:
                    label += f"({cost_s})"
                tags: list[str] = []
                ench_short = _fmt_modifier("ench", ce.get("enchantment"), None)
                aff_short = _fmt_modifier("aff", ce.get("affliction"), None)
                if ench_short:
                    tags.append(ench_short)
                if aff_short:
                    tags.append(aff_short)
                pkws = _as_list(ce.get("keywords"))
                if pkws:
                    tags.append("kw(" + ",".join(_str(k) for k in pkws) + ")")
                if ce.get("is_sly_this_turn") is True:
                    tags.append("SLY_THIS_TURN")
                if tags:
                    label += "[" + " ".join(tags) + "]"
                grouped.setdefault(label, []).append(ref)
                sig_items.append((ref, _card_key(ce, desc_val)))
                dkey = _card_def_key(ce)
                txt = _one_line(desc_val)
                if txt and seen_defs.get(dkey) != txt:
                    prev_def_present = dkey in seen_defs
                    prev_def_val = seen_defs.get(dkey)
                    seen_defs[dkey] = txt
                    r_meta = [_str(ce.get("card_type"))]
                    if cost_s:
                        r_meta.append(cost_s if _is_shorthand_cost(cost_s) else f"cost({cost_s})")
                    if pkws:
                        r_meta.append("kw(" + ",".join(_str(k) for k in pkws) + ")")
                    r_ench = _fmt_modifier("ench", ce.get("enchantment"), m_desc.get("enchantment"))
                    r_aff = _fmt_modifier("aff", ce.get("affliction"), m_desc.get("affliction"))
                    r_mods = " ".join(x for x in (r_ench, r_aff) if x)
                    r_mods_s = f" {r_mods}" if r_mods else ""
                    pile_rule_entries.append(
                        _DeferredDefEntry(
                            line=(
                                f"  {ce.get('name')}{up_s} ({ce.get('definition_id')}) "
                                f'[{" ".join(x for x in r_meta if x)}]{r_mods_s}: "{txt}"'
                            ),
                            dkey=dkey,
                            prev_present=prev_def_present,
                            prev_val=prev_def_val,
                            new_val=txt,
                        )
                    )
            psig = _hash(sig_items)
            new_piles_hash[pname] = psig
            if not full and not segment_start and last_piles_hash.get(pname) == psig:
                lines.append(f"PILE.{pname.upper()}: unchanged ({len(prefs)})")
            else:
                summary = ", ".join(
                    f"{len(refs)}x {lbl}" if len(refs) > 1 else lbl for lbl, refs in grouped.items()
                )
                lines.append(f"PILE.{pname.upper()} ({len(prefs)}): {summary or 'empty'}")
            if pname == "draw" and 0 < len(prefs) <= 12:
                draw_summary = _fmt_draw_summary(prefs, objects, effective_base_draw)
                if draw_summary:
                    lines.append(draw_summary)
        if pile_rule_entries:
            chunks.append(("static", lines))
            lines = []
            chunks.append(("pile_rules", []))
        last_piles_hash = new_piles_hash
        last_piles_node = nkey

    # Run actionable sections (EVENT / OFFERS / SELECTION / ACTIONS / MAP come before DECK
    # and lengthy MECHANISMS so tool-output truncation never clips actionable refs).
    active_sel_offers, active_sel_actions, sel_can_reroll = _active_selection_offer_info(state, sel)
    sel_cand_set = {_str(c) for c in _as_list(sel.get("candidates")) if c is not None}
    if phase == "run" and not combat_exit:
        ev = _as_dict(state.get("event"))
        if ev:
            ev_ref = _str(ev.get("ref"))
            ev_desc = _one_line(descriptions.get(ev_ref))
            anc = " [ancient]" if ev.get("ancient") else ""
            lines.append(
                f"EVENT: {ev_ref} | {ev.get('name')} ({ev.get('definition_id')}){anc}"
                + (f' "{ev_desc}"' if ev_desc else "")
            )

        offers = _as_list(state.get("offers"))
        if offers:
            if screen == "shop":
                budget_line = _fmt_shop_budget(state, player)
                if budget_line:
                    lines.append(budget_line)
            lines.append("OFFERS:")
            for raw in offers:
                of = _as_dict(raw)
                oref = _str(of.get("ref"))
                oparent = _str(of.get("parent_offer_ref"))
                is_open_in_sel = bool(
                    sel
                    and (oref in active_sel_offers or (oparent and oparent in active_sel_offers))
                )
                bits = [f"{oref} | kind={of.get('kind')}"]
                if of.get("price") is not None:
                    bits.append(f"price={of.get('price')}")
                if of.get("on_sale"):
                    bits.append("ON_SALE")
                if of.get("stocked") is False:
                    bits.append("SOLD_OUT")
                if of.get("amount") is not None:
                    bits.append(f"amount={of.get('amount')}")
                if of.get("requires_selection"):
                    bits.append("requires_selection")
                if of.get("can_reroll") is True:
                    bits.append("CAN_REROLL")
                if is_open_in_sel:
                    bits.append("[OPEN IN SELECTION]")
                oacts = _as_list(of.get("actions"))
                if oacts and (full or not is_open_in_sel):
                    bits.append("actions=" + ",".join(_str(a) for a in oacts))
                odesc = _one_line(descriptions.get(oref))
                if odesc:
                    bits.append(f'"{odesc}"')
                lines.append("  " + " ".join(bits))
                for cref_raw in _as_list(of.get("contents")):
                    cref_str = _str(cref_raw)
                    if not full and is_open_in_sel and cref_str in sel_cand_set:
                        continue
                    lines.extend(
                        _fmt_item_or_bundle(
                            cref_str,
                            objects,
                            descriptions,
                            mod_descriptions,
                            upgrades,
                            seen_defs,
                            indent="    ",
                        )
                    )

    # Selection (always full, rendered before ACTIONS so active selection is unmistakable)
    if sel and not combat_exit and not run_entered_combat:
        src = _as_dict(sel.get("source"))
        src_s = f" source={src.get('name')}({src.get('definition_id')})" if src else ""
        min_n = _int(sel.get("min"), -1)
        hint_parts = ['{"kind":"select","refs":[...]}']
        if min_n == 0:
            hint_parts.append('{"kind":"select","refs":[]} to skip/close')
        if sel_can_reroll:
            hint_parts.append('{"kind":"reroll_card_reward"} to reroll')
        hint_s = " or ".join(hint_parts)
        lines.append(
            f"SELECTION ACTIVE (use {hint_s}): min={sel.get('min')} max={sel.get('max')} "
            f'selected={sel.get("selected")}{src_s} prompt="{_one_line(sel.get("prompt"))}"'
        )
        for cref_raw in _as_list(sel.get("candidates")):
            cref_str = _str(cref_raw)
            cand_obj = _as_dict(objects.get(cref_str))
            cand_desc_val = descriptions.get(cref_str)
            cand_txt = _one_line(cand_desc_val)
            cand_m_desc = _as_dict(mod_descriptions.get(cref_str))
            cand_dkey = _card_def_key(cand_obj)
            cand_sig = _combat_card_text_sig(cand_obj, cand_desc_val, cand_m_desc)
            cand_hand_entry = combat_hand_defs.get(cand_dkey)
            cand_hand_fresh = (
                cand_hand_entry is not None
                and cand_hand_entry[0] == cand_sig
                and not (
                    cur_turn_int is not None
                    and (
                        cand_hand_entry[1] is None
                        or (cur_turn_int - cand_hand_entry[1]) >= COMBAT_HAND_STALE_TURNS
                    )
                )
            )
            cand_already_in_hand = (
                phase == "combat"
                and not full
                and cref_str in hand_refs
                and cand_obj.get("kind") == "card"
                and bool(cand_txt)
                and (
                    cref_str in hand_printed_refs
                    or hand_printed_dkeys.get(cand_dkey) == cand_txt
                    or cand_hand_fresh
                )
            )
            lines.extend(
                _fmt_item_or_bundle(
                    cref_str,
                    objects,
                    descriptions,
                    mod_descriptions,
                    upgrades,
                    seen_defs,
                    indent="  ",
                    force_card_text=not cand_already_in_hand,
                    omit_card_text=cand_already_in_hand,
                )
            )

    # Actions (omit unavailable map moves and already-open selection actions unless --full)
    actions = _as_list(state.get("actions"))
    if actions and not combat_exit and not run_entered_combat:
        offer_contents = {
            _str(c)
            for o in _as_list(state.get("offers"))
            for c in _as_list(_as_dict(o).get("contents"))
        }
        action_lines: list[str] = []
        omitted_map_moves = 0
        for raw in actions:
            ac = _as_dict(raw)
            enabled = bool(ac.get("enabled", True))
            if not full and not enabled and ac.get("destination") is not None:
                omitted_map_moves += 1
                continue
            ac_ref = _str(ac.get("ref"))
            subj = _str(ac.get("subject"))
            if (
                not full
                and sel
                and (ac_ref in active_sel_actions or (subj and subj in active_sel_offers))
            ):
                continue
            bits = [f'{ac.get("ref")} | "{ac.get("label")}"']
            if not enabled:
                bits.append(f"DISABLED({_one_line(ac.get('reason'))})")
            for k in ("operation", "destination", "subject"):
                if ac.get(k) is not None:
                    bits.append(f"{k}={ac.get(k)}")
            acost = _fmt_cost(ac.get("cost"))
            if acost:
                bits.append(f"cost({acost})")
            targs = _as_list(ac.get("targets"))
            if targs:
                bits.append("targets=" + ",".join(_str(t) for t in targs))
            if subj and subj not in offer_contents:
                sobj = _as_dict(objects.get(subj))
                if sobj.get("definition_id"):
                    bits.append(f"({sobj.get('definition_id')})")
                if subj in descriptions:
                    sdesc = _one_line(descriptions.get(subj))
                    if sdesc:
                        bits.append(f'"{sdesc}"')
                        if screen == "rest" and enabled:
                            heal_preview = _rest_heal_preview(_str(ac.get("label")), sdesc, player)
                            if heal_preview:
                                bits.append(heal_preview)
            action_lines.append("  " + " ".join(bits))
        if action_lines or omitted_map_moves:
            action_notes: list[str] = []
            if sel:
                action_notes.append("blocked until SELECTION resolves")
            if omitted_map_moves:
                action_notes.append(f"omitted {omitted_map_moves} unavailable map moves")
            hdr_suffix = f" ({'; '.join(action_notes)})" if action_notes else ""
            lines.append(f"ACTIONS{hdr_suffix}:")
            lines.extend(action_lines)

    # Map (deduplicate act topology across turns; rendered before DECK and MECHANISMS)
    if map_obj and cur_act >= 0:
        boss_row = _map_boss_row(map_obj)
        if boss_row is not None:
            cache["map_boss_row"] = {"act": cur_act, "row": boss_row}
    if (
        map_obj
        and not combat_exit
        and not run_entered_combat
        and not (
            (act_change_stopping or notes_call)
            and not force_map_topology
            and "map" not in data_dict
        )
        and (phase != "combat" or force_map_topology or "map" in data_dict)
    ):
        topo_hash = _hash(
            {
                "bosses": map_obj.get("bosses"),
                "elite_pool": map_obj.get("elite_pool"),
                "nodes": _map_nodes_without_odds(map_obj),
            }
        )
        cur_map_odds = _map_odds_summary(map_obj)
        show_topo = (
            full
            or (segment_start and phase == "run")
            or force_map_topology
            or "map" in data_dict
            or topo_hash != last_map_topo_hash
        )
        if show_topo:
            use_reachable_only = (
                segment_start
                and phase == "run"
                and not full
                and not force_map_topology
                and "map" not in data_dict
                and is_mid_act_segment_start
                and topo_hash == last_map_topo_hash
            )
            lines.extend(
                _fmt_map(
                    map_obj,
                    reachable_only=use_reachable_only,
                    current_position=_str(prog.get("position")),
                )
            )
            pre_boss_hp_line = _fmt_pre_boss_hp_math(map_obj, prog, player, state, objects)
            if pre_boss_hp_line:
                lines.append(pre_boss_hp_line)
            last_map_topo_hash = topo_hash
            last_map_odds = cur_map_odds
        else:
            legal_s = json.dumps(map_obj.get("legal_destinations"), ensure_ascii=False)
            pool_s = _fmt_map_pool_summary(map_obj)
            pool_hdr = f" {pool_s};" if pool_s else ""
            lines.append(f"MAP: unchanged topology;{pool_hdr} legal_destinations={legal_s}")
            if cur_map_odds and cur_map_odds != last_map_odds:
                lines.append(f"  unknown_odds={cur_map_odds}")
                last_map_odds = cur_map_odds
            elif not cur_map_odds and last_map_odds:
                last_map_odds = ""
            if len(_as_list(map_obj.get("legal_destinations"))) >= 2:
                lines.extend(_fmt_map_branches(map_obj))
                pre_boss_hp_line = _fmt_pre_boss_hp_math(map_obj, prog, player, state, objects)
                if pre_boss_hp_line:
                    lines.append(pre_boss_hp_line)

    # Contextual guidance documents (priority-ordered, session-deduplicated; budget-deferred whole)
    guidance_items = _as_list(payload.get("guidance"))
    cur_acts = _opt_int(prog.get("acts"))
    current_row = _map_row(_str(prog.get("position")))
    resolved_boss_row = _resolve_boss_row(state, map_obj, cache)
    skip_character_guide = (
        phase == "run"
        and not full
        and cur_acts is not None
        and cur_acts >= 1
        and cur_act >= cur_acts
        and (
            _str(prog.get("room_type")).lower() == "boss"
            or (
                resolved_boss_row is not None
                and current_row is not None
                and current_row >= resolved_boss_row - 1
            )
        )
    )
    boss_ids = _map_encounter_ids(map_obj, "bosses")
    elite_pool_ids = _map_encounter_ids(map_obj, "elite_pool")
    immediate_decision_ids = _collect_immediate_decision_ids(state, objects, encounter)
    active_combat_ids: set[str] = set()
    if phase == "combat":
        enc_did_c = _str(encounter.get("definition_id"))
        if enc_did_c:
            active_combat_ids.add(enc_did_c)
        for raw_en in _as_list(state.get("enemies")) + _as_list(state.get("inactive_enemies")):
            edid_c = _str(_as_dict(raw_en).get("definition_id"))
            if edid_c:
                active_combat_ids.add(edid_c)
    active_screen_ids: set[str] = set()
    if segment_start and not full:
        active_screen_ids, owned_passive_ids = _collect_guidance_scope(
            state, objects, encounter, map_obj
        )
        for raw_g in guidance_items:
            g = _as_dict(raw_g)
            gid = _str(g.get("id"))
            if gid:
                gsubjs = _guidance_subjects(g)
                if gsubjs:
                    guidance_subjects[gid] = gsubjs
        owned_passive_gids: set[str] = set()
        for gid in seen_guidance:
            if gid.startswith("guides/character/"):
                continue
            subjs = guidance_subjects.get(gid, [])
            if subjs and all(s in owned_passive_ids for s in subjs):
                owned_passive_gids.add(gid)
        seen_guidance = {k: v for k, v in seen_guidance.items() if k in owned_passive_gids}
        guidance_first_act = {
            k: v for k, v in guidance_first_act.items() if k in owned_passive_gids
        }
        guidance_subjects = {k: v for k, v in guidance_subjects.items() if k in owned_passive_gids}
    if guidance_items and not combat_exit and not run_entered_combat and not defer_guidance:
        emitted_gids: set[str] = set()
        for g_order, raw_g in enumerate(guidance_items):
            g = _as_dict(raw_g)
            gid = _str(g.get("id"))
            gbody = _one_line(g.get("body"))
            if not gid or not gbody or gid in emitted_gids:
                continue
            if skip_character_guide and gid.startswith("guides/character/"):
                continue
            ghash = _hash(gbody)
            gsubjs = _guidance_subjects(g)
            if (
                phase == "run"
                and gsubjs
                and elite_pool_ids
                and all(s in elite_pool_ids for s in gsubjs)
                and not any(s in immediate_decision_ids or s in boss_ids for s in gsubjs)
            ):
                continue
            added_first_act = False
            if cur_act >= 0 and gid not in guidance_first_act:
                guidance_first_act[gid] = cur_act
                added_first_act = True
            reemit_new_act = is_new_act_segment and guidance_first_act.get(gid) == cur_act
            force_seg_guidance = segment_start and (
                gid.startswith("guides/character/") or any(s in active_screen_ids for s in gsubjs)
            )
            is_untagged_combat_guide = not gsubjs and gid.startswith(
                ("guides/boss/", "guides/elite/")
            )
            force_combat_guidance = (
                phase == "combat"
                and (entering_combat_node or segment_start or full)
                and (
                    any(s in active_combat_ids for s in gsubjs)
                    or is_untagged_combat_guide
                    or gid.startswith("guides/card/")
                )
            )
            if (
                full
                or seen_guidance.get(gid) != ghash
                or reemit_new_act
                or force_seg_guidance
                or force_combat_guidance
            ):
                prev_seen_present = gid in seen_guidance
                prev_seen_val = seen_guidance.get(gid)
                added_subjects = bool(gsubjs) and gid not in guidance_subjects
                seen_guidance[gid] = ghash
                if gsubjs:
                    guidance_subjects[gid] = gsubjs
                gname = _str(g.get("name")) or gid
                if (
                    any(s in immediate_decision_ids for s in gsubjs)
                    or (
                        phase == "run"
                        and _str(state.get("screen")) == "event"
                        and gid.startswith(("guides/ancient/", "guides/event/"))
                    )
                    or (
                        phase == "combat"
                        and (is_untagged_combat_guide or gid.startswith("guides/card/"))
                    )
                ):
                    gprio = 0
                elif (segment_start or full) and gid.startswith("guides/character/"):
                    gprio = 1
                elif any(s in boss_ids for s in gsubjs) or (
                    phase == "run" and not gsubjs and gid.startswith("guides/boss/")
                ):
                    gprio = 2
                else:
                    gprio = 3
                guidance_entries.append(
                    _DeferredGuidanceEntry(
                        line=f"  [{gid}] {gname}: {gbody}",
                        priority=gprio,
                        order=g_order,
                        gid=gid,
                        prev_seen_present=prev_seen_present,
                        prev_seen_val=prev_seen_val,
                        new_hash=ghash,
                        added_first_act=added_first_act,
                        added_subjects=added_subjects,
                        first_act=cur_act if cur_act >= 0 else None,
                        subjects=tuple(gsubjs),
                    )
                )
                emitted_gids.add(gid)
            elif gsubjs and gid not in guidance_subjects:
                guidance_subjects[gid] = gsubjs
        if guidance_entries:
            guidance_entries.sort(key=lambda item: (item.priority, item.order))
            chunks.append(("static", lines))
            lines = []
            chunks.append(("guidance", []))
    if cur_act >= 0 and (full or segment_start or (last_segment_start_act < 0 and not notes_call)):
        last_segment_start_act = cur_act

    # Permanent deck (full on first sight or --full; delta when changed afterward)
    if phase == "run" and not combat_exit:
        deck_refs = [_str(r) for r in _as_list(state.get("deck"))]
        grouped_deck: dict[str, list[tuple[str, JsonObj]]] = {}
        upgraded_count = 0
        for ref in deck_refs:
            ce = _as_dict(objects.get(ref))
            up = ce.get("upgrades")
            if isinstance(up, int) and not isinstance(up, bool) and up > 0:
                upgraded_count += 1
            grouped_deck.setdefault(_card_key(ce, descriptions.get(ref)), []).append((ref, ce))
        cur_deck_counts: JsonObj = {}
        for ckey, group in grouped_deck.items():
            _ref0, ce0 = group[0]
            up0 = ce0.get("upgrades")
            up0_s = f"+{up0}" if isinstance(up0, int) and up0 > 0 else ""
            cost0_s = _fmt_cost(ce0.get("cost"))
            dlabel = f"{ce0.get('name')}{up0_s} ({ce0.get('definition_id')})"
            if cost0_s:
                dlabel += f" [cost({cost0_s})]"
            d_ench = _fmt_modifier("ench", ce0.get("enchantment"), None)
            d_aff = _fmt_modifier("aff", ce0.get("affliction"), None)
            d_mods = " ".join(x for x in (d_ench, d_aff) if x)
            if d_mods:
                dlabel += f" {d_mods}"
            cur_deck_counts[ckey] = {"count": len(group), "label": dlabel}

        def _deck_entry_count(val: object) -> int:
            entry = _as_dict(val)
            if entry:
                return _int(entry.get("count"))
            return _int(val)

        def _deck_entry_label(ckey: str, val: object) -> str:
            entry = _as_dict(val)
            lbl = _str(entry.get("label"))
            return lbl if lbl else ckey

        deck_same = (
            bool(last_deck_counts)
            and set(cur_deck_counts) == set(last_deck_counts)
            and all(
                _deck_entry_count(cur_deck_counts[k]) == _deck_entry_count(last_deck_counts[k])
                for k in cur_deck_counts
            )
        )
        if segment_start and not full:
            dstats = _fmt_deck_stats(deck_refs, objects, _int(player.get("base_draw"), 5))
            if dstats:
                lines.append(dstats)
            compact_deck = [
                _fmt_compact_deck_entry(group[0][0], group[0][1], len(group))
                for group in grouped_deck.values()
            ]
            deck_summary = ", ".join(compact_deck) if compact_deck else "empty"
            lines.append(
                f"DECK ({len(deck_refs)}, {upgraded_count}/{len(deck_refs)} upgraded): "
                f"{deck_summary}"
            )
        elif full or not last_deck_counts:
            dstats = _fmt_deck_stats(deck_refs, objects, _int(player.get("base_draw"), 5))
            if dstats:
                lines.append(dstats)
            lines.append(f"DECK ({len(deck_refs)}, {upgraded_count}/{len(deck_refs)} upgraded):")
            for _ckey, group in grouped_deck.items():
                ref0, ce0 = group[0]
                refs_s = ",".join(r for r, _ in group)
                prefix = f"{len(group)}x[{refs_s}]" if len(group) > 1 else ref0
                lines.append(
                    "  "
                    + _fmt_card_line(
                        prefix,
                        ce0,
                        descriptions.get(ref0),
                        _as_dict(mod_descriptions.get(ref0)),
                        upgrades.get(ref0),
                        seen_defs,
                        show_upgrade=bool(upgrades.get(ref0)),
                        force_text=False,
                    )
                )
        elif deck_same:
            lines.append(
                f"DECK: unchanged ({len(deck_refs)} cards, "
                f"{upgraded_count}/{len(deck_refs)} upgraded)"
            )
        else:
            dstats = _fmt_deck_stats(deck_refs, objects, _int(player.get("base_draw"), 5))
            if dstats:
                lines.append(dstats)
            lines.append(
                f"DECK ({len(deck_refs)} cards, {upgraded_count}/{len(deck_refs)} upgraded, delta):"
            )
            for ckey in sorted(set(cur_deck_counts) | set(last_deck_counts)):
                old_n = _deck_entry_count(last_deck_counts.get(ckey))
                new_n = _deck_entry_count(cur_deck_counts.get(ckey))
                if new_n > old_n:
                    group = grouped_deck[ckey]
                    ref0, ce0 = group[0]
                    lines.append(
                        f"  +{new_n - old_n}x (now {new_n}) "
                        + _fmt_card_line(
                            ref0,
                            ce0,
                            descriptions.get(ref0),
                            _as_dict(mod_descriptions.get(ref0)),
                            upgrades.get(ref0),
                            seen_defs,
                            show_upgrade=bool(upgrades.get(ref0)),
                            force_text=False,
                        )
                    )
                elif new_n < old_n:
                    rem_lbl = _deck_entry_label(ckey, last_deck_counts.get(ckey))
                    lines.append(f"  -{old_n - new_n}x (now {new_n}) {rem_lbl}")
        last_deck_counts = cur_deck_counts
    elif combat_exit:
        deck_refs = [_str(r) for r in _as_list(state.get("deck"))]
        lines.append(f"DECK: {len(deck_refs)} cards")

    # Terminal sections (include optional enemies and final deck summary)
    if phase == "terminal":
        term_enemies = _as_list(state.get("enemies"))
        if term_enemies:
            lines.append("ENEMIES:")
            for raw in term_enemies:
                lines.append(_fmt_enemy_line(_as_dict(raw)))
        deck_refs = [_str(r) for r in _as_list(state.get("deck"))]
        lines.append(f"DECK ({len(deck_refs)}):")
        grouped_term: dict[str, list[tuple[str, JsonObj]]] = {}
        for ref in deck_refs:
            ce = _as_dict(objects.get(ref))
            grouped_term.setdefault(_card_key(ce, descriptions.get(ref)), []).append((ref, ce))
        for _ckey, group in grouped_term.items():
            ref0, ce0 = group[0]
            up = ce0.get("upgrades")
            up_s = f"+{up}" if isinstance(up, int) and up > 0 else ""
            cnt = f"{len(group)}x " if len(group) > 1 else ""
            lines.append(f"  {cnt}{ce0.get('name')}{up_s} ({ce0.get('definition_id')})")

    # New generated previews and mechanisms (rendered last so long rules never clip ACTIONS/OFFERS)
    if not combat_exit and not run_entered_combat and not defer_generated_and_mechs:
        for gref, gitems in generated.items():
            for raw in _as_list(gitems):
                g = _as_dict(raw)
                gc = _as_dict(g.get("card"))
                gsig = _hash(gc)
                if gsig not in seen_gen:
                    seen_gen.add(gsig)
                    cost = _fmt_cost(gc.get("cost"))
                    up = gc.get("upgrades")
                    up_s = f"+{up}" if isinstance(up, int) and up > 0 else ""
                    gmeta = [_str(gc.get("card_type"))]
                    if cost:
                        gmeta.append(f"cost({cost})")
                    gkws = _as_list(gc.get("keywords"))
                    if gkws:
                        gmeta.append("kw(" + ",".join(_str(k) for k in gkws) + ")")
                    gench = _fmt_modifier("ench", gc.get("enchantment"), None)
                    gaff = _fmt_modifier("aff", gc.get("affliction"), None)
                    gmods = " ".join(x for x in (gench, gaff) if x)
                    gmods_s = f" {gmods}" if gmods else ""
                    gen_line = (
                        f"  from {gref}: {gc.get('name')}{up_s} ({gc.get('definition_id')}) "
                        f"[{' '.join(x for x in gmeta if x)}]{gmods_s} "
                        f'"{_one_line(gc.get("text"))}"'
                    )
                    gen_entries.append(_DeferredGenEntry(line=gen_line, gsig=gsig))
        if gen_entries:
            chunks.append(("static", lines))
            lines = []
            chunks.append(("generated", []))

        active_combat_mech_dids: set[str] = set()
        active_combat_enemy_refs: set[str] = set()
        if phase == "combat" and (entering_combat_node or segment_start or full):
            enc_did_val = _str(encounter.get("definition_id"))
            if enc_did_val:
                active_combat_mech_dids.add(enc_did_val)
            for raw_en in _as_list(state.get("enemies")) + _as_list(state.get("inactive_enemies")):
                en_d = _as_dict(raw_en)
                eref = _str(en_d.get("ref"))
                edid = _str(en_d.get("definition_id"))
                if eref:
                    active_combat_enemy_refs.add(eref)
                if edid:
                    active_combat_mech_dids.add(edid)

        grouped_mechs: dict[str, tuple[JsonObj, list[str], bool, bool]] = {}
        for raw in mechanisms:
            m = _as_dict(raw)
            owner_val = m.get("owner")
            is_act_mech = isinstance(owner_val, str) and (
                owner_val == "act" or owner_val.startswith("act:")
            )
            if phase == "run" and is_act_mech and not include_act_mechanisms:
                continue
            mkind = _str(m.get("kind"))
            mid = m.get("definition_id")
            mtext = _one_line(m.get("text"))
            force_combat_mech = (
                phase == "combat"
                and (entering_combat_node or segment_start or full)
                and mkind != "keyword"
                and (
                    owner_val == "encounter"
                    or (isinstance(mid, str) and mid in active_combat_mech_dids)
                    or (
                        isinstance(owner_val, str)
                        and owner_val in active_combat_enemy_refs
                        and isinstance(mid, str)
                        and mid.startswith("MONSTER.")
                    )
                )
            )
            if (
                mkind != "keyword"
                and not force_combat_mech
                and isinstance(mid, str)
                and mid
                and mtext
                and (seen_defs.get(f"REL:{mid}") == mtext or seen_defs.get(f"POT:{mid}") == mtext)
            ):
                continue
            identity = mid if isinstance(mid, str) and mid else m.get("name")
            norm_text: str | None = mtext if m.get("text") is not None else None
            msig = _hash(
                {
                    "identity": identity,
                    "text": norm_text,
                    "completeness": m.get("completeness"),
                }
            )
            is_static_mech = mkind == "keyword" or (
                isinstance(mid, str) and mid.startswith("MACRO.")
            )
            if msig in seen_mechs and not force_combat_mech:
                continue
            entry = grouped_mechs.get(msig)
            if entry is None:
                owners: list[str] = []
                grouped_mechs[msig] = (m, owners, force_combat_mech, is_static_mech)
            else:
                owners = entry[1]
                rep_m = entry[0]
                rep_kind = _str(rep_m.get("kind"))
                if rep_kind in ("other", "keyword") and mkind and mkind not in ("other", "keyword"):
                    rep_m = m
                grouped_mechs[msig] = (
                    rep_m,
                    owners,
                    entry[2] or force_combat_mech,
                    entry[3] or is_static_mech,
                )
            if isinstance(owner_val, str) and owner_val and owner_val not in owners:
                owners.append(owner_val)

        if grouped_mechs:
            if include_mechanisms:
                for m_order, (
                    msig,
                    (m, owners, is_active_combat_mech, is_static_mech),
                ) in enumerate(grouped_mechs.items()):
                    prev_in_static = msig in static_mechs
                    seen_mechs.add(msig)
                    if is_static_mech:
                        static_mechs.add(msig)
                    if owners and m.get("kind") != "keyword":
                        if len(owners) > 3:
                            owner_s = f" owner={','.join(owners[:3])}(+{len(owners) - 3})"
                        else:
                            owner_s = f" owner={','.join(owners)}"
                    else:
                        owner_s = ""
                    did = f"({m.get('definition_id')})" if m.get("definition_id") else ""
                    comp = m.get("completeness")
                    comp_s = f" [{comp}]" if isinstance(comp, str) and comp != "complete" else ""
                    text_val = m.get("text")
                    body_s = (
                        f'"{_one_line(text_val)}"'
                        if text_val is not None
                        else "(rules unavailable)"
                    )
                    mech_entries.append(
                        _DeferredMechEntry(
                            line=(
                                f"  [{m.get('kind')}] {m.get('name')}{did}"
                                f"{owner_s}{comp_s}: {body_s}"
                            ),
                            msig=msig,
                            priority=0 if is_active_combat_mech else 1,
                            order=m_order,
                            is_static=is_static_mech,
                            prev_in_static=prev_in_static,
                        )
                    )
                mech_entries.sort(key=lambda item: (item.priority, item.order))
                chunks.append(("static", lines))
                lines = []
                chunks.append(("mechanisms", []))
            else:
                lines.append(
                    f"MECHANISMS: omitted ({len(grouped_mechs)} new; "
                    "re-run without --no-mechanisms to inspect)"
                )

    # Query data (other than already-rendered map)
    if reason_code == "shop_review_required" and isinstance(data, dict):
        trigs = [_str(t) for t in _as_list(data_dict.get("triggers"))]
        lines.append(
            f"SHOP_REVIEW: triggers=[{', '.join(trigs)}] "
            f"gold={data_dict.get('gold')}->{data_dict.get('gold_after')} "
            "(resubmit run_act unchanged or revised; this shop will not block again)"
        )
    if data is not None and not (isinstance(data, dict) and set(data_dict.keys()) == {"map"}):
        lines.append("DATA: " + json.dumps(data, ensure_ascii=False))

    if lines:
        chunks.append(("static", lines))

    def _assemble(notice: str | None = None) -> str:
        out_lines: list[str] = []
        for kind, static_lines in chunks:
            if kind in ("receipt", "static"):
                out_lines.extend(static_lines)
            elif kind == "pile_rules" and pile_rule_entries:
                out_lines.append("PILE_CARD_RULES (new):")
                out_lines.extend(item.line for item in pile_rule_entries)
            elif kind == "guidance" and guidance_entries:
                out_lines.append("GUIDANCE (new):")
                out_lines.extend(item.line for item in guidance_entries)
            elif kind == "generated" and gen_entries:
                out_lines.append("GENERATED (new):")
                out_lines.extend(item.line for item in gen_entries)
            elif kind == "mechanisms" and mech_entries:
                out_lines.append("MECHANISMS (new):")
                out_lines.extend(item.line for item in mech_entries)
        if notice:
            out_lines.append(notice)
        return "\n".join(out_lines)

    deferred_guidance: list[_DeferredGuidanceEntry] = []
    deferred_pile_rules: list[_DeferredDefEntry] = []
    deferred_gen: list[_DeferredGenEntry] = []
    deferred_mechs: list[_DeferredMechEntry] = []
    deferred_body: list[str] = []

    def _pop_guidance() -> None:
        g_item = guidance_entries.pop()
        deferred_guidance.append(g_item)
        if not g_item.prev_seen_present or g_item.prev_seen_val == g_item.new_hash:
            seen_guidance.pop(g_item.gid, None)
        else:
            seen_guidance[g_item.gid] = g_item.prev_seen_val
        if g_item.added_first_act:
            guidance_first_act.pop(g_item.gid, None)
        if g_item.added_subjects:
            guidance_subjects.pop(g_item.gid, None)

    def _pop_mech() -> None:
        m_item = mech_entries.pop()
        deferred_mechs.append(m_item)
        seen_mechs.discard(m_item.msig)
        if m_item.is_static and not m_item.prev_in_static:
            static_mechs.discard(m_item.msig)

    def _pop_static_body_line() -> bool:
        for idx in range(len(chunks) - 1, -1, -1):
            ckind, clines = chunks[idx]
            if ckind == "static" and clines:
                deferred_body.append(clines.pop())
                return True
        return False

    rendered = _assemble()
    if _over_budget(rendered):
        while _over_budget(rendered):
            if mech_entries and mech_entries[-1].priority > 0:
                _pop_mech()
            elif pile_rule_entries:
                p_item = pile_rule_entries.pop()
                deferred_pile_rules.append(p_item)
                if p_item.prev_present:
                    seen_defs[p_item.dkey] = p_item.prev_val
                else:
                    seen_defs.pop(p_item.dkey, None)
            elif gen_entries:
                gen_item = gen_entries.pop()
                deferred_gen.append(gen_item)
                seen_gen.discard(gen_item.gsig)
            elif guidance_entries and guidance_entries[-1].priority > 0:
                _pop_guidance()
            elif guidance_entries:
                _pop_guidance()
            elif mech_entries:
                _pop_mech()
            elif _pop_static_body_line():
                pass
            else:
                break
            notice_line = _format_overflow_notice(
                deferred_guidance,
                deferred_pile_rules,
                deferred_gen,
                deferred_mechs,
                deferred_body,
                has_session=has_session,
            )
            rendered = _assemble(notice_line)
        has_any_deferred = bool(
            deferred_guidance
            or deferred_pile_rules
            or deferred_gen
            or deferred_mechs
            or deferred_body
        )
        if _over_budget(rendered) and has_any_deferred:
            notice_line = _format_overflow_notice(
                deferred_guidance,
                deferred_pile_rules,
                deferred_gen,
                deferred_mechs,
                deferred_body,
                has_session=has_session,
                compact=True,
            )
            rendered = _assemble(notice_line)
        if _over_budget(rendered):
            needed = len(rendered.encode("utf-8")) + 1
            raise BudgetTooSmallError(
                f"--max-bytes ({max_bytes}) is too small for the minimal receipt "
                f"(needs at least {needed} bytes); increase --max-bytes or pass --no-budget."
            )

    new_overflow_items: list[JsonObj] = []
    for item in reversed(deferred_guidance):
        g_mark: JsonObj = {"gid": item.gid, "hash": item.new_hash}
        if item.added_first_act and item.first_act is not None:
            g_mark["first_act"] = item.first_act
        if item.subjects:
            g_mark["subjects"] = list(item.subjects)
        new_overflow_items.append(
            {"cat": "guidance", "key": item.gid, "line": item.line, "mark": g_mark}
        )
    for item in reversed(deferred_pile_rules):
        p_mark: JsonObj = {"dkey": item.dkey, "val": item.new_val} if item.new_val else {}
        new_overflow_items.append(
            {"cat": "pile_rules", "key": item.dkey, "line": item.line, "mark": p_mark}
        )
    for item in reversed(deferred_gen):
        new_overflow_items.append(
            {
                "cat": "generated",
                "key": item.gsig,
                "line": item.line,
                "mark": {"gsig": item.gsig},
            }
        )
    for item in reversed(deferred_mechs):
        new_overflow_items.append(
            {
                "cat": "mechanisms",
                "key": item.msig,
                "line": item.line,
                "mark": {"msig": item.msig, "is_static": item.is_static},
            }
        )
    seen_body_hashes: dict[str, int] = {}
    for body_line in reversed(deferred_body):
        bh = _hash(body_line)
        occ = seen_body_hashes.get(bh, 0)
        seen_body_hashes[bh] = occ + 1
        new_overflow_items.append(
            {"cat": "body", "key": f"{bh}#{occ}", "line": body_line, "mark": {}}
        )

    if has_session:
        prior_overflow = _load_overflow_items(cache)
        retained_overflow = [
            it
            for it in prior_overflow
            if not _is_overflow_item_seen(
                it,
                seen_guidance=seen_guidance,
                seen_defs=seen_defs,
                seen_gen=seen_gen,
                seen_mechs=seen_mechs,
            )
        ]
        merged_overflow = _merge_overflow_items(retained_overflow, new_overflow_items)
        if merged_overflow:
            cache["overflow_items"] = merged_overflow
        else:
            cache.pop("overflow_items", None)
    else:
        cache.pop("overflow_items", None)

    if phase != "combat":
        last_piles_node = ""
        combat_hand_defs = {}
        last_orbs_shown = False
        last_end_turn_hash = ""
        last_end_turn_shown = False
        last_combat_turn = None

    cache["calls"] = calls
    cache["defs"] = seen_defs
    cache["mechs"] = sorted(seen_mechs)
    cache["static_mechs"] = sorted(static_mechs)
    cache["gen"] = sorted(seen_gen)
    cache["relics"] = seen_relics
    cache["guidance"] = seen_guidance
    cache["guidance_first_act"] = guidance_first_act
    cache["guidance_subjects"] = guidance_subjects
    cache["last_segment_start_act"] = last_segment_start_act
    cache["potions_hash"] = last_potions_hash
    cache["potions_no_usable_hash"] = last_potions_no_usable_hash
    cache["piles_hash"] = last_piles_hash
    cache["piles_node"] = last_piles_node
    cache["combat_hand_defs"] = _dump_combat_hand_defs(combat_hand_defs)
    cache["deck_counts"] = last_deck_counts
    cache["map_topo_hash"] = last_map_topo_hash
    cache["map_odds"] = last_map_odds
    cache["orbs_shown"] = last_orbs_shown
    cache["melodies_shown"] = last_melodies_shown
    cache["turn_activity_shown"] = last_turn_activity_shown
    cache["end_turn_hash"] = last_end_turn_hash
    cache["end_turn_shown"] = last_end_turn_shown
    cache["combat_turn"] = last_combat_turn
    if last_base_draw > 0:
        cache["last_base_draw"] = last_base_draw
    return rendered


def cmd_tools(url: str, *, raw: bool = False) -> int:
    code, text = _http_get(url.rstrip("/") + "/tools")
    if code == 0:
        print(text, file=sys.stderr)
        return 1
    if code != 200:
        print(f"HTTP {code}: {text}", file=sys.stderr)
        return 1
    if raw:
        print(text)
        return 0
    try:
        data = _as_dict(json.loads(text))
    except json.JSONDecodeError as err:
        print(f"Invalid JSON from /tools: {err}", file=sys.stderr)
        return 1
    roles = _as_dict(data.get("roles"))
    for role_name in ("run", "combat"):
        print(f"[{role_name}]")
        for item in _as_list(roles.get(role_name)):
            td = _as_dict(item)
            print(f"  - {td.get('name')}: {_one_line(td.get('description'))}")
    return 0


def _parsed_arg_flags(
    tool_name: str,
    arg_text: str,
    *,
    confirmed_steps: int | None = None,
) -> tuple[bool, bool, set[str]]:
    """Return (is_state_inspect, contains_empty_select_step, skipped_interact_actions)."""
    try:
        parsed = _as_dict(json.loads(arg_text))
    except json.JSONDecodeError:
        return False, False, set()
    is_state = tool_name == "run_inspect" and parsed.get("area") == "state"
    steps = [_as_dict(s) for s in _as_list(parsed.get("steps"))]
    if confirmed_steps is not None:
        steps = steps[: max(0, confirmed_steps)]
    has_empty_select = tool_name == "run_act" and any(
        s.get("kind") == "select" and not _as_list(s.get("refs")) for s in steps
    )
    skipped_interacts: set[str] = set()
    if tool_name == "run_act":
        # Record interact actions preceding an empty select in the confirmed prefix so
        # skipped Prayer Wheel rewards stay guarded even if a later step stops.
        for idx, step in enumerate(steps):
            if step.get("kind") == "select" and not _as_list(step.get("refs")):
                for prev in steps[:idx]:
                    if prev.get("kind") == "interact" and prev.get("action") is not None:
                        skipped_interacts.add(_str(prev.get("action")))
    return is_state, has_empty_select, skipped_interacts


def _validate_notes_fields(fields: JsonObj, *, prefix: str) -> str | None:
    if "summary" in fields:
        return f"{prefix}: summary is not allowed in external mode (use core, plan, other)"
    allowed = {"core", "plan", "other"}
    unknown = sorted(k for k in fields if k not in allowed)
    if unknown:
        return f"{prefix}: unknown field(s) {', '.join(unknown)} (allowed: core, plan, other)"
    if not any(k in fields for k in allowed):
        return f"{prefix}: supply at least one of core, plan, or other"
    if "plan" in fields:
        plan_val = fields["plan"]
        if not isinstance(plan_val, str):
            return f"{prefix}: plan must be a string"
        if len(plan_val) > RUN_NOTES_PLAN_MAX_CHARS:
            return f"{prefix}: plan is {len(plan_val)} chars (max {RUN_NOTES_PLAN_MAX_CHARS})"
    if "other" in fields and not isinstance(fields["other"], str):
        return f"{prefix}: other must be a string"
    if "core" in fields:
        core_raw = fields["core"]
        if not isinstance(core_raw, list):
            return (
                f"{prefix}: core must be a JSON array of up to "
                f"{RUN_NOTES_CORE_MAX_ITEMS} distinct non-empty strings"
            )
        core_items = _as_list(cast(object, core_raw))
        if len(core_items) > RUN_NOTES_CORE_MAX_ITEMS:
            return f"{prefix}: core has {len(core_items)} items (max {RUN_NOTES_CORE_MAX_ITEMS})"
        seen_core: set[str] = set()
        for item in core_items:
            if not isinstance(item, str) or len(item) == 0:
                return f"{prefix}: core entries must be non-empty strings"
            if item in seen_core:
                return f"{prefix}: core entries must be distinct (duplicate {item!r})"
            seen_core.add(item)
    return None


def _unique_object_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"duplicate JSON key {k!r}")
        out[k] = v
    return out


def _clip_plan(plan: str, max_chars: int = RUN_NOTES_PLAN_MAX_CHARS) -> tuple[str, str]:
    """Split an overlong plan at a sentence or word boundary <= max_chars - 3 + '...'."""
    limit = max(1, max_chars - 3)
    candidate = plan[:limit]
    min_boundary = limit // 2
    split_at = -1
    for sep in ("\n", ". ", "; ", "! ", "? ", "。", "；"):
        idx = candidate.rfind(sep)
        if idx >= min_boundary:
            end_idx = idx + len(sep.rstrip())
            if end_idx > split_at:
                split_at = end_idx
    if split_at < min_boundary:
        ws_idx = candidate.rfind(" ")
        if ws_idx >= min_boundary:
            split_at = ws_idx
    if split_at < min_boundary:
        split_at = limit
    head = plan[:split_at].rstrip()
    tail = plan[split_at:].lstrip()
    return f"{head}...", tail


def _fetch_server_notes(url: str) -> JsonObj | None:
    ncode, ntext = _http_post(f"{url.rstrip('/')}/tools/run_notes", '{"mode":"read"}')
    if ncode != 200:
        return None
    try:
        npayload = _as_dict(json.loads(ntext))
    except json.JSONDecodeError:
        return None
    if _as_dict(npayload.get("outcome")).get("status") != "completed":
        return None
    ndata = _as_dict(npayload.get("data"))
    if isinstance(ndata.get("notes"), dict):
        return _as_dict(ndata.get("notes"))
    return None


def _prepare_notes_payload(
    tool_name: str,
    arg_text: str,
    *,
    clip_notes: bool,
    fetch_existing_other: Callable[[], str | None] | None = None,
) -> tuple[str, str | None, str | None]:
    if tool_name not in ("run_notes", "run_act"):
        return arg_text, None, None
    try:
        parsed_raw: object = json.loads(arg_text, object_pairs_hook=_unique_object_pairs)
    except (json.JSONDecodeError, ValueError) as err:
        if tool_name == "run_notes":
            return arg_text, None, f"run_notes rejected locally: invalid JSON ({err})"
        return arg_text, None, None
    if not isinstance(parsed_raw, dict):
        if tool_name == "run_notes":
            return arg_text, None, "run_notes rejected locally: payload must be a JSON object"
        return arg_text, None, None
    parsed = _as_dict(cast(object, parsed_raw))
    if tool_name == "run_notes":
        mode = parsed.get("mode")
        if mode == "read":
            extra = sorted(k for k in parsed if k != "mode")
            if extra:
                return (
                    arg_text,
                    None,
                    "run_notes rejected locally: unexpected field(s) for mode=read: "
                    f"{', '.join(extra)}",
                )
            return arg_text, None, None
        if mode != "write":
            return arg_text, None, "run_notes rejected locally: mode must be 'read' or 'write'"
        fields = {k: v for k, v in parsed.items() if k != "mode"}
    else:
        if "notes" not in parsed:
            return arg_text, None, None
        notes_raw = parsed["notes"]
        if not isinstance(notes_raw, dict):
            return arg_text, None, "run_notes rejected locally: run_act.notes must be a JSON object"
        fields = _as_dict(cast(object, notes_raw))

    clip_notice: str | None = None
    if (
        clip_notes
        and "plan" in fields
        and isinstance(fields["plan"], str)
        and len(fields["plan"]) > RUN_NOTES_PLAN_MAX_CHARS
        and ("other" not in fields or isinstance(fields["other"], str))
    ):
        probe_fields = dict(fields)
        probe_fields["plan"] = ""
        probe_err = _validate_notes_fields(probe_fields, prefix="run_notes rejected locally")
        if probe_err is not None:
            return arg_text, None, probe_err
        orig_plan = fields["plan"]
        orig_len = len(orig_plan)
        clipped, tail = _clip_plan(orig_plan, RUN_NOTES_PLAN_MAX_CHARS)
        fields["plan"] = clipped
        if tail:
            if "other" in fields:
                existing_other: str | None = _str(fields.get("other"))
            elif fetch_existing_other is not None:
                existing_other = fetch_existing_other()
                if existing_other is None:
                    return (
                        arg_text,
                        None,
                        "run_notes rejected locally: --clip-notes could not read existing notes "
                        "from server (busy or unavailable); retry or supply notes.other explicitly",
                    )
            else:
                existing_other = ""
            fields["other"] = f"{tail}\n{existing_other}" if existing_other else tail
        if tool_name == "run_notes":
            parsed["plan"] = fields["plan"]
            if "other" in fields:
                parsed["other"] = fields["other"]
        else:
            parsed["notes"] = fields
        arg_text = json.dumps(parsed, ensure_ascii=False)
        clip_notice = f"NOTE_CLIPPED: plan trimmed {orig_len}->{len(clipped)}"

    err = _validate_notes_fields(fields, prefix="run_notes rejected locally")
    if err is not None:
        return arg_text, None, err
    return arg_text, clip_notice, None


def _render_overflow_page(
    page_items: list[tuple[str, str]],
    *,
    remaining_count: int,
    compact_footer: bool = False,
) -> str:
    out_lines: list[str] = []
    prev_cat = ""
    for cat, line in page_items:
        if cat != prev_cat:
            out_lines.append(_OVERFLOW_CATEGORY_HEADERS[cat])
            prev_cat = cat
        out_lines.append(line)
    if remaining_count > 0:
        if compact_footer:
            out_lines.append(f"OVERFLOW: {remaining_count} more -> `sts2_cli overflow`")
        else:
            out_lines.append(
                f"OVERFLOW: {remaining_count} more item(s) remaining "
                "-> run `sts2_cli overflow` again."
            )
    return "\n".join(out_lines)


def cmd_overflow(
    url: str,
    *,
    session: str | None,
    max_bytes: int | None = DEFAULT_MAX_BYTES,
) -> int:
    def _fits(text: str) -> bool:
        if max_bytes is None:
            return True
        return len(text.encode("utf-8")) + 1 <= max_bytes

    cache = _load_cache(session, url=url)
    queue = _load_overflow_items(cache)
    if not queue:
        empty_msg = "OVERFLOW: none"
        if not _fits(empty_msg):
            needed = len(empty_msg.encode("utf-8")) + 1
            print(
                f"--max-bytes ({max_bytes}) is too small for the minimal overflow reply "
                f"(needs at least {needed} bytes); increase --max-bytes or pass --no-budget.",
                file=sys.stderr,
            )
            return 2
        print(empty_msg)
        return 0

    page_items: list[tuple[str, str]] = []
    consumed_items: list[JsonObj] = []
    compact_footer = False

    while queue:
        item = queue[0]
        cat = _str(item.get("cat"))
        line = _str(item.get("line"))
        rem_after = len(queue) - 1
        candidate = _render_overflow_page(
            page_items + [(cat, line)],
            remaining_count=rem_after,
        )
        if _fits(candidate):
            page_items.append((cat, line))
            consumed_items.append(queue.pop(0))
            continue
        if rem_after > 0:
            candidate_compact = _render_overflow_page(
                page_items + [(cat, line)],
                remaining_count=rem_after,
                compact_footer=True,
            )
            if _fits(candidate_compact):
                page_items.append((cat, line))
                consumed_items.append(queue.pop(0))
                compact_footer = True
                continue
        if page_items:
            break

        # First item alone exceeds max_bytes: split at a valid UTF-8 character boundary.
        assert max_bytes is not None
        chosen_prefix = ""
        chosen_rest = line
        for use_compact in (False, True):
            shell = _render_overflow_page(
                [(cat, "")],
                remaining_count=len(queue),
                compact_footer=use_compact,
            )
            avail = max_bytes - (len(shell.encode("utf-8")) + 1)
            prefix, rest = _split_utf8_prefix(line, avail)
            if prefix:
                chosen_prefix = prefix
                chosen_rest = rest
                compact_footer = use_compact
                break
        if not chosen_prefix:
            shell_min = _render_overflow_page(
                [(cat, "")],
                remaining_count=len(queue),
                compact_footer=True,
            )
            needed = len(shell_min.encode("utf-8")) + 2
            print(
                f"--max-bytes ({max_bytes}) is too small for a minimal overflow page "
                f"(needs at least {needed} bytes); increase --max-bytes or pass --no-budget.",
                file=sys.stderr,
            )
            return 2
        page_items.append((cat, chosen_prefix))
        updated_head = dict(item)
        updated_head["line"] = chosen_rest
        queue[0] = updated_head
        break

    page_text = _render_overflow_page(
        page_items,
        remaining_count=len(queue),
        compact_footer=compact_footer,
    )
    if not _fits(page_text) and len(queue) > 0:
        compact_footer = True
        page_text = _render_overflow_page(
            page_items,
            remaining_count=len(queue),
            compact_footer=True,
        )
    if not _fits(page_text):
        needed = len(page_text.encode("utf-8")) + 1
        print(
            f"--max-bytes ({max_bytes}) is too small for a minimal overflow page "
            f"(needs at least {needed} bytes); increase --max-bytes or pass --no-budget.",
            file=sys.stderr,
        )
        return 2

    for done_item in consumed_items:
        _apply_overflow_item_mark(done_item, cache)
    if queue:
        cache["overflow_items"] = queue
    else:
        cache.pop("overflow_items", None)
    _save_cache(session, cache, url=url)
    print(page_text)
    return 0


def cmd_call(
    url: str,
    tool_name: str,
    arg_text: str,
    *,
    session: str | None,
    full: bool,
    raw: bool,
    auto: bool = False,
    handoff_trim: bool = False,
    force_map_topology: bool = False,
    include_mechanisms: bool = True,
    include_act_mechanisms: bool = False,
    max_bytes: int | None = DEFAULT_MAX_BYTES,
    stop_on_act_change: bool = False,
    stop_before_boss2: bool = False,
    relay_calls: int | None = None,
    relay_before_boss: int | None = None,
    relay_before_elite: int | None = None,
    segment_start: bool = False,
    clip_notes: bool = False,
) -> int:
    if segment_start and full:
        print("--segment-start cannot be combined with --full.", file=sys.stderr)
        return 2
    clip_notice: str | None = None
    if not raw:

        def _read_existing_other() -> str | None:
            existing = _fetch_server_notes(url)
            if existing is None:
                return None
            other_val = existing.get("other")
            return other_val if isinstance(other_val, str) else ""

        arg_text, clip_notice, local_err = _prepare_notes_payload(
            tool_name,
            arg_text,
            clip_notes=clip_notes,
            fetch_existing_other=_read_existing_other,
        )
        if local_err is not None:
            print(local_err, file=sys.stderr)
            return 2
    guidance_query = "?guidance=same_role" if (handoff_trim and not raw and not full) else ""
    endpoint = f"{url.rstrip('/')}/tools/{tool_name}{guidance_query}"
    code, text = _http_post(endpoint, arg_text)
    if code == 0:
        print(text, file=sys.stderr)
        return 1
    if raw or code != 200:
        print(f"HTTP {code}" if code != 200 else "", end="\n" if code != 200 else "")
        print(text)
        return 0 if code == 200 else 1
    try:
        payload = _as_dict(json.loads(text))
    except json.JSONDecodeError:
        print(text)
        return 1
    cache = _load_cache(session, url=url)
    prev_act_before_call = _int(cache.get("last_act"), -1)
    prev_bosses_left_before_call = _opt_int(cache.get("last_bosses_left"))
    was_new_run = _reset_session_if_new_run(payload, cache)
    if was_new_run:
        prev_act_before_call = -1
        prev_bosses_left_before_call = None
    initial_prog = _as_dict(_as_dict(payload.get("state")).get("progress"))
    initial_payload_act = _int(initial_prog.get("act"), -1)
    initial_bosses_left = _opt_int(initial_prog.get("bosses_left"))
    caller_outcome = _as_dict(payload.get("outcome"))
    caller_status = _str(caller_outcome.get("status"))
    confirmed_prefix: int | None = None
    if caller_status == "stopped":
        confirmed_prefix = _int(caller_outcome.get("completed_steps"))
    elif caller_status == "unknown":
        confirmed_prefix = _int(caller_outcome.get("confirmed_steps"))
    elif caller_status != "completed":
        confirmed_prefix = 0
    is_state_inspect, has_select, skipped_interacts = _parsed_arg_flags(
        tool_name, arg_text, confirmed_steps=confirmed_prefix
    )
    if caller_status in ("completed", "stopped", "unknown"):
        _record_observed_auto_guards(payload, cache, skipped_card_actions=skipped_interacts)
    auto_log: list[str] = []
    can_auto = (
        auto
        and not segment_start
        and not (handoff_trim and tool_name.startswith("combat_"))
        and (tool_name in ("run_act", "combat_act") or is_state_inspect)
    )
    if can_auto:
        payload, auto_log = _run_auto_advance(
            url,
            payload,
            cache,
            allow_stateful_auto=session is not None,
            skip_card_open=has_select,
            stop_on_act_change=stop_on_act_change or handoff_trim,
            initial_prev_act=prev_act_before_call,
            stop_before_boss2=stop_before_boss2,
            initial_prev_bosses_left=prev_bosses_left_before_call,
            handoff_trim=handoff_trim,
            relay_calls=relay_calls,
            relay_before_boss=relay_before_boss,
            relay_before_elite=relay_before_elite,
        )
    segment_notes: JsonObj | None = None
    if segment_start and _as_dict(payload.get("state")):
        segment_notes = _fetch_server_notes(url)
    effective_prev_act = prev_act_before_call if prev_act_before_call >= 0 else initial_payload_act
    effective_prev_bosses_left = (
        prev_bosses_left_before_call
        if prev_bosses_left_before_call is not None
        else (
            initial_bosses_left
            if initial_bosses_left is not None and initial_bosses_left > 1
            else None
        )
    )
    try:
        rendered = render_reply(
            payload,
            cache,
            full=full or (was_new_run and not segment_start),
            segment_start=segment_start,
            tool_name=tool_name,
            force_map_topology=force_map_topology,
            handoff_trim=handoff_trim,
            include_mechanisms=include_mechanisms,
            include_act_mechanisms=include_act_mechanisms,
            max_bytes=max_bytes,
            auto_log=auto_log,
            caller_outcome=caller_outcome,
            relay_calls=relay_calls,
            relay_before_boss=relay_before_boss,
            relay_before_elite=relay_before_elite,
            stop_on_act_change=stop_on_act_change or handoff_trim,
            stop_before_boss2=stop_before_boss2,
            prev_act=effective_prev_act,
            prev_bosses_left=effective_prev_bosses_left,
            notes=segment_notes,
            clip_notice=clip_notice,
            has_session=session is not None,
        )
    except BudgetTooSmallError as err:
        is_notes_write = False
        if tool_name == "run_notes":
            try:
                parsed_arg = json.loads(arg_text)
                is_notes_write = isinstance(parsed_arg, dict) and parsed_arg.get("mode") == "write"
            except json.JSONDecodeError:
                is_notes_write = False
        is_write_call = tool_name in ("run_act", "combat_act") or is_notes_write
        direct_write_sent = is_write_call and caller_status in ("completed", "stopped", "unknown")
        if direct_write_sent or bool(auto_log):
            parts: list[str] = []
            if direct_write_sent:
                steps_key = "confirmed_steps" if caller_status == "unknown" else "completed_steps"
                steps_val = caller_outcome.get(steps_key)
                if isinstance(steps_val, int):
                    parts.append(f"{steps_key}={steps_val}")
            if auto_log:
                parts.append(f"auto_steps={len(auto_log)}")
            detail = f" ({', '.join(parts)})" if parts else ""
            fallback = (
                f"OUTCOME: {caller_status}{detail}\n"
                "Write already sent; do not retry. Use read-only inspect with larger --max-bytes."
            )
            if max_bytes is None or len(f"{fallback}\n".encode()) <= max_bytes:
                print(fallback)
            else:
                print(fallback, file=sys.stderr)
            _save_cache(session, cache, url=url)
            return 0
        print(str(err), file=sys.stderr)
        return 2
    print(rendered)
    _save_cache(session, cache, url=url)
    return 0


def _build_parser() -> argparse.ArgumentParser:
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--url", default=argparse.SUPPRESS, help="External backend base URL.")
    shared.add_argument(
        "--session",
        default=argparse.SUPPRESS,
        help="Session ID for deduplicating unchanged descriptions/relics/deck/mechanisms.",
    )
    shared.add_argument(
        "--full",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print a full compact snapshot and reset this session's delta baseline.",
    )
    shared.add_argument(
        "--segment-start",
        action="store_true",
        default=argparse.SUPPRESS,
        help=(
            "Compact relay segment start for 'state': reset session_calls and conversation-local "
            "dedup state while preserving run-level guards and owned-passive guidance pruning."
        ),
    )
    shared.add_argument(
        "--auto",
        action=argparse.BooleanOptionalAction,
        default=argparse.SUPPRESS,
        help=(
            "Auto-advance strictly mechanical zero-branch Run steps "
            "(gold/relic/free potion/open sole card/proceed after card skip/"
            "open shop/chest/proceed/architect epilogue/sole map path)."
        ),
    )
    shared.add_argument(
        "--handoff",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Trim cross-phase payload on combat entry/exit for multi-agent handoffs.",
    )
    shared.add_argument(
        "--stop-on-act-change",
        action=argparse.BooleanOptionalAction,
        default=argparse.SUPPRESS,
        help="Stop --auto advancement immediately when the act number increments.",
    )
    shared.add_argument(
        "--stop-before-boss2",
        action=argparse.BooleanOptionalAction,
        default=argparse.SUPPRESS,
        help="Stop --auto advancement before traveling into Final Act Boss 2.",
    )
    shared.add_argument(
        "--clip-notes",
        action=argparse.BooleanOptionalAction,
        default=argparse.SUPPRESS,
        help="Auto-clip overlong notes.plan to <=300 chars and prepend overflow to notes.other.",
    )
    shared.add_argument(
        "--relay-calls",
        type=int,
        default=argparse.SUPPRESS,
        metavar="N",
        help="Append RELAY_RECOMMENDED to OUTCOME once session_calls >= N on a run screen.",
    )
    shared.add_argument(
        "--relay-before-boss",
        type=int,
        default=argparse.SUPPRESS,
        metavar="N",
        help=(
            "Emit RELAY_RECOMMENDED and halt --auto on map before a Boss room "
            "once session_calls >= N."
        ),
    )
    shared.add_argument(
        "--relay-before-elite",
        type=int,
        default=argparse.SUPPRESS,
        metavar="N",
        help=(
            "Emit RELAY_RECOMMENDED and halt --auto on map before an Act 2/3 sole-path Elite "
            "once session_calls >= N."
        ),
    )
    shared.add_argument(
        "--no-mechanisms",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Omit MECHANISMS blocks from this output without marking them as seen.",
    )
    shared.add_argument(
        "--act-mechanisms",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Include owner=act and owner=act:* raw combat mechanisms on run screens.",
    )
    shared.add_argument(
        "--max-bytes",
        type=int,
        default=argparse.SUPPRESS,
        metavar="N",
        help=(
            f"Maximum UTF-8 stdout bytes before deferring non-essential blocks "
            f"(default {DEFAULT_MAX_BYTES})."
        ),
    )
    shared.add_argument(
        "--no-budget",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Disable the stdout byte-budget spillover guard.",
    )
    shared.add_argument(
        "--raw",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print raw JSON response.",
    )

    parser = argparse.ArgumentParser(
        description="Compact CLI client for STS2 Harness external HTTP tools."
    )
    parser.add_argument("--url", default=DEFAULT_URL, help="External backend base URL.")
    parser.add_argument(
        "--session",
        default=DEFAULT_SESSION,
        help="Session ID for deduplicating unchanged descriptions/relics/deck/mechanisms.",
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Print a full compact snapshot and reset this session's delta baseline.",
    )
    parser.add_argument(
        "--segment-start",
        action="store_true",
        help=(
            "Compact relay segment start for 'state': reset session_calls and conversation-local "
            "dedup state while preserving run-level guards and owned-passive guidance pruning."
        ),
    )
    parser.add_argument(
        "--auto",
        action=argparse.BooleanOptionalAction,
        default=_env_flag("STS2_AUTO"),
        help=(
            "Auto-advance strictly mechanical zero-branch Run steps "
            "(gold/relic/free potion/open sole card/proceed after card skip/"
            "open shop/chest/proceed/architect epilogue/sole map path)."
        ),
    )
    parser.add_argument(
        "--handoff",
        action="store_true",
        help="Trim cross-phase payload on combat entry/exit for multi-agent handoffs.",
    )
    parser.add_argument(
        "--stop-on-act-change",
        action=argparse.BooleanOptionalAction,
        default=_env_flag("STS2_STOP_ON_ACT_CHANGE"),
        help="Stop --auto advancement immediately when the act number increments.",
    )
    parser.add_argument(
        "--stop-before-boss2",
        action=argparse.BooleanOptionalAction,
        default=_env_flag("STS2_STOP_BEFORE_BOSS2"),
        help="Stop --auto advancement before traveling into Final Act Boss 2.",
    )
    parser.add_argument(
        "--clip-notes",
        action=argparse.BooleanOptionalAction,
        default=_env_flag("STS2_CLIP_NOTES"),
        help="Auto-clip overlong notes.plan to <=300 chars and prepend overflow to notes.other.",
    )
    parser.add_argument(
        "--relay-calls",
        type=int,
        default=_env_relay_calls(),
        metavar="N",
        help="Append RELAY_RECOMMENDED to OUTCOME once session_calls >= N on a run screen.",
    )
    parser.add_argument(
        "--relay-before-boss",
        type=int,
        default=_env_optional_int("STS2_RELAY_BEFORE_BOSS"),
        metavar="N",
        help=(
            "Emit RELAY_RECOMMENDED and halt --auto on map before a Boss room "
            "once session_calls >= N."
        ),
    )
    parser.add_argument(
        "--relay-before-elite",
        type=int,
        default=_env_optional_int("STS2_RELAY_BEFORE_ELITE"),
        metavar="N",
        help=(
            "Emit RELAY_RECOMMENDED and halt --auto on map before an Act 2/3 sole-path Elite "
            "once session_calls >= N."
        ),
    )
    parser.add_argument(
        "--no-mechanisms",
        action="store_true",
        help="Omit MECHANISMS blocks from this output without marking them as seen.",
    )
    parser.add_argument(
        "--act-mechanisms",
        action="store_true",
        help="Include owner=act and owner=act:* raw combat mechanisms on run screens.",
    )
    parser.add_argument(
        "--max-bytes",
        type=int,
        default=_env_max_bytes(),
        metavar="N",
        help=(
            f"Maximum UTF-8 stdout bytes before deferring non-essential blocks "
            f"(default {DEFAULT_MAX_BYTES})."
        ),
    )
    parser.add_argument(
        "--no-budget",
        action="store_true",
        help="Disable the stdout byte-budget spillover guard.",
    )
    parser.add_argument("--raw", action="store_true", help="Print raw JSON response.")

    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tools", parents=[shared], help="List available run and combat tools.")
    sub.add_parser(
        "overflow",
        parents=[shared],
        help="Print full lines deferred by the byte-budget guard on the previous call.",
    )

    p_call = sub.add_parser(
        "call", parents=[shared], help="Invoke POST /tools/<name> with JSON arguments."
    )
    p_call.add_argument("tool", help="Tool name (e.g., run_inspect, combat_act).")
    p_call.add_argument("json_arg", nargs="?", default="{}", help="JSON argument object.")

    p_state = sub.add_parser("state", parents=[shared], help="Inspect current state.")
    p_state.add_argument("role", choices=["run", "combat"])

    p_map = sub.add_parser("map", parents=[shared], help="Inspect act map.")
    p_map.add_argument("role", choices=["run", "combat"])

    p_act = sub.add_parser("act", parents=[shared], help="Submit run_act or combat_act steps.")
    p_act.add_argument("role", choices=["run", "combat"])
    p_act.add_argument(
        "payload",
        nargs="?",
        default=None,
        help='JSON steps array "[...]" or full argument object \'{"steps":[...]}\'.',
    )
    p_act.add_argument(
        "--steps",
        "--json",
        dest="steps_flag",
        default=None,
        help="Alias for positional JSON steps array or argument object.",
    )
    p_act.add_argument("--reason", default=None, help="Optional short reason string.")
    p_act.add_argument(
        "--notes",
        default=None,
        help="Optional JSON strategy notes patch for run_act (core/plan/other).",
    )

    p_notes = sub.add_parser("notes", parents=[shared], help="Read or write run_notes.")
    p_notes.add_argument("mode", choices=["read", "write"])
    p_notes.add_argument("payload", nargs="?", default="{}", help="JSON fields for mode=write.")
    return parser


def main() -> int:
    parser = _build_parser()
    args = parser.parse_args()
    url = _str(args.url)
    session = args.session if isinstance(args.session, str) else None
    full = bool(args.full)
    segment_start = bool(args.segment_start)
    raw = bool(args.raw)
    auto = bool(args.auto)
    handoff = bool(args.handoff)
    stop_on_act_change = bool(args.stop_on_act_change) or handoff
    stop_before_boss2 = bool(args.stop_before_boss2)
    clip_notes = bool(args.clip_notes)
    relay_calls_raw: object = args.relay_calls
    relay_calls: int | None = None
    if relay_calls_raw is not None:
        if (
            not isinstance(relay_calls_raw, int)
            or isinstance(relay_calls_raw, bool)
            or relay_calls_raw <= 0
        ):
            print("--relay-calls must be a positive integer.", file=sys.stderr)
            return 2
        relay_calls = relay_calls_raw
    relay_before_boss_raw: object = args.relay_before_boss
    relay_before_boss: int | None = None
    if relay_before_boss_raw is not None:
        if (
            not isinstance(relay_before_boss_raw, int)
            or isinstance(relay_before_boss_raw, bool)
            or relay_before_boss_raw <= 0
        ):
            print("--relay-before-boss must be a positive integer.", file=sys.stderr)
            return 2
        relay_before_boss = relay_before_boss_raw
    relay_before_elite_raw: object = args.relay_before_elite
    relay_before_elite: int | None = None
    if relay_before_elite_raw is not None:
        if (
            not isinstance(relay_before_elite_raw, int)
            or isinstance(relay_before_elite_raw, bool)
            or relay_before_elite_raw <= 0
        ):
            print("--relay-before-elite must be a positive integer.", file=sys.stderr)
            return 2
        relay_before_elite = relay_before_elite_raw
    include_mechanisms = not bool(args.no_mechanisms)
    include_act_mechanisms = bool(args.act_mechanisms)
    max_bytes: int | None
    if bool(args.no_budget):
        max_bytes = None
    else:
        max_bytes_raw: object = args.max_bytes
        if max_bytes_raw is None:
            max_bytes = None
        elif (
            not isinstance(max_bytes_raw, int)
            or isinstance(max_bytes_raw, bool)
            or max_bytes_raw <= 0
        ):
            print(
                "--max-bytes must be a positive integer (or pass --no-budget).",
                file=sys.stderr,
            )
            return 2
        else:
            max_bytes = max_bytes_raw
    cmd = _str(args.cmd)

    if segment_start:
        if full:
            print("--segment-start cannot be combined with --full.", file=sys.stderr)
            return 2
        if cmd != "state":
            print("--segment-start is only supported for 'state'.", file=sys.stderr)
            return 2

    if cmd == "tools":
        return cmd_tools(url, raw=raw)
    if cmd == "overflow":
        return cmd_overflow(url, session=session, max_bytes=max_bytes)
    if cmd == "call":
        return cmd_call(
            url,
            _str(args.tool),
            _str(args.json_arg),
            session=session,
            full=full,
            raw=raw,
            auto=auto,
            handoff_trim=handoff,
            include_mechanisms=include_mechanisms,
            include_act_mechanisms=include_act_mechanisms,
            max_bytes=max_bytes,
            stop_on_act_change=stop_on_act_change,
            stop_before_boss2=stop_before_boss2,
            relay_calls=relay_calls,
            relay_before_boss=relay_before_boss,
            relay_before_elite=relay_before_elite,
            clip_notes=clip_notes,
        )
    if cmd == "state":
        return cmd_call(
            url,
            f"{args.role}_inspect",
            '{"area":"state"}',
            session=session,
            full=full,
            raw=raw,
            auto=auto and not segment_start,
            handoff_trim=handoff,
            include_mechanisms=include_mechanisms,
            include_act_mechanisms=include_act_mechanisms,
            max_bytes=max_bytes,
            stop_on_act_change=stop_on_act_change,
            stop_before_boss2=stop_before_boss2,
            relay_calls=relay_calls,
            relay_before_boss=relay_before_boss,
            relay_before_elite=relay_before_elite,
            segment_start=segment_start,
            clip_notes=clip_notes,
        )
    if cmd == "map":
        return cmd_call(
            url,
            f"{args.role}_inspect",
            '{"area":"map"}',
            session=session,
            full=full,
            raw=raw,
            auto=False,
            handoff_trim=handoff,
            force_map_topology=True,
            include_mechanisms=include_mechanisms,
            include_act_mechanisms=include_act_mechanisms,
            max_bytes=max_bytes,
            stop_on_act_change=stop_on_act_change,
            stop_before_boss2=stop_before_boss2,
            relay_calls=relay_calls,
            relay_before_boss=relay_before_boss,
            relay_before_elite=relay_before_elite,
            clip_notes=clip_notes,
        )
    if cmd == "act":
        if args.payload is not None and args.steps_flag is not None:
            print(
                "Pass either positional payload or --steps/--json, not both.",
                file=sys.stderr,
            )
            return 2
        raw_payload = args.payload if args.payload is not None else args.steps_flag
        if raw_payload is None:
            print(
                "Missing act payload. Pass a JSON steps array, e.g.: "
                'act combat \'[{"kind":"play_card","card":"..."},{"kind":"end_turn"}]\'',
                file=sys.stderr,
            )
            return 2
        try:
            parsed: object = json.loads(_str(raw_payload))
        except json.JSONDecodeError as err:
            print(f"Invalid JSON for act payload: {err}", file=sys.stderr)
            return 2
        if isinstance(parsed, list):
            body: JsonObj = {"steps": _as_list(cast(object, parsed))}
            if args.reason:
                body["reason"] = _str(args.reason)
        elif isinstance(parsed, dict):
            body = _as_dict(cast(object, parsed))
            if args.reason and "reason" not in body:
                body["reason"] = _str(args.reason)
        else:
            print("act payload must be a JSON array of steps or object.", file=sys.stderr)
            return 2
        if args.notes is not None:
            if args.role != "run":
                print("--notes is only supported for `act run`.", file=sys.stderr)
                return 2
            try:
                parsed_notes_arg: object = json.loads(_str(args.notes))
            except json.JSONDecodeError as err:
                print(f"Invalid JSON for --notes: {err}", file=sys.stderr)
                return 2
            if not isinstance(parsed_notes_arg, dict):
                print("--notes must be a JSON object with core/plan/other.", file=sys.stderr)
                return 2
            body["notes"] = _as_dict(cast(object, parsed_notes_arg))
        if not raw:
            step_field_hints = {
                "play_card": "card",
                "use_potion": "potion",
                "discard_potion": "potion",
                "interact": "action",
            }
            for idx, raw_step in enumerate(_as_list(body.get("steps")), 1):
                st = _as_dict(raw_step)
                skind = _str(st.get("kind"))
                expected = step_field_hints.get(skind)
                if expected and "ref" in st and expected not in st:
                    print(
                        f'Invalid step #{idx} ({skind}): use "{expected}" instead of "ref" '
                        f'(e.g. {{"kind":"{skind}","{expected}":"..."}}).',
                        file=sys.stderr,
                    )
                    return 2
        return cmd_call(
            url,
            f"{args.role}_act",
            json.dumps(body, ensure_ascii=False),
            session=session,
            full=full,
            raw=raw,
            auto=auto,
            handoff_trim=handoff,
            include_mechanisms=include_mechanisms,
            include_act_mechanisms=include_act_mechanisms,
            max_bytes=max_bytes,
            stop_on_act_change=stop_on_act_change,
            stop_before_boss2=stop_before_boss2,
            relay_calls=relay_calls,
            relay_before_boss=relay_before_boss,
            relay_before_elite=relay_before_elite,
            clip_notes=clip_notes,
        )
    if cmd == "notes":
        if args.mode == "read":
            body_str = '{"mode":"read"}'
        else:
            try:
                parsed_notes: object = json.loads(_str(args.payload))
            except json.JSONDecodeError as err:
                print(f"Invalid JSON for notes write: {err}", file=sys.stderr)
                return 2
            if not isinstance(parsed_notes, dict):
                print("notes write payload must be a JSON object.", file=sys.stderr)
                return 2
            fields = _as_dict(cast(object, parsed_notes))
            fields["mode"] = "write"
            body_str = json.dumps(fields, ensure_ascii=False)
        return cmd_call(
            url,
            "run_notes",
            body_str,
            session=session,
            full=full,
            raw=raw,
            auto=False,
            handoff_trim=handoff,
            include_mechanisms=include_mechanisms,
            include_act_mechanisms=include_act_mechanisms,
            max_bytes=max_bytes,
            stop_on_act_change=stop_on_act_change,
            stop_before_boss2=stop_before_boss2,
            relay_calls=relay_calls,
            relay_before_boss=relay_before_boss,
            relay_before_elite=relay_before_elite,
            clip_notes=clip_notes,
        )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
