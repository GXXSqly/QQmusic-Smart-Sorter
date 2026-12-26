# 当前项目状态快照（Rolling State）

> 最后更新于 2026-12-26。改进前基线为 `67e2b11`，本地已有 `v0.1.0` 标签。远端发布状态未核实，本轮所有改进均保留在本地未推送。
> **维护规则**：每次新会话完成重要改动或准备切换新会话时，必须更新本文件。

---

## 最新进展 · 第二轮独立审查返修（2026-12-26）

基于 `17a2532` 完成 10 项返修，决策见 ADR-032。以下结果来自本地离线验证。

- 3 项高风险。保存设置使用文件锁和版本校验，拒绝其他实例的过期修改。共享歌词授权按请求复核，覆盖原生限速等待、CLI 重试和补全。Web、CLI 与协议工具复核会话和凭证，切号或退出后的迟到刷新与扫码结果失效。
- 5 项中风险。巡检和加载避免覆盖更新的歌单，指纹命中仍比较内存曲序。SQLite v5 防止五列旧版更新沿用过期类型。同 ID 异类型分开抓取与分析。CLI 认证错误统一脱敏。核验弹窗显示歌单与差异邻曲，过期响应及确认失效。
- 2 项低风险。Gemini 同步与异步客户端均释放。草稿使用已验证提交，并检查已有轻量或附注标签的最终指向。
- 兼容提醒。未绑定的旧兼容服务密钥需在网页设置中重新保存，或在同一来源配置 `QMSS_OPENAI_KEY_ENDPOINT`。共享歌词授权关闭后需在设置页显式开启。同号异类不复用有歧义的单 ID 缓存，再次冷载可能重新分析。
- `scripts/check_all.py` 全绿，317 项 pytest、Ruff、11 个 JS 模块语法、核验弹窗竞态、版本、锁文件及隐私审计均通过。离线沙盒 1366×854 验证关闭歌词并重开设置、切换歌单、只读巡检，控制台无错误。
- 下一步重新集成并独立复核，重点验证并发保存及跨进程授权、账号切换、v4→v5 升级与旧版回退、同号异类和核验弹窗。当前提交的 Windows 与 macOS 冻结包、真机、外部 AI 和远端发布尚未验证。保留此前暂缓项，未推送。

## 1. 已完成里程碑

- [x] **Phase 0（协议验真与安全基线）**：项目骨架、GPL-3.0 合规声明、微信/QQ/App 扫码登录 + Windows 钥匙串分片加密存储、隔离测试歌单端到端验证 `SeqSonglist` 原地重排通过并安全清理。
- [x] **Phase 1（MVP 核心排序闭环）**：SQLite 跨歌单永久缓存、三合一 Provider（`gemini-4-neon` + `gemini-embedding-2` / OpenAI 兼容 / `native_only`）、四路融合相似度矩阵、7 种确定性排序模式、自动快照与 `undo` 一键回滚、CLI 全套命令。
- [x] **Phase 2（多歌单维护与本地 Web Studio）**：全模式锁位、`qmss compare`、`qmss diff`、算法均衡与防扎堆优化、暖燕麦编辑室风本地 Web UI（`127.0.0.1:8799`）、8 类精细版本识别、真实专辑封面、已缓存曲库视图、设备持久化 + $O(1)$ 增量算法提速 + 时间戳指纹秒筛。
- [x] **Phase 2.5（日常顺手度三件套 + 品牌视觉）**：曲目直接鼠标拖拽微调 + 实时重算、只读「歌单体检」弹窗（重复/同名多版本/非原唱/风格离群）、Windows 双击一键启动器（`启动歌单整理.bat`）与定稿水晶磁带图标（`assets/app_icon.*`）。
- [x] **Phase 2.6（阶段 A：止血修 Bug + Git 与工程基线加固）**：
  - 完成 `git init` 与隐私扫描，建立干净的本地 Git 提交历史（`.env`、`data/`、`snapshots/`、`docs/LOCAL_CONTEXT.md` 严格隔离）；
  - 修复 `apply_sort` / `undo_snapshot` 写回后 `cloud_update_time` 归零 Bug（回查并锁定最新云端时间戳，指纹秒筛 100% 生效）；
  - 修复 `fetch_song_native_features` 异常静默吞掉导致空缓存污染（区分“官方确无数据”与“瞬时/核心接口失败”，降级结果绝不写入永久缓存，且鉴权失效立即上抛）；
  - 对齐 `openai_compat.py` 的 `detected_version` Schema 提示，为 Gemini 与 OpenAI 分支补齐 `429`/5xx/网络瞬断指数退避重试，并新增按需增量「一键补全旧缓存版本识别」接口、CLI `--backfill-versions` 与网页横幅入口；
  - 修正 `pyproject.toml` 依赖分类（`numpy` / `scikit-learn` 移入核心依赖、清理死依赖 `qrcode`），补齐 macOS / Linux 二维码图片打开支持；
  - 新增 `tests/test_phase26.py` 覆盖 Provider 解析/重试/降级、防空缓存污染、旧缓存增量补全、Web `/api/diff` 指纹跳过、`/apply` 安全锁与时间戳回写、`/undo --allow-diff` 及重复曲目边界。
