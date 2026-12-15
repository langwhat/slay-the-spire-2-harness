# Results

## All six characters, Ascension 10, 42 runs with short guides (2026-12-15)

**39 wins, 3 losses (92.9%).** Best streak: **37 consecutive wins** (Runs 01–37 across all six characters). The Wilson 95% confidence interval for the win rate is **81.0%–97.5%**.

All 42 runs (7 per character) played from start to the game's own victory or defeat without save/load or viewer input on a fixed core revision, fixed [`sts2-short-guides`](https://github.com/langwhat/sts2-short-guides) revision, fixed model, and fixed `v0.115.0` game build across three consecutive zero-change sub-batches on macOS headless instances:

- **Sub-batch 1 (Runs 01–10):** Fool × 5, Necrobinder × 5 (`10W–0L`).
- **Sub-batch 2 (Runs 11–30):** Ironclad × 5, Silent × 5, Regent × 5, Defect × 5 (`20W–0L`).
- **Sub-batch 3 (Runs 31–42):** Two 6-character rotation rounds (`IRONCLAD`, `SILENT`, `REGENT`, `NECROBINDER`, `DEFECT`, `FOOL`; `9W–3L`, with Runs 31–37 extending the unbroken streak to 37 before Run 38 Silent fell at Floor 49).

### By character

| Character | Wins | Losses | Win rate |
| --- | ---: | ---: | ---: |
| Ironclad | 7 | 0 | 100.0% |
| Regent | 7 | 0 | 100.0% |
| Defect | 7 | 0 | 100.0% |
| Silent | 6 | 1 | 85.7% |
| Necrobinder | 6 | 1 | 85.7% |
| Fool | 6 | 1 | 85.7% |

### Setup

