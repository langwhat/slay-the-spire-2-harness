#!/usr/bin/env python3
"""Inspect a headless STS2 run directory (archive.sqlite, diagnostics.jsonl, and .run history)."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import zlib
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass
from pathlib import Path

from sts2_harness.recording_storage import (
    SHARED_BLOCK_PREFIX,
    archive_path,
    read_blob,
    readable_archive,
)

type JsonScalar = str | int | float | bool | None
type JsonValue = JsonScalar | list[JsonValue] | dict[str, JsonValue]
type JsonObject = dict[str, JsonValue]


def _as_dict(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _as_list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _as_str(value: JsonValue, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _as_int(value: JsonValue, default: int = 0) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _as_optional_int(value: JsonValue) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


class ArchiveReader:
    def __init__(self, db_path: Path) -> None:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        self._conn = sqlite3.connect(uri, uri=True)
        self._conn.row_factory = sqlite3.Row
        self._blobs: dict[str, JsonValue] = {}
        self._tables: set[str] = {
            str(row["name"])
            for row in self._conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }

    def close(self) -> None:
        self._conn.close()

    def _has_table(self, name: str) -> bool:
        return name in self._tables

    def blob(self, digest: str | None) -> JsonValue:
        if not digest:
            return None
        if digest in self._blobs:
            return self._blobs[digest]
        row = self._conn.execute("SELECT content FROM blobs WHERE digest = ?", (digest,)).fetchone()
        if row is None:
            return None
        raw: object = row["content"]
        text: str
        if isinstance(raw, bytes):
            if raw.startswith(SHARED_BLOCK_PREFIX):
                raw = read_blob(self._conn, digest)
            else:
                try:
                    raw = zlib.decompress(raw)
                except zlib.error:
                    pass
            text = raw.decode("utf-8", errors="replace")
        elif isinstance(raw, str):
            text = raw
        else:
            return None
        try:
            parsed: JsonValue = json.loads(text)
        except json.JSONDecodeError:
            parsed = text
        self._blobs[digest] = parsed
        return parsed

    def _resolve_rendered_text(self, value: JsonValue) -> str:
        if isinstance(value, str):
            return value
        if isinstance(value, dict):
            digest = _as_str(value.get("text_digest"))
            if digest:
                resolved = self.blob(digest)
                return (
                    resolved
                    if isinstance(resolved, str)
                    else json.dumps(resolved, ensure_ascii=False)
                )
            body = _as_str(value.get("body"))
            if body:
                return body
        return ""

    def iter_observations(self) -> list[tuple[int, JsonObject]]:
        if not self._has_table("records"):
            return []
        result: list[tuple[int, JsonObject]] = []
        for row in self._conn.execute("SELECT sequence, reply FROM records ORDER BY sequence"):
            seq = int(row["sequence"])
            reply_raw = row["reply"]
            if not isinstance(reply_raw, str):
                continue
            reply_meta = _as_dict(json.loads(reply_raw))
            for digest in _as_list(reply_meta.get("observations")):
                obs = _as_dict(self.blob(_as_str(digest)))
                if obs:
                    result.append((seq, obs))
        return result

    def model_summary(self) -> dict[str, JsonValue]:
        role_counts: Counter[str] = Counter()
        models: Counter[str] = Counter()
        efforts: Counter[str] = Counter()
        failures = 0
        retries = 0
        in_tok = 0
        out_tok = 0
        cache_r = 0
        cache_w = 0
        reason_tok = 0

        if self._has_table("model_requests"):
            for row in self._conn.execute(
                "SELECT role, stream, failure FROM model_requests ORDER BY sequence"
            ):
                stream = str(row["stream"] or "")
                eff_role = "deck" if stream.startswith("deck:") else str(row["role"])
                role_counts[eff_role] += 1
                if row["failure"] is not None:
                    failures += 1

        if self._has_table("model_attempts"):
            for row in self._conn.execute(
                "SELECT attempt, value FROM model_attempts ORDER BY sequence, attempt"
            ):
                if int(row["attempt"]) > 1:
                    retries += 1
                val = _as_dict(self.blob(str(row["value"])))
                rep = _as_dict(val.get("reply"))
                if rep:
                    in_tok += _as_int(rep.get("input_tokens"))
                    out_tok += _as_int(rep.get("output_tokens"))
                    cache_r += _as_int(rep.get("cache_read_tokens"))
                    cache_w += _as_int(rep.get("cache_write_tokens"))
                    reason_tok += _as_int(rep.get("reasoning_tokens"))
                    model_name = _as_str(rep.get("response_model")) or _as_str(
                        rep.get("requested_model")
                    )
                    if model_name:
                        models[model_name] += 1
                    effort = _as_str(rep.get("requested_effort"))
                    if effort:
                        efforts[effort] += 1

        gaps = (
            int(self._conn.execute("SELECT COUNT(*) FROM gaps").fetchone()[0])
            if self._has_table("gaps")
            else 0
        )
        recoveries = (
            int(self._conn.execute("SELECT COUNT(*) FROM model_recoveries").fetchone()[0])
            if self._has_table("model_recoveries")
            else 0
        )
        cache_pct = round((cache_r / in_tok) * 100.0, 1) if in_tok else 0.0
        return {
            "requests_total": sum(role_counts.values()),
            "requests_by_role": {k: int(v) for k, v in role_counts.items()},
            "models": {k: int(v) for k, v in models.items()},
            "efforts": {k: int(v) for k, v in efforts.items()},
            "retries": retries,
            "failures": failures,
            "recoveries": recoveries,
            "gaps": gaps,
            "input_tokens": in_tok,
            "cache_read_tokens": cache_r,
            "cache_write_tokens": cache_w,
            "cache_hit_pct": cache_pct,
            "output_tokens": out_tok,
            "reasoning_tokens": reason_tok,
        }

    def run_viewer_reasons(self) -> list[dict[str, JsonValue]]:
        if not self._has_table("viewer_reasons"):
            return []
        reasons: list[dict[str, JsonValue]] = []
        for row in self._conn.execute("SELECT id, sequence, value FROM viewer_reasons ORDER BY id"):
            raw = row["value"]
            if not isinstance(raw, str):
                continue
            val = _as_dict(json.loads(raw))
            if _as_str(val.get("role")) == "run":
                reasons.append(
                    {
                        "sequence": int(row["sequence"]),
                        "kind": _as_str(val.get("kind")),
                        "display_reason": _as_str(val.get("display_reason")),
                    }
                )
        return reasons

    def _has_branch_monsters(self, map_obj: JsonObject) -> bool:
        summaries = map_obj.get("branch_summaries")
        if isinstance(summaries, dict):
            return any("monsters" in _as_dict(v) for v in summaries.values())
        if isinstance(summaries, list):
            return any("monsters" in _as_dict(v) for v in summaries)
        return False

    def audit_pool_and_suffixes(
        self, observations: list[tuple[int, JsonObject]]
    ) -> dict[str, JsonValue]:
        with_pool: Counter[str] = Counter()
        without_pool: Counter[str] = Counter()
        transitions: list[JsonValue] = []
        last_ids: tuple[str, ...] | None = None

        for seq, obs in observations:
            loc = _as_dict(obs.get("location"))
            st = _as_dict(obs.get("state"))
            prog = _as_dict(st.get("progress"))
            player = _as_dict(st.get("player"))
            owner = _as_str(loc.get("owner"), "None")
            screen = _as_str(st.get("screen"), "None")
            key = f"{owner}:{screen}"
            map_obj = _as_dict(obs.get("map"))
            pool = _as_dict(map_obj.get("unknown_event_pool"))
            if pool:
                with_pool[key] += 1
                elig = _as_list(pool.get("eligible_events"))
                ids = tuple(_as_str(_as_dict(item).get("definition_id")) for item in elig)
                if ids != last_ids:
                    added = sorted(set(ids) - set(last_ids or ())) if last_ids is not None else []
                    removed = sorted(set(last_ids or ()) - set(ids)) if last_ids is not None else []
                    transitions.append(
                        {
                            "sequence": seq,
                            "act": _as_int(prog.get("act")),
                            "floor": _as_int(prog.get("floor")),
                            "gold": _as_int(player.get("gold")),
                            "hp": _as_int(player.get("hp")),
                            "eligible_count": len(ids),
                            "added": list(added),
                            "removed": list(removed),
                        }
                    )
                    last_ids = ids
            else:
                without_pool[key] += 1

        suffix_pool_hits: Counter[str] = Counter()
        suffix_leaks: list[JsonValue] = []
        weak_trace: list[JsonValue] = []
        branch_monsters = 0
        last_screen_by_stream: dict[str, str] = {}

        if self._has_table("model_requests"):
            for row in self._conn.execute(
                "SELECT sequence, role, stream, input FROM model_requests ORDER BY sequence"
            ):
                seq = int(row["sequence"])
                stream = str(row["stream"] or "")
                eff_role = "deck" if stream.startswith("deck:") else str(row["role"])
                inp = _as_dict(self.blob(str(row["input"])))
                for digest in _as_list(inp.get("suffix")):
                    item = _as_dict(self.blob(_as_str(digest)))
                    it_kind = _as_str(item.get("kind"))
                    it_role = _as_str(item.get("role"))
                    if it_role == "system" or it_kind == "assistant":
                        continue

                    obs_obj: JsonObject = {}
                    data_obj: JsonObject = {}
                    if it_kind == "result":
                        obs_obj = _as_dict(item.get("observation"))
                        data_obj = _as_dict(item.get("data"))
                    else:
                        content = _as_dict(item.get("content"))
                        if it_kind == "baseline":
                            obs_obj = content
                        else:
                            obs_obj = _as_dict(content.get("observation"))

                    screen = _as_str(_as_dict(obs_obj.get("choice")).get("screen")) or _as_str(
                        obs_obj.get("screen")
                    )
                    if screen:
                        last_screen_by_stream[stream] = screen
                    effective_screen = screen or last_screen_by_stream.get(stream, "")
                    is_map = effective_screen == "map"

                    obs_map = _as_dict(obs_obj.get("map"))
                    data_map = _as_dict(data_obj.get("map"))
                    rendered_text = self._resolve_rendered_text(item.get("text"))

                    has_pool_in_obs = obs_map.get("unknown_event_pool") is not None
                    has_pool_in_data = data_map.get("unknown_event_pool") is not None
                    has_pool_in_text = "unknown_event_pool" in rendered_text
                    if has_pool_in_obs or has_pool_in_data or has_pool_in_text:
                        hit_key = f"{eff_role}:{it_kind}:map={is_map}"
                        suffix_pool_hits[hit_key] += 1
                        if eff_role != "run" or not is_map:
                            suffix_leaks.append(
                                {
                                    "sequence": seq,
                                    "role": eff_role,
                                    "stream": stream,
                                    "kind": it_kind,
                                    "screen": effective_screen,
                                }
                            )

                    if eff_role == "run" and obs_map:
                        if self._has_branch_monsters(obs_map):
                            branch_monsters += 1
                        prog_obj = _as_dict(obs_obj.get("progress"))
                        wk = _as_optional_int(obs_map.get("weak_combats_left"))
                        nc = _as_optional_int(obs_map.get("normal_combats_this_act"))
                        if wk is not None or is_map:
                            weak_trace.append(
                                {
                                    "sequence": seq,
                                    "floor": _as_optional_int(prog_obj.get("floor")),
                                    "screen": effective_screen,
                                    "normal_combats_this_act": nc,
                                    "weak_combats_left": wk,
                                    "has_unknown_event_pool": has_pool_in_obs,
                                }
                            )

        return {
            "raw_with_pool_by_screen": {k: int(v) for k, v in with_pool.items()},
            "raw_without_pool_by_screen": {k: int(v) for k, v in without_pool.items()},
            "pool_transitions": transitions,
            "suffix_pool_hits": {k: int(v) for k, v in suffix_pool_hits.items()},
            "suffix_leaks": suffix_leaks,
            "branch_summaries_with_monsters": branch_monsters,
            "weak_combats_trace": weak_trace,
        }

    def audit_mechanisms(
        self, observations: list[tuple[int, JsonObject]]
    ) -> list[dict[str, JsonValue]]:
        found: set[tuple[str, str, str]] = set()
        for _, obs in observations:
            raw_mechs = obs.get("mechanisms")
            entries: list[tuple[str, JsonValue]] = []
            if isinstance(raw_mechs, dict):
                entries = list(raw_mechs.items())
            elif isinstance(raw_mechs, list):
                for idx, item in enumerate(raw_mechs):
                    item_dict = _as_dict(item)
                    mid = (
                        _as_str(item_dict.get("id"))
                        or _as_str(item_dict.get("definition_id"))
                        or _as_str(item_dict.get("name"))
                        or str(idx)
                    )
                    entries.append((mid, item))
            for mid, mval in entries:
                if isinstance(mval, dict):
                    comp = _as_str(mval.get("completeness"))
                    txt = _as_str(mval.get("text")) or _as_str(mval.get("summary"))
                else:
                    comp = ""
                    txt = str(mval)
                if (comp and comp != "exact") or "[approx]" in txt:
                    found.add((mid, comp, txt))
        return [{"id": mid, "completeness": comp, "text": txt} for mid, comp, txt in sorted(found)]

    def collect_localized_names(self, observations: list[tuple[int, JsonObject]]) -> dict[str, str]:
        names: dict[str, str] = {}

        def _record(did: str, name: str) -> None:
            if did and name:
                if did not in names or (names[did].endswith("+") and not name.endswith("+")):
                    names[did] = name

        for _, obs in observations:
            objects = _as_dict(obs.get("objects"))
            for obj_val in objects.values():
                obj = _as_dict(obj_val)
                _record(_as_str(obj.get("definition_id")), _as_str(obj.get("name")))
            enc = _as_dict(obs.get("encounter"))
            _record(_as_str(enc.get("definition_id")), _as_str(enc.get("name")))
            st = _as_dict(obs.get("state"))
            st_enc = _as_dict(st.get("encounter"))
            _record(_as_str(st_enc.get("definition_id")), _as_str(st_enc.get("name")))
            for enemy_val in _as_list(st.get("enemies")):
                enemy = _as_dict(enemy_val)
                _record(_as_str(enemy.get("definition_id")), _as_str(enemy.get("name")))
            ev = _as_dict(st.get("event"))
            _record(_as_str(ev.get("definition_id")), _as_str(ev.get("name")))
        return names


@dataclass(frozen=True)
class DiagnosticsSummary:
    total_events: int
    malformed_lines: int
    levels: dict[str, int]
    warning_or_error_count: int
    mechanism_metrics_summary: JsonObject


def _read_diagnostics(diag_path: Path) -> DiagnosticsSummary:
    levels: Counter[str] = Counter()
    warn_err = 0
    malformed = 0
    mech_summary: JsonObject = {}
    total = 0
    if diag_path.is_file():
        with diag_path.open(encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    entry = _as_dict(json.loads(line))
                except json.JSONDecodeError:
                    malformed += 1
                    continue
                total += 1
                lvl = _as_str(entry.get("level"), "UNKNOWN")
                levels[lvl] += 1
                if lvl not in ("INFO", "DEBUG"):
                    warn_err += 1
                if _as_str(entry.get("event")) == "mechanism_metrics_summary":
                    mech_summary = entry
    return DiagnosticsSummary(
        total_events=total,
        malformed_lines=malformed,
        levels={k: int(v) for k, v in levels.items()},
        warning_or_error_count=warn_err,
        mechanism_metrics_summary=mech_summary,
    )


def _find_history_run(instance_dir: Path) -> Path | None:
    matches = sorted(instance_dir.glob("appdata/**/saves/history/*.run"))
    return matches[-1] if matches else None


def _format_outcome(summary: JsonObject) -> str:
    if summary.get("history_file") is None:
        return "IN_PROGRESS"
    if summary.get("win"):
        return "WIN"
    if summary.get("was_abandoned"):
        return "ABANDONED"
    killer = _as_str(summary.get("killed_by_encounter"))
    if not killer or killer == "NONE.NONE":
        killer = _as_str(summary.get("killed_by_event"))
    return f"DEFEAT ({killer})" if killer and killer != "NONE.NONE" else "DEFEAT"


def _extract_floors(history: JsonObject, names: dict[str, str]) -> list[JsonObject]:
    floors: list[JsonObject] = []
    floor_num = 0
    for act_idx, act_val in enumerate(_as_list(history.get("map_point_history")), start=1):
        for fl_val in _as_list(act_val):
            floor_num += 1
            fl = _as_dict(fl_val)
            stats_list = _as_list(fl.get("player_stats"))
            ps = _as_dict(stats_list[0]) if stats_list else {}
            rooms_out: list[JsonValue] = []
            for rm_val in _as_list(fl.get("rooms")):
                rm = _as_dict(rm_val)
                model_id = _as_str(rm.get("model_id"))
                monsters = [
                    names.get(_as_str(m), _as_str(m)) for m in _as_list(rm.get("monster_ids"))
                ]
                rooms_out.append(
                    {
                        "room_type": _as_str(rm.get("room_type")),
                        "model_id": model_id,
                        "model_name": names.get(model_id, model_id),
                        "turns_taken": _as_int(rm.get("turns_taken")),
                        "monsters": list(monsters),
                    }
                )
            card_choices: list[JsonValue] = []
            for cc_val in _as_list(ps.get("card_choices")):
                cc = _as_dict(cc_val)
                cid = _as_str(_as_dict(cc.get("card")).get("id"))
                card_choices.append(
                    {
                        "id": cid,
                        "name": names.get(cid, cid),
                        "picked": bool(cc.get("was_picked")),
                    }
                )
            floors.append(
                {
                    "floor": floor_num,
                    "act": act_idx,
                    "map_point_type": _as_str(fl.get("map_point_type")),
                    "hp": _as_int(ps.get("current_hp")),
                    "max_hp": _as_int(ps.get("max_hp")),
                    "damage_taken": _as_int(ps.get("damage_taken")),
                    "hp_healed": _as_int(ps.get("hp_healed")),
                    "gold": _as_int(ps.get("current_gold")),
                    "gold_gained": _as_int(ps.get("gold_gained")),
                    "gold_spent": _as_int(ps.get("gold_spent")),
                    "rooms": rooms_out,
                    "card_choices": card_choices,
                    "relic_choices": ps.get("relic_choices") or [],
                    "potion_choices": ps.get("potion_choices") or [],
                    "potion_used": ps.get("potion_used") or [],
                    "rest_site_choices": ps.get("rest_site_choices") or [],
                    "upgraded_cards": ps.get("upgraded_cards") or [],
                    "cards_transformed": ps.get("cards_transformed") or [],
                }
            )
    return floors


def _resolve_instance_dir(run_dir: Path) -> Path:
    if archive_path(run_dir / "archive.sqlite").is_file():
        return run_dir
    if archive_path(run_dir / "instance" / "archive.sqlite").is_file():
        return run_dir / "instance"
    raise FileNotFoundError(f"archive.sqlite not found under {run_dir}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect a live STS2 headless run directory for reports and verification."
    )
    parser.add_argument("run_dir", type=Path, help="Run directory or instance directory")
    parser.add_argument("--summary", action="store_true", help="Show run & model summary")
    parser.add_argument("--floors", action="store_true", help="Show floor-by-floor data")
    parser.add_argument(
        "--audit-pool",
        action="store_true",
        help="Audit unknown_event_pool gating, transitions, and weak-pool tracking",
    )
    parser.add_argument(
        "--mechanisms",
        action="store_true",
        help="List partial/[approx] mechanisms observed in the run",
    )
    parser.add_argument("--reasons", action="store_true", help="Show Run display reasons")
    parser.add_argument("--all", action="store_true", help="Include every section")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    show_all = args.all or not (
        args.summary or args.floors or args.audit_pool or args.mechanisms or args.reasons
    )
    instance_dir = _resolve_instance_dir(args.run_dir)
    with (
        readable_archive(instance_dir / "archive.sqlite") as database,
        closing(ArchiveReader(database)) as reader,
    ):
        observations = reader.iter_observations()
        names = reader.collect_localized_names(observations)
        history_path = _find_history_run(instance_dir)
        history: JsonObject = (
            _as_dict(json.loads(history_path.read_text(encoding="utf-8")))
            if history_path is not None
            else {}
        )
        diag = _read_diagnostics(instance_dir / "diagnostics.jsonl")

        payload: JsonObject = {"instance_dir": str(instance_dir)}
        if show_all or args.summary:
            players = _as_list(history.get("players"))
            p0 = _as_dict(players[0]) if players else {}
            payload["summary"] = {
                "seed": _as_str(history.get("seed")),
                "character": _as_str(p0.get("character")),
                "ascension": _as_int(history.get("ascension")),
                "build_id": _as_str(history.get("build_id")),
                "win": bool(history.get("win")),
                "was_abandoned": bool(history.get("was_abandoned")),
                "killed_by_encounter": _as_str(history.get("killed_by_encounter")),
                "killed_by_event": _as_str(history.get("killed_by_event")),
                "run_time_seconds": _as_int(history.get("run_time")),
                "history_file": str(history_path) if history_path is not None else None,
                "deck_count": len(_as_list(p0.get("deck"))),
                "relics": [
                    names.get(_as_str(_as_dict(r).get("id")), _as_str(_as_dict(r).get("id")))
                    for r in _as_list(p0.get("relics"))
                ],
                "model": reader.model_summary(),
                "diagnostics": asdict(diag),
            }
        if show_all or args.audit_pool:
            payload["pool_audit"] = reader.audit_pool_and_suffixes(observations)
        if show_all or args.mechanisms:
            payload["partial_mechanisms"] = list(reader.audit_mechanisms(observations))
        if show_all or args.floors:
            payload["floors"] = list(_extract_floors(history, names))
        if args.reasons or args.all:
            payload["run_reasons"] = list(reader.run_viewer_reasons())

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if "summary" in payload:
        s = _as_dict(payload["summary"])
        m = _as_dict(s.get("model"))
        d = _as_dict(s.get("diagnostics"))
        outcome = _format_outcome(s)
        run_label = args.run_dir.resolve().name
        print(f"=== RUN SUMMARY ({run_label}) ===")
        print(
            f"Outcome: {outcome} | Seed: {s.get('seed')} | "
            f"{s.get('character')} A{s.get('ascension')} | "
            f"{s.get('build_id')} | {s.get('run_time_seconds')}s"
        )
        print(
            f"Model: {m.get('requests_total')} reqs {m.get('requests_by_role')} | "
            f"retries={m.get('retries')} failures={m.get('failures')} gaps={m.get('gaps')} | "
            f"tokens in={m.get('input_tokens'):,} (cache {m.get('cache_hit_pct')}%) "
            f"out={m.get('output_tokens'):,} (reasoning {m.get('reasoning_tokens'):,})"
        )
        print(
            f"Diagnostics: {d.get('total_events')} events, "
            f"warnings/errors={d.get('warning_or_error_count')}, "
            f"malformed={d.get('malformed_lines')}"
        )
        relics_s = ", ".join(map(str, _as_list(s.get("relics"))))
        print(f"Deck ({s.get('deck_count')} cards) | Relics: {relics_s}")

    if "pool_audit" in payload:
        pa = _as_dict(payload["pool_audit"])
        print("\n=== POOL & WEAK-COMBAT AUDIT ===")
        print("Raw WITH unknown_event_pool:", pa.get("raw_with_pool_by_screen"))
        print("Raw WITHOUT unknown_event_pool:", pa.get("raw_without_pool_by_screen"))
        print("Suffix unknown_event_pool hits:", pa.get("suffix_pool_hits"))
        print("Suffix leaks:", pa.get("suffix_leaks"))
        print("Branch summaries with monsters:", pa.get("branch_summaries_with_monsters"))
        print(f"Pool transitions ({len(_as_list(pa.get('pool_transitions')))}):")
        for tr_val in _as_list(pa.get("pool_transitions")):
            tr = _as_dict(tr_val)
            print(
                f"  seq={tr.get('sequence')} A{tr.get('act')}F{tr.get('floor')} "
                f"gold={tr.get('gold')} hp={tr.get('hp')}: {tr.get('eligible_count')} eligible "
                f"+{tr.get('added')} -{tr.get('removed')}"
            )

    if "partial_mechanisms" in payload:
        pms = _as_list(payload["partial_mechanisms"])
        print(f"\n=== PARTIAL / [approx] MECHANISMS ({len(pms)}) ===")
        for pm_val in pms:
            pm = _as_dict(pm_val)
            print(f"  {pm.get('id')} ({pm.get('completeness')}): {_as_str(pm.get('text'))[:180]}")

    if "floors" in payload:
        fls = _as_list(payload["floors"])
        print(f"\n=== FLOORS ({len(fls)}) ===")
        for fl_val in fls:
            fl = _as_dict(fl_val)
            rooms = _as_list(fl.get("rooms"))
            room_parts: list[str] = []
            for r in rooms:
                rd = _as_dict(r)
                monsters_s = ",".join(map(str, _as_list(rd.get("monsters"))))
                suffix = f"({monsters_s}, {rd.get('turns_taken')}t)" if monsters_s else ""
                room_parts.append(f"{rd.get('room_type')}:{rd.get('model_name')}{suffix}")
            rm_desc = ", ".join(room_parts)
            picks = [
                f"{'*' if _as_dict(c).get('picked') else ''}{_as_dict(c).get('name')}"
                for c in _as_list(fl.get("card_choices"))
            ]
            pick_s = f" | cards=[{', '.join(picks)}]" if picks else ""
            hp_s = (
                f"hp={fl.get('hp')}/{fl.get('max_hp')} "
                f"(dmg={fl.get('damage_taken')}, heal={fl.get('hp_healed')})"
            )
            print(
                f"  F{int(_as_int(fl.get('floor'))):02d} A{fl.get('act')} "
                f"[{fl.get('map_point_type')}] {rm_desc} | {hp_s} "
                f"gold={fl.get('gold')}{pick_s}"
            )

    if "run_reasons" in payload:
        print("\n=== RUN DISPLAY REASONS ===")
        for r_val in _as_list(payload["run_reasons"]):
            r = _as_dict(r_val)
            print(f"  seq={r.get('sequence')} [{r.get('kind')}]: {r.get('display_reason')}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