- [x] **Phase 2.8 核心（阶段 B：网页端内置扫码登录 + 全栈代码解耦）**：
  - 新增异步后台轮询的 `WebQRAuthManager`（完整兼容微信 35s 长轮询、QQ 短轮询与手机 App 流式通道），网页右上角登录状态芯片可随时弹窗扫码/切换账号/退出登录，401 自动引导扫码，**扫码成功后自动触发云端同步**，修复快速切标签竞态覆盖 Bug，并支持按 `musicid` 的**多账号歌单无损归档/恢复隔离**（公共曲库分析表跨账号复用），彻底摆脱终端；
  - 抽离共享业务层 `services/`（`models.py`、`health.py`、`playlist_service.py`、`qr_session.py`），统一收口 CLI 与 Web 的特征富化、指纹巡检、歌单体检、四道安全锁写回、快照还原与旧缓存补全（CLI `qmss diff` 同步获得指纹秒筛，`qmss sort --apply` / `undo` 自动刷新网页曲目缓存与时间戳，新增 `qmss health` 命令）；
  - 将 1,700+ 行 `web/app.py` 拆分为 `web/state.py`、`web/schemas.py`、`web/serializers.py`、`web/routes/{auth,playlists,sort,cache}.py` 与 76 行 `web/app.py` 装配入口；
  - 将 1,807 行 `index.html` 零构建拆分为语义化 `index.html` + `styles.css` + 6 个原生 ES 模块（`js/{api,charts,qr_auth,cache_view,modals,app}.js`），并在浏览器真实只读验收中 0 报错、样式零回归；
  - 体验细节打磨：为「✨ 一键补全版本识别」增加每 12 首逐批落盘 + 实时进度条 + 补全前后版本标签变化对比弹窗；将歌单中栏 KPI 卡片从开发术语 `原生 37/37 · AI 37/37` 改写为直白易懂的「曲目版本构成」（突出原唱占比、有序展示其他版本、底部一句话提示本地记忆 0 费用秒开）；明确开源发版平台聚焦 **Windows + macOS**（`ADR-015`）。