| Item | Value |
| --- | --- |
| Game | Slay the Spire 2 `v0.115.0` (`5b7e59a8`, macOS headless, Standard mode) |
| Characters and difficulty | All 6 characters (`IRONCLAD`, `SILENT`, `REGENT`, `NECROBINDER`, `DEFECT`, `FOOL`), 7 runs each = 42 runs, Ascension 10, random seeds |
| Core | [`138f682`](https://github.com/langwhat/slay-the-spire-2-harness/commit/138f6821c9b374b165e9f75893e9bd40087a3908) for all 42 runs |
| Mod | `sts2agent` built from core revision `138f682` (SHA-256 `9aee71327d3879f0a06cd2c14d6c349f90123a29d3d3c8cd7b445f8bfe07866b`) |
| External knowledge | [`sts2-short-guides`](https://github.com/langwhat/sts2-short-guides) at revision [`09dd2da`](https://github.com/langwhat/sts2-short-guides/commit/09dd2da012f7c870850bd755c7333bd19ea1f110) (`entry_documents_enabled=true`) |
| Model | `gpt-6.3-astra`, Responses protocol, reasoning effort `high`, context window 300,000 |
| Mode | Minimal mode (`STS2_MINIMAL=true`), built-in driver, `STS2_SHADOW_AHEAD=false`, `--presentation instant`, no viewer input |
| Launch | Isolated concurrent macOS headless instances on a veteran fully-unlocked save template |

### Usage and timing summary

- **Totals across 42 runs:** 20.03 hours of in-game run time, 11,070 model requests (2 transient retries, 0 failures, 0 archive gaps), 327,640,987 input tokens (296,310,609 cached, **90.4%** overall cache hit rate), and 1,521,698 output tokens (including 610,476 reasoning tokens).
- **All 42 runs (median):** **29.4 minutes**, 7.98M input tokens (7.23M cached), and 36.0K output tokens.
- **39 winning runs (median):** **29.3 minutes**, 8.07M input tokens (7.37M cached), and 35.8K output tokens.

### Per-run results

Runs are listed in execution order across the three consecutive zero-change sub-batches. Token totals sum provider-reported usage across all model attempts recorded in each run's SQLite archive (cached input is included in input tokens; reasoning is included in output tokens). Final floor, final HP, defeating encounter, and elapsed time come from each run's native `saves/history/*.run` file and were cross-checked against the core archive.

| # | Character | Seed | Result | Floor | HP | Defeated by | Core | Requests | Input tokens | Cached input | Output tokens | Reasoning | Elapsed | Files |
| --- | --- | --- | --- | ---: | ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 01 | Fool | `UJ7P9DS89WC4` | Win | 49 | 74 | — | `138f682` | 216 | 6,329,551 | 5,663,298 | 27,310 | 9,278 | 21:13 | [01-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/01-fool) |
| 02 | Fool | `54GB4XAKM8AG` | Win | 49 | 60 | — | `138f682` | 333 | 10,805,326 | 9,896,427 | 41,646 | 13,499 | 33:03 | [02-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/02-fool) |
| 03 | Fool | `D14PN0SRVYRR` | Win | 49 | 33 | — | `138f682` | 256 | 8,069,538 | 7,372,505 | 32,518 | 12,450 | 28:26 | [03-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/03-fool) |
| 04 | Fool | `HLWQRF20Y8L3` | Win | 49 | 62 | — | `138f682` | 234 | 7,215,102 | 6,474,487 | 33,434 | 13,522 | 25:10 | [04-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/04-fool) |
| 05 | Fool | `7ULS01UJCZ6N` | Win | 49 | 48 | — | `138f682` | 259 | 9,760,799 | 8,972,140 | 34,331 | 13,651 | 30:26 | [05-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/05-fool) |
| 06 | Necrobinder | `UES8SZQH481D` | Win | 49 | 25 | — | `138f682` | 278 | 9,153,001 | 8,374,935 | 41,102 | 18,203 | 32:13 | [06-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/06-necrobinder) |
| 07 | Necrobinder | `UKQRW08B9LXN` | Win | 49 | 33 | — | `138f682` | 166 | 5,501,004 | 4,959,084 | 30,237 | 15,583 | 22:12 | [07-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/07-necrobinder) |
| 08 | Necrobinder | `B7LD9653ZS8A` | Win | 49 | 80 | — | `138f682` | 283 | 8,579,634 | 7,730,725 | 39,308 | 15,840 | 30:38 | [08-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/08-necrobinder) |
| 09 | Necrobinder | `B2P17KYMSBME` | Win | 49 | 55 | — | `138f682` | 255 | 7,124,342 | 6,398,138 | 34,489 | 14,160 | 26:35 | [09-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/09-necrobinder) |
| 10 | Necrobinder | `YU9WAR3GLCG6` | Win | 49 | 26 | — | `138f682` | 185 | 5,038,363 | 4,403,048 | 27,151 | 11,434 | 20:35 | [10-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/10-necrobinder) |
| 11 | Ironclad | `QN35SSUZCR4G` | Win | 49 | 67 | — | `138f682` | 311 | 8,418,914 | 7,584,779 | 38,647 | 14,150 | 30:02 | [11-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/11-ironclad) |
| 12 | Ironclad | `RJ8XEP3FUTC6` | Win | 49 | 70 | — | `138f682` | 262 | 6,894,404 | 6,183,406 | 32,288 | 11,932 | 25:04 | [12-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/12-ironclad) |
| 13 | Ironclad | `LUPC2CERX0AK` | Win | 49 | 27 | — | `138f682` | 246 | 6,644,964 | 5,978,435 | 34,014 | 14,098 | 25:20 | [13-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/13-ironclad) |
| 14 | Ironclad | `FQAF50AASYPQ` | Win | 49 | 7 | — | `138f682` | 227 | 5,740,331 | 5,122,226 | 33,216 | 14,277 | 25:28 | [14-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/14-ironclad) |
| 15 | Ironclad | `UUFBU41VCPDY` | Win | 49 | 47 | — | `138f682` | 201 | 5,929,429 | 5,317,519 | 23,885 | 8,677 | 19:23 | [15-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/15-ironclad) |
| 16 | Silent | `X8CQDR54ZDEE` | Win | 49 | 66 | — | `138f682` | 330 | 9,457,460 | 8,568,132 | 44,120 | 16,038 | 32:59 | [16-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/16-silent) |
| 17 | Silent | `HYEPMJ2DEFZU` | Win | 49 | 77 | — | `138f682` | 298 | 8,657,299 | 7,853,446 | 36,152 | 11,733 | 28:54 | [17-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/17-silent) |
| 18 | Silent | `ZS5DXD6QXCC3` | Win | 49 | 108 | — | `138f682` | 245 | 6,687,088 | 6,002,076 | 30,156 | 10,551 | 23:19 | [18-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/18-silent) |
| 19 | Silent | `UFVAUFT71TQE` | Win | 49 | 38 | — | `138f682` | 311 | 9,701,064 | 8,842,852 | 43,073 | 16,545 | 32:44 | [19-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/19-silent) |
| 20 | Silent | `TND4NPKZ58WA` | Win | 49 | 17 | — | `138f682` | 255 | 7,313,763 | 6,656,803 | 34,419 | 13,865 | 26:05 | [20-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/20-silent) |
| 21 | Regent | `46ZJ8DSWMZGU` | Win | 49 | 15 | — | `138f682` | 338 | 10,168,452 | 9,263,225 | 48,693 | 21,733 | 36:26 | [21-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/21-regent) |
| 22 | Regent | `HQ6XRHMVM8QP` | Win | 49 | 71 | — | `138f682` | 206 | 6,212,372 | 5,560,494 | 25,789 | 9,001 | 19:39 | [22-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/22-regent) |
| 23 | Regent | `MJALQK6LUV25` | Win | 49 | 11 | — | `138f682` | 295 | 8,732,410 | 7,949,691 | 44,178 | 18,710 | 32:23 | [23-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/23-regent) |
| 24 | Regent | `ADL67TEYPGU2` | Win | 49 | 7 | — | `138f682` | 324 | 9,516,034 | 8,706,607 | 46,469 | 19,220 | 34:50 | [24-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/24-regent) |
| 25 | Regent | `SYA1CJE6BEVM` | Win | 49 | 10 | — | `138f682` | 286 | 8,337,184 | 7,593,541 | 37,130 | 15,201 | 28:28 | [25-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/25-regent) |
| 26 | Defect | `FQRTT6B6FJUX` | Win | 49 | 35 | — | `138f682` | 192 | 5,309,190 | 4,724,891 | 28,735 | 12,603 | 21:13 | [26-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/26-defect) |
| 27 | Defect | `RV8YR7EYDW3V` | Win | 49 | 65 | — | `138f682` | 307 | 8,597,370 | 7,762,727 | 43,328 | 18,615 | 31:55 | [27-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/27-defect) |
| 28 | Defect | `FU2CVF5KWRVP` | Win | 49 | 106 | — | `138f682` | 313 | 9,531,364 | 8,653,555 | 39,388 | 12,982 | 29:55 | [28-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/28-defect) |
| 29 | Defect | `9N5GZNQDPTEF` | Win | 49 | 66 | — | `138f682` | 274 | 7,675,823 | 6,880,449 | 40,625 | 17,225 | 29:08 | [29-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/29-defect) |
| 30 | Defect | `P7LR6SU3MCG3` | Win | 49 | 28 | — | `138f682` | 316 | 9,717,544 | 8,847,170 | 42,172 | 16,428 | 31:16 | [30-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/30-defect) |
| 31 | Ironclad | `G8G5LXQ3PCHY` | Win | 49 | 38 | — | `138f682` | 219 | 5,861,809 | 5,225,803 | 35,840 | 17,680 | 29:27 | [31-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/31-ironclad) |
| 32 | Silent | `D431SELZ0E2N` | Win | 49 | 60 | — | `138f682` | 303 | 9,446,249 | 8,639,255 | 41,187 | 15,732 | 35:08 | [32-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/32-silent) |
| 33 | Regent | `24ND9DH9CAU3` | Win | 49 | 56 | — | `138f682` | 268 | 7,889,656 | 7,088,188 | 32,444 | 11,578 | 29:16 | [33-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/33-regent) |
| 34 | Necrobinder | `BZXYLF13NV0F` | Win | 49 | 44 | — | `138f682` | 210 | 6,025,337 | 5,419,135 | 28,759 | 12,497 | 24:25 | [34-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/34-necrobinder) |
| 35 | Defect | `SAVGLVKAF5SL` | Win | 49 | 43 | — | `138f682` | 252 | 7,022,775 | 6,200,326 | 39,123 | 16,917 | 32:17 | [35-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/35-defect) |
| 36 | Fool | `154RBL9GRY69` | Win | 49 | 48 | — | `138f682` | 301 | 9,386,913 | 8,510,321 | 43,181 | 18,712 | 36:39 | [36-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/36-fool) |
| 37 | Ironclad | `TH1DC4HL439T` | Win | 49 | 98 | — | `138f682` | 236 | 6,260,270 | 5,548,097 | 29,529 | 10,050 | 24:47 | [37-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/37-ironclad) |
| 38 | Silent | `LHCVX1RNXAU1` | Loss | 49 | 0 | `ENCOUNTER.TEST_SUBJECT_BOSS` | `138f682` | 319 | 9,100,753 | 8,258,877 | 43,941 | 16,887 | 37:56 | [38-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/38-silent) |
| 39 | Regent | `Q499KQRAXNBX` | Win | 49 | 59 | — | `138f682` | 292 | 9,284,732 | 8,464,729 | 40,067 | 15,676 | 34:05 | [39-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/39-regent) |
| 40 | Necrobinder | `FW033GPAHBCX` | Loss | 33 | 0 | `ENCOUNTER.KNOWLEDGE_DEMON_BOSS` | `138f682` | 159 | 4,542,780 | 4,098,633 | 26,981 | 12,876 | 21:08 | [40-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/40-necrobinder) |
| 41 | Defect | `22SP3K1867H1` | Win | 49 | 13 | — | `138f682` | 262 | 8,701,327 | 7,981,864 | 35,470 | 14,644 | 30:52 | [41-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/41-defect) |
| 42 | Fool | `ADHFPHW98J39` | Loss | 49 | 0 | `ENCOUNTER.QUEEN_BOSS` | `138f682` | 247 | 7,299,267 | 6,578,570 | 37,173 | 16,023 | 30:33 | [42-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides/42-fool) |

### Technical notes

- **Zero-change continuity across three sub-batches.** All 42 runs used the exact same core commit (`138f682`), [`sts2-short-guides`](https://github.com/langwhat/sts2-short-guides) revision (`09dd2da`), model (`gpt-6.3-astra`, `high`), and game build (`v0.115.0` / `5b7e59a8`). No code, prompt, or guide edits occurred between Runs 01 and 42, and no completed run was skipped, retried, or excluded.
- **Sub-batch 3 streak accounting and manual early stop of Run 43.** Sub-batch 3 ran 6 concurrent headless rotation workers configured to stop launching new runs on the first defeat while letting active runs finish. Run 40 (`40-necrobinder`, Floor 33) finished earlier in wall-clock time and halted new launches; Run 38 (`38-silent`, Floor 49) then finished as a defeat, setting the strict launch-order streak break at Run 38 (37 consecutive wins across Runs 01–37; 7 consecutive wins within Sub-batch 3 alone). A 13th Sub-batch 3 run (`013-ironclad-a10`, Act 1 Floor 13) had already started after Run 37 completed and was manually terminated at user request to close Sub-batch 3 cleanly at two balanced 6-character rounds (12 runs); it produced no `.run` history and is not included in the 42 completed runs.
- **Headless timing vs GUI timing.** Because these runs used `--presentation instant` in isolated headless mode, elapsed run times (~29m median) reflect model deliberation without GUI animation pacing (earlier Windows GUI livestream batches averaged ~50m).

### Evidence

- All 42 original SQLite journals (schema 22), native `.run` histories, and `eval-source.json` provenance files are public. As in the earlier short-guides batch, the journals contain the short-guide text injected during play. [Public run records](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides)
- To inspect a journal, use Harness revision `138f682` or later and run `uv run sts2 journal --archive <run>/archive.sqlite`.

## Six-character rotation, Ascension 10, 36 consecutive runs (2026-11-26 to 2026-11-27)

**21 wins, 15 losses: 58.3%.** Best streak: **9 consecutive wins** (Runs 25–33, spanning all six characters plus three more wins). Every run played from start to the game's own victory or defeat without save/load, external strategy guides, or viewer input.

With 36 runs, the Wilson 95% confidence interval for the win rate is **42%–73%**.

### By character

| Character | Wins | Losses | Win rate |
| --- | ---: | ---: | ---: |
| Defect | 5 | 1 | 83.3% |
| Silent | 4 | 2 | 66.7% |
| Regent | 4 | 2 | 66.7% |
| Necrobinder | 4 | 2 | 66.7% |
| Ironclad | 3 | 3 | 50.0% |
| Fool | 1 | 5 | 16.7% |

### Setup

| Item | Value |
| --- | --- |
| Game | Slay the Spire 2 v0.114.0 (`a7b9a9c0`, Windows, Standard mode) |
| Characters and difficulty | Fixed 6-character rotation (`IRONCLAD`, `SILENT`, `REGENT`, `NECROBINDER`, `DEFECT`, `FOOL`), 6 rounds = 36 runs, Ascension 10 |
| Core | [`44cd9b1`](https://github.com/langwhat/slay-the-spire-2-harness/commit/44cd9b1a68bdff175c92a7ca643fc3538e4b1957) for Runs 12–36 (25 runs: 13W–12L); Runs 01–11 (11 runs: 8W–3L) ran across earlier ancestors on the same branch during live deployment updates (`16f4447`, `3291601`, `52f2244`, `df68e80`, `4302239`, `80312b7`) |
| Mod | `sts2agent` built from the matching core revision |
| External knowledge | None (`entry_documents_enabled=false`) |
| Model | `gpt-6.2-astra`, Responses protocol, reasoning effort `xhigh`, context window 300,000 |
| Mode | Minimal mode (`STS2_MINIMAL=true`), built-in driver, no viewer input (0 viewer messages delivered) |
| Launch | Live Windows GUI session with automated run cycling on a veteran fully-unlocked profile (66 epochs; no new epochs unlocked during the batch) |

### Usage and timing summary

- **Totals across 36 runs:** 29.95 hours of in-game run time, 217,695,094 input tokens (187,244,672 cached, **86.0%** overall cache hit rate), 1,494,302 output tokens (including 755,483 reasoning tokens).
- **All 36 runs (median):** 50.0 minutes, 6.16M input tokens (5.26M cached), 43.1K output tokens.
- **21 winning runs (median):** 56.3 minutes, 7.17M input tokens (6.15M cached), 45.3K output tokens.

### Per-run results

Runs are listed in chronological order. Token totals sum provider-reported usage across all model attempts recorded in each run's SQLite archive (cached input is included in input tokens; reasoning is included in output tokens). Final floor, final HP, defeating encounter, and elapsed time come from each run's native `saves/history/*.run` file and were cross-checked against the core archive.

| # | Character | Seed | Result | Floor | HP | Defeated by | Core | Requests | Input tokens | Cached input | Output tokens | Reasoning | Elapsed | Files |
| --- | --- | --- | --- | ---: | ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 01 | Ironclad | `CSWSC29RD8F6` | Loss | 33 | 0 | `ENCOUNTER.THE_INSATIABLE_BOSS` | `16f4447` | 138 | 2,287,949 | 1,875,712 | 24,601 | 13,081 | 39:44 | [`01-ironclad/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/01-ironclad) |
| 02 | Silent | `G7PXZV3VGUC0` | Win | 49 | 6 | — | `16f4447` | 238 | 6,092,401 | 5,200,896 | 34,396 | 14,916 | 56:18 | [`02-silent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/02-silent) |
| 03 | Regent | `021C3Z3A1880` | Win | 49 | 28 | — | `3291601` | 276 | 7,479,777 | 6,314,240 | 52,490 | 28,159 | 72:10 | [`03-regent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/03-regent) |
| 04 | Necrobinder | `GGMSN6P0G6W1` | Win | 49 | 9 | — | `52f2244` | 296 | 8,263,786 | 7,199,616 | 50,339 | 25,743 | 60:41 | [`04-necrobinder/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/04-necrobinder) |
| 05 | Defect | `6RYMUBWKVY6F` | Win | 49 | 73 | — | `52f2244` | 300 | 7,420,656 | 6,358,272 | 45,291 | 21,328 | 59:27 | [`05-defect/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/05-defect) |
| 06 | Fool | `M17QSY8K2SDX` | Loss | 48 | 0 | `ENCOUNTER.TEST_SUBJECT_BOSS` | `52f2244` | 185 | 4,062,189 | 3,324,288 | 38,116 | 22,025 | 54:46 | [`06-fool/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/06-fool) |
| 07 | Ironclad | `6AJXKED2SGB1` | Win | 49 | 16 | — | `df68e80` | 299 | 8,049,265 | 7,091,456 | 50,060 | 26,089 | 66:06 | [`07-ironclad/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/07-ironclad) |
| 08 | Silent | `NXZJDJWVP5QE` | Loss | 48 | 0 | `ENCOUNTER.TEST_SUBJECT_BOSS` | `4302239` | 218 | 4,213,654 | 3,497,472 | 33,150 | 14,888 | 49:57 | [`08-silent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/08-silent) |
| 09 | Regent | `HS2JULYVMEG1` | Win | 49 | 57 | — | `4302239` | 260 | 6,353,439 | 5,287,296 | 40,722 | 19,473 | 49:16 | [`09-regent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/09-regent) |
| 10 | Necrobinder | `QN3PMXA654MP` | Win | 49 | 82 | — | `4302239` | 301 | 7,751,666 | 6,702,848 | 49,445 | 24,462 | 61:19 | [`10-necrobinder/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/10-necrobinder) |
| 11 | Defect | `YG8A4U2Q4NNS` | Win | 49 | 29 | — | `80312b7` | 262 | 7,522,241 | 6,594,432 | 37,522 | 17,111 | 45:20 | [`11-defect/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/11-defect) |
| 12 | Fool | `DQPRV7NG001J` | Loss | 49 | 0 | `ENCOUNTER.AEONGLASS_BOSS` | `44cd9b1` | 218 | 6,121,705 | 5,268,992 | 41,166 | 22,553 | 42:01 | [`12-fool/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/12-fool) |
| 13 | Ironclad | `R7X5E4YC3THJ` | Loss | 49 | 0 | `ENCOUNTER.QUEEN_BOSS` | `44cd9b1` | 250 | 5,614,145 | 4,885,760 | 36,875 | 17,424 | 39:42 | [`13-ironclad/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/13-ironclad) |
| 14 | Silent | `LZY086GL2EY8` | Loss | 49 | 0 | `ENCOUNTER.AEONGLASS_BOSS` | `44cd9b1` | 266 | 5,735,320 | 4,908,288 | 45,145 | 22,806 | 47:28 | [`14-silent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/14-silent) |
| 15 | Regent | `LBAJVWWL7RMR` | Loss | 49 | 0 | `ENCOUNTER.TEST_SUBJECT_BOSS` | `44cd9b1` | 245 | 5,906,045 | 5,128,960 | 44,774 | 25,055 | 41:00 | [`15-regent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/15-regent) |
| 16 | Necrobinder | `0XWS2DXRE9PA` | Loss | 27 | 0 | `ENCOUNTER.INFESTED_PRISMS_ELITE` | `44cd9b1` | 128 | 2,476,530 | 2,063,616 | 23,694 | 12,920 | 21:57 | [`16-necrobinder/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/16-necrobinder) |
| 17 | Defect | `0XPJ29PP8VZW` | Loss | 49 | 0 | `ENCOUNTER.AEONGLASS_BOSS` | `44cd9b1` | 302 | 7,964,586 | 7,114,880 | 46,700 | 23,371 | 48:08 | [`17-defect/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/17-defect) |
| 18 | Fool | `DMRBC6B42UUH` | Loss | 48 | 0 | `ENCOUNTER.TEST_SUBJECT_BOSS` | `44cd9b1` | 213 | 4,901,333 | 4,167,296 | 43,450 | 24,907 | 39:23 | [`18-fool/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/18-fool) |
| 19 | Ironclad | `6UKXMSG3B59U` | Loss | 49 | 0 | `ENCOUNTER.AEONGLASS_BOSS` | `44cd9b1` | 290 | 6,522,452 | 5,691,136 | 44,603 | 21,185 | 44:15 | [`19-ironclad/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/19-ironclad) |
| 20 | Silent | `6C38MZWE5Q3A` | Win | 49 | 36 | — | `44cd9b1` | 354 | 9,077,228 | 8,069,888 | 49,511 | 21,242 | 52:06 | [`20-silent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/20-silent) |
| 21 | Regent | `L8ACM2N3EGYE` | Loss | 48 | 0 | `ENCOUNTER.TEST_SUBJECT_BOSS` | `44cd9b1` | 294 | 7,574,300 | 6,627,584 | 49,241 | 26,158 | 50:08 | [`21-regent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/21-regent) |
| 22 | Necrobinder | `1RJRMNDYPPYD` | Win | 49 | 20 | — | `44cd9b1` | 247 | 5,296,374 | 4,448,768 | 49,190 | 27,583 | 48:01 | [`22-necrobinder/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/22-necrobinder) |
| 23 | Defect | `99BRCD6NC1ZY` | Win | 49 | 47 | — | `44cd9b1` | 269 | 6,200,726 | 5,263,488 | 34,856 | 14,394 | 44:23 | [`23-defect/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/23-defect) |
| 24 | Fool | `84QFWS3C2JZ7` | Loss | 17 | 0 | `ENCOUNTER.VANTOM_BOSS` | `44cd9b1` | 80 | 1,350,497 | 1,145,984 | 12,492 | 5,921 | 15:15 | [`24-fool/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/24-fool) |
| 25 | Ironclad | `MSK69DD6QTMU` | Win | 49 | 16 | — | `44cd9b1` | 234 | 5,468,247 | 4,761,088 | 39,701 | 21,404 | 47:13 | [`25-ironclad/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/25-ironclad) |
| 26 | Silent | `DREWDRD62GFQ` | Win | 49 | 1 | — | `44cd9b1` | 307 | 7,881,361 | 6,788,992 | 60,477 | 33,624 | 67:48 | [`26-silent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/26-silent) |
| 27 | Regent | `0XENTSUP0PF4` | Win | 49 | 21 | — | `44cd9b1` | 310 | 7,168,646 | 6,148,096 | 48,956 | 22,822 | 56:18 | [`27-regent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/27-regent) |
| 28 | Necrobinder | `UU1T5RCMHDHN` | Win | 49 | 6 | — | `44cd9b1` | 259 | 5,758,376 | 4,832,256 | 48,386 | 26,740 | 56:22 | [`28-necrobinder/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/28-necrobinder) |
| 29 | Defect | `FN5TECMQG55D` | Win | 49 | 28 | — | `44cd9b1` | 323 | 7,358,598 | 6,341,888 | 43,619 | 18,719 | 68:47 | [`29-defect/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/29-defect) |
| 30 | Fool | `RMHUDHW9035F` | Win | 49 | 14 | — | `44cd9b1` | 222 | 5,205,180 | 4,384,128 | 41,582 | 23,068 | 55:19 | [`30-fool/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/30-fool) |
| 31 | Ironclad | `VNGYNPV5CHT6` | Win | 49 | 30 | — | `44cd9b1` | 244 | 5,945,449 | 5,100,544 | 38,984 | 19,038 | 52:16 | [`31-ironclad/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/31-ironclad) |
| 32 | Silent | `73WL95FHY5F4` | Win | 49 | 45 | — | `44cd9b1` | 320 | 8,864,070 | 7,833,728 | 46,650 | 21,274 | 62:06 | [`32-silent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/32-silent) |
| 33 | Regent | `0NZWMJMEWM3Q` | Win | 49 | 49 | — | `44cd9b1` | 262 | 6,193,740 | 5,256,704 | 42,682 | 20,101 | 52:30 | [`33-regent/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/33-regent) |
| 34 | Necrobinder | `5QZ98LW8H2XJ` | Loss | 33 | 0 | `ENCOUNTER.KAISER_CRAB_BOSS` | `44cd9b1` | 152 | 2,957,773 | 2,471,168 | 27,005 | 14,978 | 30:59 | [`34-necrobinder/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/34-necrobinder) |
| 35 | Defect | `027AG9NV7MMH` | Win | 49 | 51 | — | `44cd9b1` | 257 | 6,384,667 | 5,511,680 | 41,801 | 21,843 | 53:20 | [`35-defect/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/35-defect) |
| 36 | Fool | `1K3J6638M3N6` | Loss | 49 | 0 | `ENCOUNTER.QUEEN_BOSS` | `44cd9b1` | 206 | 4,270,723 | 3,583,232 | 36,630 | 19,078 | 45:07 | [`36-fool/`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10/36-fool) |

### Technical notes

- **Consecutive accounting.** All 36 consecutive rotation runs from start to stop are included; no run was skipped, retried, or excluded.
- **Core revision updates (Runs 01–11).** During the first 11 runs of the live stream, six intermediate merges on the rollover branch were deployed between runs (`16f4447`, `3291601`, `52f2244`, `df68e80`, `4302239`, `80312b7`) before settling on `44cd9b1` for Runs 12–36 (13 wins, 12 losses across those 25 fixed-revision runs).
- **Run 06 (`06-fool`, seed `M17QSY8K2SDX`).** The backend reconnected once mid-run at `node-39` (`cf44acc2a51d4b7e8e6201bfb48cac3b:run-1`), splitting the recording across two SQLite archives (`part1-archive.sqlite` with 131 requests and `part2-archive.sqlite` with 54 requests). The game itself was neither restarted nor reloaded; table totals sum both parts.
- **Profile and recording scope.** Runs executed sequentially on a veteran fully-unlocked Windows profile rather than fresh per-run headless templates, and no local video recording was captured. All 36 runs have both complete core SQLite archives and native `.run` history files.

### Evidence

- **Run records.** Complete SQLite archives, `eval-source.json` provenance files, and native `.run` histories are published in [`sts2-harness-runs/2026-11-26-rotation-a10`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-26-rotation-a10).
- **Inspecting an archive.** Run `uv run sts2 journal --archive <run>/archive.sqlite` (or `part1-archive.sqlite` / `part2-archive.sqlite` for Run 06) using core revision `44cd9b1` or later (archive schema 22).

## Six-character rotation, Ascension 10, 36 follow-up runs (2026-11-29 to 2026-11-30)

**25 wins, 11 losses (69.4%).** The best streak was **7 consecutive wins** (Runs 09–15). The Wilson 95% interval for this batch is **53%–82%**.

We conducted a targeted retrospective of the first rotation, then added private strategy guides to address the findings before running this follow-up rotation.

### By character

| Character | Wins | Losses | Win rate |
| --- | ---: | ---: | ---: |
| Defect | 6 | 0 | 100.0% |
| Ironclad | 5 | 1 | 83.3% |
| Silent | 4 | 2 | 66.7% |
| Regent | 4 | 2 | 66.7% |
| Necrobinder | 4 | 2 | 66.7% |
| Fool | 2 | 4 | 33.3% |

### Setup

| Item | Value |
| --- | --- |
| Game | Slay the Spire 2 v0.114.0 (`a7b9a9c0`, Windows, Standard mode) |
| Characters and difficulty | Fixed 6-character rotation (`IRONCLAD`, `SILENT`, `REGENT`, `NECROBINDER`, `DEFECT`, `FOOL`), 6 rounds = 36 runs, Ascension 10 |
| Core | [`3e4b2f0`](https://github.com/langwhat/slay-the-spire-2-harness/commit/3e4b2f074ba953b7cdf7f8a2e2b07bcb6e92c33d) for all 36 runs |
| External knowledge | Private short guides at revision `a1bc053` (`entry_documents_enabled=true`) |
| Model | `gpt-6.2-astra`, Responses protocol, reasoning effort `xhigh` |
| Mode | Minimal mode (`STS2_MINIMAL=true`), built-in driver |
| Launch | Live Windows GUI session with automated run cycling |

### Usage and timing summary

- **Totals across 36 runs** were 29.40 hours of in-game time, 240,954,245 input tokens (213,750,016 cached, **88.7%** overall cache hit rate), and 1,465,040 output tokens (including 679,833 reasoning tokens).
- **All 36 runs** had medians of **49.3 minutes**, 6.68M input tokens (5.96M cached), and 41.6K output tokens.
- **The 25 winning runs** had medians of **50.2 minutes**, 6.79M input tokens (6.02M cached), and 42.9K output tokens.

### Per-run results

Runs are listed in chronological order. Token totals sum provider-reported usage across the recorded model attempts. Cached input is included in input tokens, and reasoning is included in output tokens. Encounter, final floor, final HP, and elapsed time come from the native `.run` history. Each history was matched to the live result and the journal for the same game instance and run.

| # | Character | Seed | Result | Floor | HP | Defeated by | Core | Requests | Input tokens | Cached input | Output tokens | Reasoning | Elapsed | Files |
| --- | --- | --- | --- | ---: | ---: | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 01 | Ironclad | `LPYF5F8HFA7B` | Win | 49 | 41 | — | `3e4b2f0` | 301 | 7,129,232 | 6,349,184 | 39,949 | 15,902 | 48:11 | [01-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/01-ironclad) |
| 02 | Silent | `SUHKHDR5DSDW` | Loss | 49 | 0 | `ENCOUNTER.QUEEN_BOSS` | `3e4b2f0` | 383 | 10,460,150 | 9,469,312 | 56,616 | 23,241 | 68:49 | [02-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/02-silent) |
| 03 | Regent | `TWJ0W7RVTJ7Y` | Win | 49 | 78 | — | `3e4b2f0` | 269 | 6,728,952 | 5,979,776 | 41,662 | 20,271 | 46:55 | [03-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/03-regent) |
| 04 | Necrobinder | `EQ1Q8BV00HE9` | Win | 49 | 54 | — | `3e4b2f0` | 217 | 6,517,490 | 5,842,176 | 36,615 | 17,606 | 47:15 | [04-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/04-necrobinder) |
| 05 | Defect | `0C74TH34EARZ` | Win | 49 | 39 | — | `3e4b2f0` | 348 | 8,949,036 | 8,048,896 | 45,046 | 17,681 | 58:04 | [05-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/05-defect) |
| 06 | Fool | `NSF8C5UM2GTN` | Loss | 49 | 0 | `ENCOUNTER.TEST_SUBJECT_BOSS` | `3e4b2f0` | 262 | 6,365,345 | 5,511,168 | 41,514 | 18,471 | 51:13 | [06-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/06-fool) |
| 07 | Ironclad | `9QY3SSY2K0XJ` | Win | 49 | 17 | — | `3e4b2f0` | 322 | 8,378,678 | 7,531,648 | 54,175 | 28,954 | 61:57 | [07-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/07-ironclad) |
| 08 | Silent | `DJLZ4X0W6FBA` | Loss | 48 | 0 | `ENCOUNTER.TEST_SUBJECT_BOSS` | `3e4b2f0` | 275 | 6,657,543 | 5,920,384 | 41,876 | 18,388 | 53:34 | [08-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/08-silent) |
| 09 | Regent | `14S3LGY2PNHZ` | Win | 49 | 11 | — | `3e4b2f0` | 347 | 8,417,174 | 7,489,152 | 53,568 | 26,001 | 69:20 | [09-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/09-regent) |
| 10 | Necrobinder | `5M4DPZP4M9SP` | Win | 49 | 15 | — | `3e4b2f0` | 180 | 4,245,240 | 3,685,248 | 33,829 | 18,048 | 40:41 | [10-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/10-necrobinder) |
| 11 | Defect | `UXE1379EZS36` | Win | 49 | 68 | — | `3e4b2f0` | 324 | 7,625,001 | 6,742,400 | 44,826 | 20,116 | 57:14 | [11-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/11-defect) |
| 12 | Fool | `H7Q1AYHQGQ1Y` | Win | 49 | 32 | — | `3e4b2f0` | 244 | 6,421,702 | 5,603,712 | 38,206 | 17,247 | 45:40 | [12-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/12-fool) |
| 13 | Ironclad | `QK6HUFDA9C8M` | Win | 49 | 74 | — | `3e4b2f0` | 305 | 7,280,907 | 6,465,280 | 42,859 | 18,725 | 47:08 | [13-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/13-ironclad) |
| 14 | Silent | `PJNU8YZ8NLCZ` | Win | 49 | 33 | — | `3e4b2f0` | 306 | 7,177,495 | 6,347,776 | 46,127 | 20,406 | 50:12 | [14-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/14-silent) |
| 15 | Regent | `DLZ0T7J3EWPB` | Win | 49 | 10 | — | `3e4b2f0` | 274 | 6,716,292 | 5,930,880 | 44,071 | 21,481 | 42:58 | [15-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/15-regent) |
| 16 | Necrobinder | `93MGKV365BY5` | Loss | 49 | 0 | `ENCOUNTER.QUEEN_BOSS` | `3e4b2f0` | 315 | 9,572,580 | 8,614,784 | 49,314 | 23,655 | 49:18 | [16-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/16-necrobinder) |
| 17 | Defect | `U1P6LH1T0TRA` | Win | 49 | 43 | — | `3e4b2f0` | 321 | 7,287,037 | 6,440,064 | 48,983 | 23,235 | 50:17 | [17-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/17-defect) |
| 18 | Fool | `74VA2Q1A4GMJ` | Loss | 48 | 0 | `ENCOUNTER.QUEEN_BOSS` | `3e4b2f0` | 219 | 6,633,875 | 5,987,584 | 33,455 | 15,375 | 34:37 | [18-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/18-fool) |
| 19 | Ironclad | `BG870J51K7VH` | Win | 49 | 72 | — | `3e4b2f0` | 249 | 5,996,417 | 5,341,952 | 36,210 | 15,371 | 36:57 | [19-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/19-ironclad) |
| 20 | Silent | `BBRFD3BCZ16B` | Win | 49 | 31 | — | `3e4b2f0` | 269 | 6,628,573 | 5,852,160 | 43,690 | 19,319 | 42:56 | [20-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/20-silent) |
| 21 | Regent | `W2FJFYD4SH6M` | Win | 49 | 18 | — | `3e4b2f0` | 265 | 6,787,275 | 6,017,536 | 44,444 | 22,617 | 41:46 | [21-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/21-regent) |
| 22 | Necrobinder | `R45WNQ3PR0GD` | Win | 49 | 20 | — | `3e4b2f0` | 247 | 6,693,848 | 6,007,168 | 38,026 | 17,889 | 38:10 | [22-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/22-necrobinder) |
| 23 | Defect | `QVCUQSVQ9JR4` | Win | 49 | 35 | — | `3e4b2f0` | 306 | 8,124,933 | 7,301,888 | 38,827 | 14,527 | 45:45 | [23-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/23-defect) |
| 24 | Fool | `9C0ZKDGM680X` | Loss | 17 | 0 | `ENCOUNTER.VANTOM_BOSS` | `3e4b2f0` | 66 | 1,413,488 | 1,243,264 | 10,379 | 4,540 | 11:21 | [24-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/24-fool) |
| 25 | Ironclad | `BZX2SKFPLB8X` | Loss | 33 | 0 | `ENCOUNTER.KAISER_CRAB_BOSS` | `3e4b2f0` | 187 | 3,964,323 | 3,493,632 | 27,075 | 11,483 | 31:34 | [25-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/25-ironclad) |
| 26 | Silent | `BQFAAALQ6CEG` | Win | 49 | 57 | — | `3e4b2f0` | 390 | 11,930,741 | 10,867,456 | 54,743 | 23,633 | 61:24 | [26-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/26-silent) |
| 27 | Regent | `CWJMFUGN2RH3` | Loss | 33 | 0 | `ENCOUNTER.KAISER_CRAB_BOSS` | `3e4b2f0` | 168 | 3,793,684 | 3,264,000 | 33,207 | 18,797 | 40:14 | [27-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/27-regent) |
| 28 | Necrobinder | `CJLWNMM5K483` | Loss | 7 | 0 | `ENCOUNTER.BYRDONIS_ELITE` | `3e4b2f0` | 28 | 404,768 | 312,064 | 5,423 | 3,038 | 6:22 | [28-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/28-necrobinder) |
| 29 | Defect | `UDBW54VTX85N` | Win | 49 | 13 | — | `3e4b2f0` | 258 | 6,583,327 | 5,773,568 | 38,618 | 18,181 | 50:15 | [29-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/29-defect) |
| 30 | Fool | `Y9T4JM2NB1KE` | Loss | 49 | 0 | `ENCOUNTER.TEST_SUBJECT_BOSS` | `3e4b2f0` | 245 | 6,013,476 | 5,227,904 | 43,705 | 20,818 | 49:12 | [30-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/30-fool) |
| 31 | Ironclad | `C92C26BDW3ZR` | Win | 49 | 34 | — | `3e4b2f0` | 312 | 7,682,534 | 6,694,528 | 49,393 | 23,392 | 57:56 | [31-ironclad/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/31-ironclad) |
| 32 | Silent | `RQBYCKU3XNH3` | Win | 49 | 31 | — | `3e4b2f0` | 250 | 6,010,117 | 5,253,504 | 36,875 | 16,764 | 64:02 | [32-silent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/32-silent) |
| 33 | Regent | `C2HEFUV2C892` | Loss | 49 | 0 | `ENCOUNTER.AEONGLASS_BOSS` | `3e4b2f0` | 216 | 5,761,914 | 5,067,904 | 40,690 | 21,869 | 74:16 | [33-regent/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/33-regent) |
| 34 | Necrobinder | `DQB6U77M7QD1` | Win | 49 | 37 | — | `3e4b2f0` | 241 | 5,714,174 | 4,969,728 | 35,810 | 15,957 | 58:50 | [34-necrobinder/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/34-necrobinder) |
| 35 | Defect | `M7PAH223HHF6` | Win | 49 | 9 | — | `3e4b2f0` | 327 | 8,854,514 | 7,904,256 | 56,084 | 28,226 | 78:33 | [35-defect/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/35-defect) |
| 36 | Fool | `1MNZV5BE09XV` | Win | 49 | 21 | — | `3e4b2f0` | 237 | 6,032,410 | 5,198,080 | 39,150 | 18,609 | 50:59 | [36-fool/](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides/36-fool) |

### Evidence

- All 36 original SQLite journals (schema 22), native `.run` histories, and `eval-source.json` provenance files are public. The journals contain the short-guide text used in play. [Public run records](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-11-29-rotation-a10-short-guides)
- To inspect a journal, use Harness revision `3e4b2f0` and run `uv run sts2 journal --archive <run>/archive.sqlite`.
