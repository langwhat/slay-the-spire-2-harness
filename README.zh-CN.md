# STS2 Harness

[English](README.md)

**面向《杀戮尖塔 2》的原生 AI 对局引擎与评测框架** —— 不靠截图/OCR，不依赖外挂攻略库，不做任何 S/L。接入主流大模型 API，点击游戏内头像即可看 AI 自己规划路线、构筑牌组、完整打完标准模式各进阶与恐惧模式对局，也能在决策间隙一键暂停接管、实时给 AI 发建议互动，或离线复盘每一手决策。

## 为什么不一样

- **直读游戏状态与机制，不在黑箱描述里盲打。** `sts2agent` Mod 直接从运行中的游戏读取公开状态和真实机制（敌人招式规律、Boss/精英阵容、事件选项、单卡实时伤害/升级预览与问号房概率），让模型清楚掌握局内规则而不是靠截图猜测或反复踩坑，无需外挂攻略库即可应对新版本与全角色。
- **严格公平：和人类玩家站在同一条信息起跑线上。** 抽牌堆、弃牌堆、消耗堆全部按引用排序不偷看顺序，隐藏或未知敌人意图统一脱敏为 `unknown`，不读取不可见能力、不推进游戏 RNG、无任何存档/读档（No Save/Load）；开发者调试端点在普通游玩下物理关闭。
- **专为“围观打牌 + 实时互动”打磨的游戏内原生体验。** 顶部角色头像直接变为一键 Start/Pause 开关，随时交出或收回控制权；AI 规划路线时会用游戏原生羽毛笔在地图上逐笔绘制并自动居中跟随；选牌思考时原生展开待选牌面，卡组选牌自动滚进视野高亮；画面左上角实时浮动游戏当前语言的简短决策理由，遇商店或全屏选牌自动避让不遮挡。还可以开启本机 HTTP 输入队列（`STS2_USER_INPUT=true`），对局途中随时发送意见或弹幕，让 AI 在后续决策里阅读并互动。
- **高缓存、无黑盒的三角色架构。** 零第三方 Agent 框架，基于 OpenAI / Anthropic 官方 SDK 自研调度（支持 Responses、Chat Completions、Messages 三协议并原样保留推理/Thinking 续传）。按生命周期拆分为 **Run**（单幕宏观）、**Deck**（多组卡牌奖励联合规划与重随 + 牌库循环统计）和 **Combat**（单场战斗批量出牌与预判选择）；无分支机械操作（含遗物防呆）零模型调用自动推进，配合 Append-Only 上下文与零额外调用的确定性容量压缩，长局前缀缓存命中率可达 **86%**。
- **从开箱挂机到科研评测全链路可扩展。** 配好 API 即可用默认精简模式开玩；也可自写 Markdown 攻略增强局内表现，把后端切成本机工具 API 接给 Claude Code / Codex 等外部 Agent，替换任意角色为固定代码策略，或基于单局 SQLite 全量归档做离线回放、变体对照与断点接管评测。

## 实测成绩

### 最新成绩：全六角色进阶 10，42 局挂载 [`sts2-short-guides`](https://github.com/langwhat/sts2-short-guides) 短指南扩展（`v0.115.0`）

**全六角色，标准模式进阶 10，共 42 局随机种子（每角色 7 局），39 胜 3 负（92.9%，Wilson 95% 置信区间 81.0%–97.5%），最高连续 37 连胜。**