- [x] **Phase 2.8 收口 + 真机调优（Session 5：路线 A 精炼 + 零黑框极速启动 + WebSocket 休眠保活 + 列表循环尾首衔接）**：
  - **网页端轻量化设置弹窗**：右上角 AI 芯片可一键打开 `#settingsModal`，可视化修改 AI 引擎（AI Studio / Vertex AI / OpenAI 兼容 / 无 Key 原生）、模型、思考深度与 API Key（严格脱敏展示、留空保原密钥、支持清空、保留注释原子写回 `.env` 并热生效），内置「测试 AI 连通性」单曲实时探测（支持未保存草稿直测）；
  - **「已缓存库」账号维度筛选与说明**：新增「全部本机缓存 (N)」/「仅看当前账号歌单 (M)」分段切换，后端基于当前账号 `playlist_tracks_cache` + `playlist_last_state` 精确归属统计，并明示底层公共曲库同设备共享复用、歌单目录按账号隔离的规则；
  - **「我喜欢」（`dirid=201`）全面支持排序 + 多歌单新歌快速连处理队列**：经用户最新版 QQ 音乐手机 App 真机核实「我喜欢」支持手动排序（与上游 `SeqSonglist` 文档一致），已全面开放受 4 道安全锁保护的排序/插空/原地写回与一键还原（保留删除硬禁锁、>80 首首次加载确认与 `n > 50` 大歌单采样提速，侧栏标 `♥ 红心收藏`）；巡检发现多个歌单有新歌时，自动呈现暖陶土「新歌连处理队列」，逐个预览确认同步后自动跳往下一歌单；
  - **列表循环首尾闭环衔接（`#N → #1`）**：为 `smooth_flow`（精确 $O(1)$ 闭环 2-Opt/Or-Opt）、`style_blocks`（闭环簇序 + 闭环方向 DP）、`smart_shuffle`（尾曲回望首曲防同歌手连播）与 `incremental_insert`（闭环间隙评估）默认开启首尾衔接优化；界面提供「🔁 列表循环首尾衔接」即时开关，主 KPI 卡与曲目表末行直观展示 `#N → #1` 尾首循环顺滑度，CLI `qmss sort` 新增 `--loop/--no-loop`；
  - **精简去掉鸡肋 `y.qq.com` 网页外链**：真机验证网页版未登录导致 VIP 曲目无法完整试听反而干扰体验，经用户拍板彻底移除网页外链图标，保持歌单表格与体检报告极致干净（`ADR-019`）；
  - **WebSocket 持久保活 + 0.8s 极速零黑框启动（Windows + macOS）**：
    - 根治 Edge/Chrome 后台标签页 5 分钟 `setInterval` 节流导致后端误退进而触发扫码 `Failed to fetch` 的真机 Bug：升级为持久 WebSocket 在线检测（`/api/lifecycle/ws`），后台最小化永不误杀，关页 14 秒自动退出，并保留 OS 休眠唤醒 25 秒护盾、断连自动重连提示条与长连接/过期凭证自动自愈；
    - 通过 `bind()` 毫秒级端口占用检测 + `studio_runtime.json` + 全面懒加载 `scikit-learn`，将冷启动耗时从 ~4.6s 压至 **0.84s**（5.5x 提速）；默认使用系统默认浏览器新标签页打开（最快、0 额外进程内存，保留 `--app` 可选），Windows 桌面快捷方式直指 `pythonw.exe` 实现 0ms 黑框闪窗，macOS 提供 `启动歌单整理.command`（LF）与 `.app` 生成器。
- [x] **Phase 2.9（方向 B：非循环论证「排序前后实证对比」 + 离线四路权重验证）**：
  - **彻底废除旧版说教式「歌单体检」**（移除 `services/health.py`、`GET /api/playlists/{dirid}/health`、`qmss health` 及网页旧按钮与健康评级/非原唱扣分/同 `song_id` 伪重复检查）；
  - **新建共享领域服务 `services/sort_proof.py`**、`POST /api/playlists/{dirid}/proof` 与 CLI `qmss proof`（同步在 `qmss sort` 预演面板展示独立客观实证摘要）：
    1. **排前最跳戏 Top 3 硬切 vs 排后新邻接**：按非循环客观跳戏指数挑出非重叠最突兀 3 处硬切，展示原硬切现场特征标签以及排后两首歌各自新位次与新前后邻接（支持列表循环折返标记，对“已处于最优顺序”诚实说明）；
    2. **6 项独立外部客观指标前后对比**：能量骤变硬切（`Δ能量 ≥ 3.5` + 相邻平均步长）、QQ 音乐官方真实 BPM 倍频跨度、官方语种硬切次数、QQ 音乐官方相似图谱与热门歌单共现命中率、相邻发行年代跨度、尾→首循环接缝（`#N → #1`）；
    3. **0 存在感跨专辑同名重复中性提醒**：仅在检出不同 `song_id` 共享归一化歌名（官方防重拦不住的真实痛点）时在底部中性提示，平时完全隐藏；
  - **真实缓存歌单离线权重敏感度实证**：基于 3 个真实多语种/跨曲风缓存歌单（共 91 首）对比 8 组权重，验证默认 `40/30/20/10` 处于均衡帕累托前沿（能量骤变 `-67%`、平均能量步长 `-43.5%`、语种硬切 `-71.4%`、官方图谱/歌单共现命中率 `31.8% → 80.7%`，显著优于纯向量 `100/0/0/0`），维持既有先验权重；
  - **顺手完成 1440px 表格与弹窗视觉微调**：修复 `🔒 锁定` / `原 #10` 折行、拓宽 `AI 乐评听感` 列宽、解除排前硬切副信息截断、区分离群邻接中性暖砂标签并修正循环接缝徽章边界格式化。
