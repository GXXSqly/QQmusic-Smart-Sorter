# 当前项目状态快照（Rolling State）

> 最后更新：2026-12-11（Session 8 已完成 Windows 实机验收并推送触发 macOS `.dmg` 云端构建：新增「缺失语义向量一键补刷」+ Windows / macOS 免装 Python 独立一键打包架构与实机冒烟验货）  
> **维护规则**：每次新会话完成重要改动或准备切换新会话时，必须更新本文件。

---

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
  - **Windows 真机实打与双模式冒烟通过**：本机实打产出 `dist/QQMusicSmartSorter-v0.1.0-alpha.0-Windows-x64.zip`（82.5 MB），冻结 `.exe` `--demo` 模式与全新空白目录正式模式（1.30s 冷启动、无 Key 默认态、系统凭据管理器挂载、隔离写盘）全部实测通过。

---

## 2. 当前代码健康度（2026-12-11 实测）

- **单元测试**：`pytest` **58/58 全部通过**（新增 `tests/test_session8_packaging.py` 覆盖仅补向量不重跑 LLM 守卫、源码/Windows/macOS 冻结路径策略、零 Key 首次启动默认逻辑、PyInstaller 双平台参数装配与 CLI `--backfill-embeddings`）。
- **静态检查**：`ruff check src tests scripts` **0 告警**。
- **全仓隐私审计**：`python scripts/audit_privacy.py` **0 密钥、0 禁入文件、0 私人路径与邮箱泄露**。
- **冻结成品实机验货**：Windows 独立便携 `.exe` `--demo` 与空白目录正式态 1.30s 冷启动全链路通过。
- **版本控制**：Session 8 改动经 Windows 便携版亲测通过后提交并推送至私有仓库 `GXXSqly/QQmusic-Smart-Sorter`，同步触发云端 `release-package.yml` 构建 macOS Apple Silicon `.dmg` 供 MacBook 真机终审。
- **模块结构**：新增 `runtime_paths.py`、`desktop_entry.py`、`scripts/pyinstaller_entry.py`、`scripts/build_release_bundle.py`、`.github/workflows/release-package.yml` 与 `tests/test_session8_packaging.py`。

---

## 3. 下一阶段优先待办

1. **Windows & macOS 免装一键包双平台真机验收（当前节点）**：先在本机双击验证 `dist/QQ音乐智能理歌台/QQ音乐智能理歌台.exe` 与 `零账号体验演示.bat`（并可按需跑 `qmss cache --backfill-embeddings` 补刷本机旧缓存向量），确认无误后推送并触发 `release-package.yml` / 在 MacBook 上实测 macOS `.dmg`。
2. **完善 GitHub 仓库门面 & 开放 Public 发版 `v0.1.0`**：在 `README.md` 补上 Windows / macOS 一键包下载引导、完善仓库 About / Topics、切换 Public 并打 `v0.1.0` Tag 自动发布双平台 Release。
3. **阶段 D（按需选修进阶）**：无头 Google Colab 声学特征补充（纯音乐/电音真实 BPM 与调性）、可选轻量 MCP Server、UI 四路权重微调滑块。