全部 42 局无 S/L、无人工干预，在完全固定的 Core 版本、[`sts2-short-guides`](https://github.com/langwhat/sts2-short-guides) 短指南扩展版本、模型与 `v0.115.0` 游戏构建下，通过三段零改动连续 headless 子批次打完（批 1：愚者/亡灵各 5 局 = 10 胜 0 负；批 2：战士/猎手/储君/故障各 5 局 = 20 胜 0 负；批 3：两轮 6 角色轮换 = 9 胜 3 负，其中前 7 胜将连续不败纪录延续至 37 连胜）。

| 项目 | 配置 |
| --- | --- |
| 游戏 | 《杀戮尖塔 2》`v0.115.0`（`5b7e59a8`，标准模式，进阶 10） |
| 核心与扩展 | Core [`138f682`](https://github.com/langwhat/slay-the-spire-2-harness/commit/138f6821c9b374b165e9f75893e9bd40087a3908) + [`sts2-short-guides`](https://github.com/langwhat/sts2-short-guides)（[`09dd2da`](https://github.com/langwhat/sts2-short-guides/commit/09dd2da012f7c870850bd755c7333bd19ea1f110)） |
| 模型 | `gpt-6.3-astra`，Responses 协议，reasoning effort `high` |
| 模式 | 精简模式（`STS2_MINIMAL=true`，`STS2_SHADOW_AHEAD=false`，headless `--presentation instant`） |

| 角色 | 战绩 | 胜率 |
| --- | --- | ---: |
| 铁甲战士（Ironclad） | 7 胜 0 负 | 100.0% |
| 储君（Regent） | 7 胜 0 负 | 100.0% |
| 故障机器人（Defect） | 7 胜 0 负 | 100.0% |
| 静默猎手（Silent） | 6 胜 1 负 | 85.7% |
| 亡灵契约师（Necrobinder） | 6 胜 1 负 | 85.7% |
| 愚者（Fool） | 6 胜 1 负 | 85.7% |

- 全部 42 局 headless 对局的**耗时与开销中位数**为 **29.4 分钟**、输入 7.98M token（缓存命中 7.23M）、输出 36.0K token，总输入缓存命中率达 **90.4%**（`11,070` 次请求、`2` 次瞬时重试、`0` 失败、`0` 归档断档）。39 局胜局中位数为 **29.3 分钟**、输入 8.07M token（缓存命中 7.37M）、输出 35.8K token。
- **公开记录与核验**包含全部 42 局完整 SQLite 归档、原生 `.run` 战绩、逐局种子、终局层数、击杀遭遇与 token 明细，见 [docs/results.md](docs/results.md) 与 [`sts2-harness-runs/2026-12-15-a10-short-guides`](https://github.com/langwhat/sts2-harness-runs/tree/main/2026-12-15-a10-short-guides)。

### 早期基线：全六角色轮换，进阶 10，72 局直播对局（`v0.114.0`）

**全六角色轮换，进阶 10，共 72 局直播对局（每角色 12 局：前 36 局纯开箱 Core + 后 36 局早期短指南），46 胜 26 负（63.9%），最高 9 连胜**（`gpt-6.2-astra`，Responses 协议，reasoning effort `xhigh`，精简模式）。

| 角色 | 战绩 | 胜率 |
| --- | --- | ---: |
| 故障机器人（Defect） | 11 胜 1 负 | 91.7% |
| 静默猎手（Silent） | 8 胜 4 负 | 66.7% |
| 储君（Regent） | 8 胜 4 负 | 66.7% |
| 亡灵契约师（Necrobinder） | 8 胜 4 负 | 66.7% |
| 铁甲战士（Ironclad） | 8 胜 4 负 | 66.7% |
| 愚者（Fool） | 3 胜 9 负 | 25.0% |

- 全部 72 局 GUI 对局的**耗时与开销中位数**为 **49.6 分钟**、输入 6.52M token（缓存命中 5.73M）、输出 41.8K token（总缓存命中率 87.4%）。逐局明细与归档见 [docs/results.md](docs/results.md)。

## 快速开始（推荐：接入模型 API + 默认精简模式）

### 环境要求

- Python 3.12+ 与 [uv](https://docs.astral.sh/uv/)。
- Steam `public-beta` 分支上的 **《杀戮尖塔 2》v0.115.0**，并安装 [`sts2agent` Mod](mod/README.md)（仓库不含游戏程序集；从源码编译 Mod 需 **.NET 9 SDK**，支持 Windows / macOS / Linux，Windows 可直接运行 `dotnet build mod/src/Sts2Mod/Sts2Mod.csproj -c Release`）。
- 一个支持 **OpenAI Responses**、**Chat Completions** 或 **Anthropic Messages** 协议的模型 API（官方接口或兼容中转均可）。仅使用外部 Agent 驱动时不需要配置模型。
- 普通 GUI 游玩与隔离并发 headless 模式均支持 macOS、Windows 与 Linux。

### 安装与开玩

```sh
uv sync
cp .env.example .env    # PowerShell：Copy-Item .env.example .env
# 在 .env 中填入你的 API 配置（LLM_PROTOCOL / LLM_BASE_URL / LLM_MODEL / LLM_API_KEY），注意保密
uv run sts2 check-config
```

启动装好 Mod 的游戏，选好角色与模式进入对局，然后启动后端：

```console
uv run sts2 start
```

后端连上游戏时默认暂停；**点击游戏顶部栏的角色头像**即可把对局交给模型，再次点击随时收回控制权（保留当前上下文与状态）。后端常驻运行，开新局直接再点头像即可接手。

### 精简模式（默认）vs 完整模式

内置驱动**默认使用精简模式**，在保留核心决策能力的条件下大幅减少等待停顿，更适合日常游玩与观看（上方 `v0.115.0` 42 局短指南实测与 `v0.114.0` 72 局轮换均在精简模式下跑出）。**完整模式**加入了战后复盘与跨节点策略笔记闭环，**可能进一步提升胜率**，但会在战后与切换节点时增加额外模型调用，拖慢单局节奏并影响观战体验：

| 对比项 | 精简模式（默认，`STS2_MINIMAL=true`） | 完整模式（`STS2_MINIMAL=false`） |
| --- | --- | --- |
| 核心玩法、三角色分工、联合选牌与构筑指导 | 完整保留 | 完整保留 |
| 原生机制提取、牌组循环统计、自动推进、攻略自动注入 | 完整保留 | 完整保留 |
| 原生图鉴查询（`run_knowledge` / `combat_knowledge`） | 保留原生图鉴 | 保留，并附带扩展补充文档 |
| 战后复盘、跨战交接与策略笔记（`core`/`plan`/`other`） | 跳过（更快、观感更流畅） | 开启（可能提升胜率，但耗时更长、等待更多） |
| 额外检视与技能工具（`*_inspect` / `*_skill` / `run_notes`） | 关闭 | 开启 |

如需切到完整模式，可在 `.env` 中设 `STS2_MINIMAL=false`，或启动时临时覆盖：

```console
uv run sts2 start --set STS2_MINIMAL=false
```

全部环境变量、多协议 `.env` 模板、认证方式与上下文容量控制见 [docs/configuration.md](docs/configuration.md)；常见问题（版本、代理拦截 `127.0.0.1`、端口占用等）见 [docs/running.md](docs/running.md#troubleshooting)。

## 编写自己的攻略知识增强表现

核心本身不内置任何攻略库，但提供完整的文档扩展机制。你可以把自己的**单卡评价、遗物联动、敌人机制补充、Boss 对策或角色构筑思路**写成 Markdown 文档接入核心：

- **自动按需注入**：进幕时自动匹配当前幕与地图上的 Boss；开战时自动匹配当前牌组、遗物、药水、敌人与能力（**精简模式和完整模式均生效**）；
- **按单局上下文动态裁剪**：可根据进阶等级与运行模式渲染不同建议；
- **可量化验证**：配合离线回放评测直接对比加攻略前后的决策差异。

具体能写哪些内容、局内何时生效以及最小可运行接入代码见 [自定义攻略指南](docs/custom-knowledge.md)，底层接口规范见 [EXTENSIONS.md](EXTENSIONS.md)。

## 更多玩法

- **接入外部 Agent（本机工具 API）。** 无需在后端配置模型 Key，一条命令把游戏暴露为单步同步的本机 HTTP 工具服务（默认端口 `17878`），配合仓库自带低 token 增量 CLI（`sts2_cli.py`）的 [play-sts2](skills/play-sts2/SKILL.md) skill，直接让 Claude Code、Codex 或你自己的 Agent 上手打牌：
  ```console
  uv run sts2 start --set STS2_DRIVER=external
  ```
- **对局实时意见互动（HTTP 输入队列）。** 启用 `STS2_USER_INPUT=true` 后，可通过本机 HTTP 接口（`POST http://127.0.0.1:17879/inputs`）随时向当前决策角色发送你的建议或直播弹幕，按顺序排队注入下一次模型请求（详见 [docs/running.md](docs/running.md#live-user-input)）。
- **自定义策略 / 把核心当库用。** 实现统一的 `DecisionSource` 协议即可把 Run、Deck 或 Combat 任意替换成固定代码策略，同时复用全部执行、结算、暂停与录档能力（见 [docs/library.md](docs/library.md)）。
- **多实例并发 Headless 评测（macOS、Windows、Linux）。** 每个实例拥有独立存档、端口与录档，且自动旁路所有 GUI 视觉节奏以全速跑局：
  ```console
  uv run sts2 headless --game /absolute/Game.app/Contents/MacOS/Game \
    --template /absolute/template.manifest.json --character IRONCLAD --ascension 0
  ```

启动方式、观众输入、外部工具 API 与 headless 细节见 [docs/running.md](docs/running.md)；全部命令见 `uv run sts2 --help`。

## 录档、复盘与离线评测

内置驱动会自动把每局的每一次游戏操作、模型输入输出、Token 缓存统计与材料读取写入 `runs/<run-directory>/archive.sqlite`（外部驱动仅写诊断日志）。确认通关或死亡后，如果压缩能节省空间且还原校验通过，归档会自动保存为 `archive.sqlite.zst`。下面的命令能离线读取两种文件，无需启动游戏或联网。

```sh
uv run sts2 journal --archive runs/<run-directory>/archive.sqlite
```

配合 `sts2_harness_eval`，还可以对历史对局做软件级离线回放、固定决策点基准评测、声明式攻略变体对照以及任意节点接管重跑，详见 [docs/evaluation.md](docs/evaluation.md) 与 [docs/gameplay-retrospectives.md](docs/gameplay-retrospectives.md)。

## 开发与校验

```sh
./scripts/check      # Ruff、严格模式 Pyright、pytest（无需游戏与模型）
./scripts/check-mod  # Mod 离线测试；检测到本机游戏程序集时编译 Release Mod（Windows 可用 dotnet build）
```

## 文档导航

以下文档均为英文。

- [实测成绩](docs/results.md)：`v0.115.0` 42 局实测与 `v0.114.0` 72 局基线的逐局明细、配置、版本记录与归档索引。
- [自定义攻略指南](docs/custom-knowledge.md)：自己写攻略知识提升局内表现的完整指南。
- [架构设计](docs/architecture.md)：核心模块、三角色分工、上下文投影与工具协议。
- [术语表](GLOSSARY.md)：领域术语。
- [配置说明](docs/configuration.md)：API 协议、认证方式与精简/完整模式。
- [运行指南](docs/running.md)：普通启动、观众输入、外部工具 API 与 headless。
- [作为库使用](docs/library.md)：模型客户端、SQLite 录档、会话与自定义角色。
- [离线评测](docs/evaluation.md)：离线回放、接管与固定决策评测。
- [对局复盘](docs/gameplay-retrospectives.md)：如何系统复盘已结束的对局。
- [扩展接口](EXTENSIONS.md)：文档提供者协议与交付语义。
- [每局文档](docs/materials.md)：按单局上下文动态构建文档。
- [Mod 说明](mod/README.md)：C# 游戏 Mod、安装方式与原生模板工具。
- [贡献指南](CONTRIBUTING.md)。

## 免责声明

这是非官方的粉丝项目，与 Mega Crit 无关，也未经其认可。Slay the Spire 是 Mega Crit 的商标。本仓库不含任何游戏代码或资源，你需要自己拥有一份《杀戮尖塔 2》。

## 许可

[MIT](LICENSE)。