- [x] **Phase 3（阶段 C：开源发布准备 · 聚焦 Windows + macOS）**：
  - 通过完全隔离的离线沙盒演示库截取 3 张 100% 零隐私高清 Web Studio 截图（`docs/images/studio-{overview,chart-table,sort-proof}.png`）；
  - 全面重写 `README.md`（水晶磁带 Logo、高清界面展示、核心能力与离线基准、Windows/macOS 3 分钟双路径上手、最新 `8799` 端口与 `qmss proof` 速查、GPL-3.0 与四道安全锁架构）；
  - 新增 `CONTRIBUTING.md`（开源红线、开发搭建、模块地图与提交流水线）；
  - 新增 `.github/workflows/ci.yml`（`windows-latest` Python 3.11/3.12 + `ubuntu-latest` Python 3.12 每次 push 自动跑 `ruff` + `pytest` + `scripts/audit_privacy.py`）与 `.github/workflows/macos-ci.yml`（发版 Tag `v*` 与一键手动触发，避免免费 ARM64 排队误报）；
  - 新增全仓自动化隐私与密钥审计脚本 `scripts/audit_privacy.py`（实测 0 泄露，含个人 QQ 邮箱拦截）并纳入单元测试守卫；
  - 清洗本地历史提交作者邮箱为 GitHub `noreply` 隐私邮箱，创建私有仓库 `GXXSqly/QQmusic-Smart-Sorter`（**Private**），并借 `ubuntu-latest` CI 发现并修复了系统钥匙串未解锁/不可用时 `load_keyring_credential()` 触发 500 崩溃的跨平台健壮性隐患（`web/state.py` 优雅降级为未登录态，同步补齐单测）；CI run `#48604622865` 三任务全部绿灯通过。

- [x] **Phase 3.5（Session 7：零账号体验沙盒 + 100% 真实纯国语 OST 实证 + `gemini-embedding-2` 批向量修复 + 透明扫码安全 README）**：
  - **内置零账号 / 零 API Key 离线体验沙盒（`qmss ui --demo`）**：新增 `services/demo_sandbox.py`、`services/demo_ost_real_data.json` 与 `create_demo_web_app()`，启动时在临时隔离目录生成独立 SQLite、快照与离线 SVG 专辑封面（绝不触碰真实 `data/`、`snapshots/`、`.env` 或系统钥匙串，退出自动清理），内置 4 个公开零隐私示例歌单——主打 **「国语爆剧金曲 · 经典 OST 混搭」**（《长相思》《去有风的地方》《难哄》《庆余年》近几年 4 部国民纯国语爆剧各 3 首共 12 首，100% 实采 QQ 音乐公开曲库原生信号 + `gemini-4-neon` 与 768 维 `gemini-embedding-2` 真实推理结果、剥离版权歌词、零数据捏造），另含「深夜自驾 · 华语欧美混搭」（多版本展示）、「周末微醺 · 华语精选」（含 `+2 新歌` 增量插空与连处理队列）与「我喜欢」；网页全套功能全部可交互运行；
  - **顺手定位并根治 `gemini-embedding-2` 生产 Bug**：实跑多曲批量向量时发现多模态模型 `gemini-embedding-2` 对裸 `list[str]` 会整批折叠为 1 条综合向量导致被静默丢弃；在 `providers/gemini.py` 中升级为显式 `[types.Content(parts=[types.Part.from_text(text=t)]) for t in batch_texts]` 并加装单曲降级兜底与单测回归守卫；
  - **算法体验顺手优化（闭环开篇不拆簇）**：修复 `_rotate_cycle_for_opening()` 原按“最强单边”旋转导致闭环歌单最紧密风格簇被拦腰切到 `#N → #1` 首尾两端的隐患，改为优先落于真实跨簇边界并选取最顺滑的跨簇桥作为 `#N → #1` 闭环接缝（数学等价，实测 12 首纯国语真实 OST 在零分剧规则、零语种/专辑/歌手捷径下自然收敛为 3+3+3+3 完整成环，顺滑度 `0.564 → 0.662 / +17.5%`，能量硬切 `2 → 0`，官方 BPM 跨度 `15.7 → 10.2`，官方大数据认证顺耳切歌 `4 → 7` 对）；
  - **零隐私全场景高清资产与首屏演示动图**：通过无头 Edge CDP 直接从 `qmss ui --demo` 实拍 **9 张高清无裁切截图**（主工作台、12 首纯国语 OST 完整曲目表、完整未截断版「排序前后实证对比」长图、对比 6 模式、增量新歌插空、网页扫码登录、AI 引擎可视化设置、四道安全锁写回确认、历史快照一键还原）与 **18.4 秒 / 3.06 MB 首屏高清演示动图** `docs/images/studio-demo.gif`；
  - **高转化 + 高信任 `README.md` 全面重构**：首屏直放 18 秒演示动图 + `qmss ui --demo` 试玩引导、新增直白的 **「🔐 为什么在本机扫码登录是安全的？（原理全公开）」** 通信流向图与 4 项可查源码保证、12 首纯国语真实 OST 排前乱序 vs 排后自然 3+3+3+3 汇聚对照表（强调零语种/零专辑/零歌手作弊且绝不编造数据）、直接展开不折叠的完整版实证对比长图、Mermaid 架构图与 3×2 全流程场景画廊。

- [x] **Phase 3.6（Session 8：缺失语义向量一键补刷 + Windows / macOS 小白免装 Python 一键打包）**：
  - **缺失语义向量一键极速补刷**：新增 `SongCacheDB.{list,count}_profiles_missing_embedding()`、`services/playlist_service.py:refresh_missing_embeddings()`、CLI `qmss cache --backfill-embeddings` 及网页「已缓存库」一键横幅/进度条与 `POST /api/cache/refresh_embeddings`；**仅调用向量模型补填 `embedding` 而不重跑大模型画像打标**，可数秒补齐早期因 `gemini-embedding-2` 批折叠缺陷缺失 768 维向量的旧缓存；
  - **Windows / macOS 冻结打包路径兼容层与独立桌面入口**：新增 `runtime_paths.py` 与 `desktop_entry.py`（`multiprocessing.freeze_support()` + 零黑框原生错误弹窗），macOS 冻结 `.app` 强制写往 `~/Library/Application Support/QQmusic-Smart-Sorter`（规避 `/Applications` 只读与升级丢数据），Windows 便携 `.zip` 目录可写时就地保存、只读目录自动退回 `%LOCALAPPDATA%\QQmusic-Smart-Sorter`；首次无 `.env` 与无 API Key 启动自动默认「无 Key 原生模式」实现零配置即用；
  - **双平台 PyInstaller 一键打包脚本与自动构建流**：新增 `scripts/pyinstaller_entry.py`、`scripts/build_release_bundle.py`（`--onedir --windowed`，显式 `--copy-metadata keyring` 保障冻结态系统钥匙串后端发现，Windows 产出 `QQ音乐智能理歌台.exe` + `零账号体验演示.bat` + `使用说明.txt` + `.zip`/`.sha256`，macOS 产出 `.app` + `Applications` 快捷替身 + `零账号体验演示.command` + `.dmg`/`.sha256`，内置 `--smoke-test` 实机接口校验）及 `.github/workflows/release-package.yml`（支持手动 `workflow_dispatch` 与 `v*` Tag 自动出包挂入 GitHub Release）；
  - **双平台真机实测与仓库门面收官（2026-12-12）**：Windows 便携 `.zip`（82 MB）与 macOS Apple Silicon `.dmg`（67 MB，在纯 Python 3.9.6 的 MacBook 真机通过 `--demo`、零 Key 默认态、macOS Keychain 扫码、`Application Support` 落盘与关窗自动退出全项验收）全部通过；版本号升至 `0.1.0`，`README.md` 升级为免装一键包置顶版，补齐 `.github/ISSUE_TEMPLATE/` 与仓库中英双语简介及 Topics 标签，清理临时 `v0.1.0-rc.1` 草稿。

---

## 2. 改进前基线（2026-12-25）

使用模拟云端、模拟 AI、内存钥匙串和临时 SQLite。以下反例说明错误可以复现，无法据此推断真实事故率。

- **环境与测试**。Windows x64、Python 3.12.16。初跑 63 通过、1 失败，隐私测试调用 Git 时缺少 `GIT_CONFIG_VALUE_0`。仅对复跑进程设置 `GIT_CONFIG_COUNT=0` 后，项目环境与按 `uv.lock` 离线安装全部 extras 的副本均 64/64 通过。Ruff 和仓库隐私审计通过。原环境额外安装了 `qrcode 8.2`，未修改。
- **构建**。wheel 和 Windows 便携包构建、归档完整性、ZIP 校验和、冻结程序离线演示与七模式预览通过。12 首演示曲目顺滑度 0.564 → 0.662。PyInstaller 有模块收集警告，本轮未复测 macOS。
- **写回**。三首歌的五种非原序目标各重放一次，五次均再次写入并偏离目标。声明 4 首实读 3 首时普通同步拒绝，撤销仍写且无独立新快照。两条路径遇到回读总数或类型异常时，四组都误报成功。提交后超时、详情落库失败、回读后再次调序分别复现错误提示、本地记录分裂和漏查。
- **隐私与隔离**。AI 测试换地址留空仍携带旧模拟密钥，异常响应回显该值。关闭歌词时缓存标记仍进入请求。模拟切换账号后目录与基线归属不一致。另复现重复曲目漏计、无基线跨位锁异常、对比结论与指标相反、同秒旧向量写入、超时残留忙态、分片更新中断后旧凭证不可读。
- **性能**。合成 768 维向量、种子 42、固定末位，10/20/40 首 × 七模式 × 循环开关共 42 组全排列、锁位与重复性通过。预热一次取五次中位数，40 首建矩阵 1.93 ms，复用矩阵的各模式排序 0.15～60.00 ms。40 首冷、暖、双并发冷加载各抓取 40、0、80 次。千首单来源取 30 条加统计和两项缺失计数为 274.05 ms，另开 tracemalloc 测三次峰值中位数 16.27 MiB。比较时保持输入、计时及内存范围一致。

### 2026-12-11 历史记录

- **单元测试**：`pytest` **64/64 全部通过**（新增 `tests/test_session8_packaging.py` 覆盖仅补向量不重跑 LLM、条件 UPDATE 防并发覆盖、上游异常密钥脱敏、零副作用 `/api/health` 隔离、便携目录用户数据保护、源码/Windows/macOS 冻结路径策略、孤立环境变量零 Key 默认兜底、发版工作流红线守卫与 CLI `--backfill-embeddings`）。
- **静态检查**：`ruff check src tests scripts` **0 告警**。
- **全仓隐私审计**：`python scripts/audit_privacy.py` **0 密钥、0 禁入文件、0 私人路径与邮箱泄露**。
- **冻结成品实机验货**：Windows 独立便携 `.exe` `--demo` 与空白目录正式态 1.30s 冷启动全链路通过。
- **版本控制**：仓库门面与 `0.1.0` 版本升级改动暂留本地，等待用户确认推送后即可由用户切换 Public 并打 `v0.1.0` Tag 自动发布正式双平台 Release（严格遵循 `ADR-022`）。
- **模块结构**：新增 `runtime_paths.py`、`desktop_entry.py`、`scripts/pyinstaller_entry.py`、`scripts/build_release_bundle.py`、`.github/workflows/release-package.yml` 与 `tests/test_session8_packaging.py`。

---

## 3. 下一阶段优先待办

### 2026-12-25 分阶段改进（本轮批准 01～07）

- 本轮优先实施 01～05。P0 包括同步与撤销完整性、AI 外发限制、账号归属、固定预览和中断恢复。切号后目录与历史归属不一致已在本地模拟中复现，账号隔离从原计划 P1 提到 P0。P1 包括增量插空、差异还原及集成回归。
- 已完成 P0（01～05）与独立复核，并已完成 **P1（06、07）及复核移交的 4 项可靠性细化**：
  - 修复 CLI `qmss undo` 损坏/缺失快照报错失真、`writeback.py` `local` 状态提前置位、恢复冲突分类（`still_source` / `third_order` / `cloud_drifted_after_verify` / `network_error`）与显式确认解除暂停（绝不自动重试），以及旧版 v1 无归属快照在列表中标明「归属不明 · 仅只读查看」（写/还原仍 409 拦截）；
  - 实施 **06**：`playlist_last_state` 增量升级 `song_pairs_json`（向后兼容旧库与归档），差异巡检与基线比对全面改用 `(song_id, song_type)` 多重集与同类出现次序配对（修复 `AB↔ABB` 漏计），`incremental_insert` 默认采用云端当前老歌顺序（保留手机手调）并在冲突时支持网页/CLI 一键切换 `current` / `history`，修复无基线跨位锁 500 崩溃并提供无基线顶部新歌数与冲突锁位一键解除，撤销预览展示新增置顶/移除曲目明细与「已删除的歌曲无法找回」提示；
  - 实施 **07**：新增 `tests/test_p1_reliability_and_regression.py` 固化 01～06 反例、24 种全排列、12 组重复及同 ID 异类型还原、42 组规模×模式×循环+锁位矩阵、旧库双次升级幂等与旧版 SQL 回退可读性、旧客户端缺操作号拒写、CLI 默认预演/不支持 `--dry-run`/纯数字 `dir:` 消歧及离线演示一致路径测试，并同步更新双语 README 与 `ADR-028`。
- 同步和撤销都必须先预览。网页传操作号，CLI 复制预览给出的 `--apply --operation <操作号>` 命令。新预览替换同歌单旧确认。旧客户端缺操作号会被拒绝。新快照标明归属，归属不明的旧快照在列表标为只读。
- 升级旧库前自动生成一致性备份。结果不明时用「只读核验上次操作」或 `qmss recover <目录号>` 查云端；核验发现冲突时可查看差异并显式解除暂停（绝不自动重试）。保留原快照与待核验库，勿用旧程序重试。不同目录及手机端不受本机互斥控制。
- 歌词默认开，关闭后跳过新抓取和缓存片段外发。设置页说明关联标题仍可发送。更换兼容端点或服务路径需重新填密钥。`native_only` 不调用外部 AI。

### 实施集成与全项任务清单状态（2026-12-26 更新）

1. **已完成（Done）**：
   - **P0 核心安全与隐私（01～05）**：同步与撤销完整性/原子备份/逐首回读、AI 密钥按址绑定与关闭歌词禁发旧缓存、账号切换持久会话代次与归属隔离、固定确认目标防漂移、同库跨进程互斥与中断只读恢复/冲突显式解除暂停。
   - **P1 增量维护与诚实实证（06、08）**：增量插空默认保留云端当前老歌顺序与多重集配对、差异还原预览；`sort_proof` 五档诚实结论（修复能量骤变恶化仍报更顺滑/误判各有得失，显式透出实际引擎与原生规则估计）及 Web/CLI 统一口径 6 模式对比（CLI `qmss compare --loop/--no-loop`）。
   - **渐进式架构重构（ADR-029）**：纯领域层 `domain.py`、SQLite 四仓储拆分、`services/playlist_loader.py`、`cli_views.py`、前端三模块拆分与 AST 依赖守卫、`docs/MODULE_BOUNDARIES.md`。
   - **P2 工程规范、体验与性能（11、12、13）**：锁定依赖 CI（`uv.lock`）+ 浮动兼容巡检 + 发版前置门禁 + 一键全检 `scripts/check_all.py`；首屏提密与变动/新歌直达定位、走势图默认折叠、跨模式新歌保留、读写方向明示、常驻恢复条、键盘焦点与 1024px 窄屏适配；并发冷抓取/AI Singleflight 去重合并（双冷原生抓取 80→40 次）、SQLite JSON1 曲库分页筛选下推（千首 288ms→93.6ms / 峰值内存 16.27→0.062 MiB）、写回后矩阵零重算、SQLite 索引 + `PRAGMA user_version` 快路径初始化及前端「已缓存库」真分页加载。
2. **部分完成（Partially Completed）**：
   - **07（综合回归与双平台验证）**：已完成全部离线回归（317 项 pytest + `tests/recovery_modal.mjs` 全绿）、旧库升级/回退（含基线 v0.1.0 真实 5 列归档切号往返与 v5 活动表降级兼容）、42 组排序矩阵、文档校准；**当前提交的 Windows 与 macOS 冻结包及 Mac 真机冒烟**留待回归测试与发布前验证。
   - **10（任务取消与分片凭证切换）**：已完成加载与补全任务的 `CancelledError`/异常忙态清理并补齐钥匙串分片读写边界测试；**钥匙串新一代分片原子双写切换**未纳入本轮批准主线，保留后续按需增强。
3. **受阻 / 外部未验证边界（Blocked / External）**：
   - macOS 新版 `.dmg` 实机验证（受限于当前开发机为 Windows）；
   - 真实 QQ 音乐线上条件写支持度、真实回读时延与远程 `git push`（严守测试禁写真实歌单与未经用户亲测明确确认不推送红线）。
4. **暂缓（Deferred）**：
   - **09**：OpenAI 兼容缓存按端点/维度/输入策略细粒度分区与单调修订号（属扩大档候选，未纳入本轮核心范围）；
   - **14（P3 可选）**：小规模偏好听感试验与权重微调（待日常使用反馈后再评估）；
   - **15（P3 条件项）**：多账号并行双键表迁移（当前单活动账号无损归档已满足场景）；
   - **阶段 D（远期选修）**：无头 Google Colab 声学特征补充、可选轻量 MCP Server、UI 四路权重微调滑块。

### 独立审查返修（2026-12-26，对应审查报告 3 高 / 8 中 / 2 低）

全部 13 项已在代码层修复并补离线回归（`tests/test_review_regressions.py`），未接触真实账号、歌单写接口或外部 AI：

- **高 · 02 密钥同源**：`config.py` 自定义设置来源，密钥与绑定地址整组只从同一来源读取；显式绑定优先于未绑定旧密钥；来源不明的旧密钥不再自动认领。
- **高 · 02 歌词逐次复核**：新增 `providers/send_policy.py`，每次实际发送前（首发、自身重试、格式降级、下一批）现查歌词开关；网页设置一变更即在下次发送前取消旧任务（`OutboundCancelled` → 409）；OpenAI SDK `max_retries=0`、Gemini `attempts=1`，所有重发都经过闸门。
- **高 · 03 迟到登录**：CLI `_require_account` 校验前记录会话代次与钥匙串凭证，返回后在 SQLite `BEGIN IMMEDIATE` 短互斥区内复核再保存/激活；网页与 CLI 的登录、登出、刷新共用该互斥区；刷新期间登录状态变化则丢弃结果（409）。
- **中 · 01/05**：提交后回读失败标为 `readback_failed`「已发出，结果待核验」；单独只读核验失败说明「本次核验没有重发」。
- **中 · 05**：解除暂停需携带只读核验签发的 10 分钟冲突确认标识（绑定账号、歌单、操作号、所见曲序与冲突类型）；云端再变则保持暂停并返回新差异与新标识（网页弹窗与 `qmss recover --dismiss --operation --token`）。
- **中 · 07**：账号归档恢复为 v0.1.0 可读的 5 列格式，类型另存 `last_state_pairs_json` 并仅在行未变时回填；`SCHEMA_VERSION=4` 自动收窄已有 6 列归档。
- **中 · 03/06**：巡检与内存上下文失效统一用 `ordered_identity`（tid + 有序 ID/类型/出现次序）。
- **中 · 04/06**：手调评估保留 `incremental_order_source` 与顶部新歌数，冲突与锁位冲突重新计算。
- **中 · 02**：CLI `undo` 只原样显示 `PlaylistSafetyError`，其余异常统一脱敏。
- **中 · 11**：发布复用路径改由 `scripts/release_guard.py` 校验同提交、门禁与双平台构建均真实成功，并校验资产版本与标签。
- **中 · 08**：6 模式对比未指定口径时统一按含尾→首循环；网页「采用」透传同一循环设置、种子与锁位。
- **低 · 06/12**：撤销预览返回歌单名与总数，可展开全部顺序，旧请求被丢弃。
- **低 · 10/13**：缓存键改为纯函数 `provider_cache_key`，命中缓存（含云端强制刷新路径命中本地 AI 缓存）不再创建 SDK 客户端；提供方统一 `aclose()`，并在合并请求、连通性探测、CLI 工作流与两个补全任务中确保释放。

仍未验证（外部条件）：macOS 新包与真机、真实 QQ 音乐写回/回读时延/条件写、真实外部 AI、远端 CI 与发布流程实跑。09、10 的钥匙串原子换代、14、15 继续暂缓。
