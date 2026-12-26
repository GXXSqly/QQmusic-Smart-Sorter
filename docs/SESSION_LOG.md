# 跨会话开发日志（Session Log）

> 每次会话结束或完成阶段性成果时追加一段简明记录，方便任意后续会话快速追溯历史演进。

---

### Session 1（2026-12-09 19:15–21:22）— 深度调研与架构拍板
- **核心结论**：核实 QQ 音乐确无自建歌单智能风格排序；开源应用成品空白，但底座 `L-1124/QQMusicApi` (`v0.9.0` PR #307) 已逆向原生原地重排接口 `SeqSonglist`。
- **拍板决策**：定名 `QQmusic-Smart-Sorter`（包名 `qqmusic_smart_sorter`），GPL-3.0 开源合规红线，采用“AI 打标 + 数学确定性排序”架构与路线 2（BYOK：默认 `google-genai` 双模式 + OpenAI 兼容 + 无 Key 原生模式）。
- **产出**：完整调研与实施方案报告（见 `LOCAL_CONTEXT.md` 索引）。

### Session 2（2026-12-09 21:25 – 2026-12-10 12:13）— Phase 0 ~ Phase 2.5 全量开发与打磨
- **Phase 0 验真通过**：搭建项目骨架与 `keyring` 分片加密存储；微信扫码成功，隔离临时测试歌单 8/8 原地重排回读一致并安全删除。锁定 `SeqSonglist` 主写回路径。
- **Phase 1 闭环落地**：升级默认模型至 `gemini-4-neon`（`LOW` 思考档位）+ `gemini-embedding-2`（768 维）；落地 SQLite 永久缓存、三合一 Provider、融合相似度矩阵、7 种排序算法、自动 JSON 快照与 `undo`；真实歌单首次云端原地重排同步并回读校验通过。
- **Phase 2 & 2.5 升级**：
  - 搭建 `127.0.0.1:8799` 本地 Web Studio（暖燕麦奶咖 + 暖米象牙编辑室风格定稿）；
  - 新增 8 类精细歌曲版本识别（修复 `song.ov` 误判与 `Remixes` 专辑误判）、真实专辑封面拼图与缩略图、已缓存曲库管理页；
  - 完成三层提速：持久化 `qqmusic_device.json` 消除 9 秒冷建连、SQLite 歌单/曲目秒开缓存（F5 <30ms）、`update_time` 时间戳指纹秒筛巡检、$O(1)$ 增量边界差算法提速（36 首 534ms → 32ms）；
  - 落地曲目直接拖拽微调（<20ms 重算）、只读「歌单体检」弹窗、Windows 一键启动器（`启动歌单整理.bat`）与定稿全透明水晶智能理歌磁带图标（`assets/app_icon.*`）。
- **交付验证**：21/21 `pytest` 通过，`ruff` 0 告警。

### Session 3（2026-12-10 12:19）— 全面复盘审计与跨会话记忆体系建设
- **审计发现**：完整审读全部历史会话与 ~7,500 行源码及 SQLite 实库，客观评估现状并识别出 4 个真实代码/缓存隐患（`apply`/`undo` 丢失 `cloud_update_time`、52/53 旧缓存缺 AI `detected_version`、原生抓取静默空缓存风险、`openai_compat` 漏字段与缺重试）及工程债务（未 `git init`、`pyproject.toml` 依赖分类问题、README 过时、Web 单文件膨胀与 CLI/Web 分叉）。
- **记忆体系落地**：新建自动加载的根目录 `AGENTS.md`、公开文档库 `docs/{PROJECT_MEMORY,DECISIONS,CURRENT_STATE,ROADMAP,SESSION_LOG}.md`，以及 `.gitignore` 隔离的本机私有上下文 `docs/LOCAL_CONTEXT.md`。

### Session 4（2026-12-10 12:36–13:00）— 阶段 A（Phase 2.6）与阶段 B（网页扫码登录 + 代码解耦）落地
- **阶段 A（Phase 2.6）**：完成安全隐私扫描并执行 `git init` 打下基线提交；修复 4 个真实隐患（写回/还原后回锁 `cloud_update_time`、原生抓取异常分类与防永久空缓存污染、`openai_compat` 补全 `detected_version` + 双 Provider 指数退避重试、按需增量补全旧缓存版本识别）；修正 `pyproject.toml` 核心依赖与跨平台扫码图打开；新增 `tests/test_phase26.py`。
- **阶段 B（Phase 2.8 核心）**：
  - 抽离 `services/` 共享业务层统一 CLI 与 Web 逻辑（CLI 新增 `qmss health` 与 `qmss diff` 指纹秒筛，`sort --apply`/`undo` 同步刷新网页缓存与时间戳）；
  - 实现 `WebQRAuthManager` 及网页端内置扫码登录弹窗（支持微信/QQ/App 三通道切换、账号信息/退出登录与 401 自动引导扫码，凭证仅加密存系统钥匙串）；
  - 将 `web/app.py` 拆分为 `state/schemas/serializers/routes/*`（主文件仅 76 行），将 `index.html` 零构建拆分为 `index.html` + `styles.css` + 6 个原生 ES 模块（`js/*.js`）；新增 `tests/test_phase28.py`。
- **交付验证**：`pytest` **34/34 全绿**，`ruff check src tests scripts` 0 告警，浏览器只读实测 0 控制台报错、0 网络失败请求、暖燕麦视觉风格零回归；随后进一步补齐「一键补全版本识别」的逐批落盘、实时进度条与前后变化对比弹窗，将中栏 KPI 卡片改写为大白话版「曲目版本构成」，拍板面向 Windows + macOS 发行（`ADR-015`），并真机联调修复了**扫码登录后自动云端同步**、**微信/QQ 多账号歌单缓存无损隔离归档**与**快速切换扫码通道竞态覆盖 Bug**。

### Session 5（2026-12-10 14:15–15:55）— 阶段 B 全面收口（路线 A 四件套 + Win/macOS 无黑框独立窗口与休眠自愈）
- **路线 A 四件套**：
  1. **网页端设置弹窗与热更新**：新增 `services/settings_service.py`、`web/routes/settings.py` 与前端 `js/settings.js`，支持脱敏查看与安全原子写回 `.env`（保留注释、留空保旧密钥、支持清空）、全部路由改为动态读取 `state.settings` 即时生效，并内置单曲「测试 AI 连通性」（支持测试未保存草稿）；
  2. **曲目官方核听外链**：新增白名单校验 `build_qqmusic_song_url()`，全链路补齐 `song_mid` 并在歌单表、「歌单体检」4 大分区及「已缓存库」旁展示克制的 `y.qq.com` 公开页外链（防拖拽误触、绝不抓音频直链）；
  3. **「已缓存库」账号维度筛选**：`SongCacheDB` 新增 `get_active_account_song_ids()` 与 `song_ids_filter`，`/api/cache/songs` 支持 `scope=all|account`，前端提供分段切换与公共曲库共享/账号歌单隔离透明说明；
  4. **「我喜欢」只读保护与多歌单新歌快速连处理**：三层后端拦截 `dirid=201` 写回并返回清晰只读指引（前端暖琥珀只读提示条 + 禁用写回按钮 + 保留完整体检，大歌单首次加载二次确认）；侧栏与编辑区新增多歌单新歌快速连处理队列（逐单预览确认同步后自动跳往下一待归位歌单）。
- **双平台无黑框独立应用窗口 + 心跳关窗自动退出 + 休眠自愈**：
  - 新增 `web/lifecycle.py`（`StudioLifecycleManager`）、`web/routes/lifecycle.py` 与 `js/lifecycle.js`，实现 14s 关窗自动退出、F5 刷新与在途任务保护、以及单调/墙钟双跳变检测（25s 唤醒护盾防误杀）；
  - 强化 `web/state.py` 休眠唤醒后长连接自动重建、双时钟凭证过期复检与自动刷新自愈；
  - 新增跨平台 `launcher.py`，升级 `qmss ui`（`--app/--browser`、`--auto-exit`），升级 Windows `启动歌单整理.bat`（`pythonw.exe` 无黑框）、新增零闪烁 `启动歌单整理.vbs`、macOS `启动歌单整理.command`（严格 LF + `.gitattributes`）与原生 `.app` 生成器 `scripts/build_macos_app.py`。
- **交付验证**：新增 `tests/test_session5.py`（8 组全覆盖用例），`pytest` **42/42 全绿**，`ruff check src tests scripts` **0 告警**，`http://127.0.0.1:8806` 真实浏览器只读验收 0 控制台报错、全部模块与交互一次通过，追加 `ADR-017`、`ADR-018`。
- **真机反馈二次打磨（16:28–16:45）**：
  - 根因定位并彻底修复后台满 5 分钟触发 Edge 定时节流导致误退、扫码报 `Failed to fetch` 的真机隐患：将保活升级为持久 WebSocket（`/api/lifecycle/ws`）+ 断连重连提示条，补齐 `pyproject.toml` `websockets>=12.0`；
  - 将冷启动耗时从 ~4.6s 压至 **0.84s**（`bind()` 瞬时端口探测替代 8 端口超时空等 + `studio_runtime.json` + `sklearn` 全懒加载），默认走系统默认浏览器新标签页（保留 `--app` 可选），并将本机桌面快捷方式直指 `pythonw.exe` 彻底消除黑框闪窗；
  - 应用户拍板彻底移除低价值未登录 `y.qq.com` 网页外链，恢复界面极致干净；
  - 升级排序引擎支持**列表循环尾→首闭环衔接（`#N → #1`）**（`smooth_flow` 精确 $O(1)$ 闭环 2-Opt/Or-Opt、`style_blocks` 闭环簇序与 DP、`smart_shuffle` 尾曲回望首曲、`incremental_insert` 闭环间隙），界面新增一键切换与尾→首接缝展示，CLI 补齐 `--loop/--no-loop`；随后经用户真机 App 核实「我喜欢」（`dirid=201`）确支持手动排序，及时解除只读锁定全面开放 4 道安全锁写回并补齐 `n > 50` 大歌单采样优化（修订 `ADR-017`，追加 `ADR-019`）；全量 `pytest` **43/43 全绿**、`ruff` 0 告警。

### Session 6（2026-12-10 18:15–18:50）— 方向 B「排序实证对比」全面落地 + 阶段 C 开源发布准备收官
- **离线权重敏感度实证**：基于本地 3 个真实多语种/跨曲风缓存歌单（共 91 首）完成 8 组权重离线盲测，证实默认 `40/30/20/10` 处于均衡帕累托前沿（能量骤变 `-67%`、相邻平均能量步长 `-43.5%`、语种硬切 `-71.4%`、官方图谱/歌单共现命中率 `31.8% → 80.7%`），决定保持既有权重不变（`ADR-021`）。
- **方向 B（`ADR-020` 落地）**：
  - 彻底移除旧版说教式 `services/health.py`、`GET /api/playlists/{dirid}/health`、`qmss health` 及前端「歌单体检」；
  - 新增共享业务服务 `services/sort_proof.py`（`build_sort_proof_report`）、后端 `POST /api/playlists/{dirid}/proof`（支持实时接收当前预览/锁位/闭环/手动拖拽曲序）与 CLI `qmss proof`（同步在 `qmss sort` 预演面板补齐独立客观实证摘要）；
  - 上线暖燕麦编辑室风「排序前后实证对比」弹窗：包含 **6 项外部客观指标卡片**（能量骤变与步长、官方倍频 BPM 跨度、官方语种硬切、QQ 音乐官方图谱/热门歌单共现、发行年代跨度、尾→首循环接缝）、**排前最跳戏 Top 3 非重叠硬切 vs 排后新邻接卡片**，以及仅在检出跨专辑不同 `song_id` 同名曲目时展示的 **0 存在感中性提醒**；
  - 经隔离离线沙盒演示库在 1440×900 真实浏览器中完成 2 轮视觉与交互只读验收（0 Console 错误、0 网络错误），顺手修复了循环徽章 `+-0.00` 边界格式、表格 `🔒 锁定` / `AI 乐评听感` 列宽与离群邻接标签配色。
- **阶段 C（Phase 3 开源发布准备 · Windows + macOS）**：
  - 落盘 3 张 100% 零隐私高清演示截图（`docs/images/studio-{overview,chart-table,sort-proof}.png`）；
  - 全面重写 `README.md`（水晶磁带 Logo、高清界面展板、离线基准数据、Windows/macOS 3 分钟双路径极速上手、`8799` 默认端口与全套 CLI 速查、GPL-3.0 与四道安全锁）；
  - 新增 `CONTRIBUTING.md`、Windows + macOS 双平台 CI（`.github/workflows/ci.yml`）与全仓自动隐私泄露审计脚本 `scripts/audit_privacy.py`。
- **交付验证与 CI 收官（2026-12-10 ~ 12-11）**：
  - 新增 `tests/test_session6.py`，随后应用户真机反馈将「排序实证对比」6 项卡片与邻接标签全面改写为大白话并补齐 `?` 悬停解释、重拍新版无隐私截图；
  - 清洗全部历史提交的个人 QQ 邮箱为 GitHub `noreply` 隐私邮箱，创建私有仓库 `GXXSqly/QQmusic-Smart-Sorter`（**Private**），并将“用户亲测确认后再 `git push`”永久刻入 `AGENTS.md` 与 `ADR-022`；
  - 实测首轮云端 CI 后逐一解决 3 个跨平台环境真问题：① 修复 `tests/test_phase28.py` 在 Rich 彩色终端下的 ANSI 转义断言脆弱性；② 将 `macos-latest` 拆分为独立 `macos-ci.yml`（发版 Tag + 手动触发）避免免费 ARM64 排队误报，主 `ci.yml` 改为 `windows-latest (3.11/3.12)` + `ubuntu-latest (3.12)`；③ 借 `ubuntu-latest` 发现并修复了 `web/state.py` 在 OS 钥匙串不可用/锁定时 500 崩溃的隐患并补齐 `NoKeyringError` 单测；
  - 最终交付：**`pytest` 50/50 全绿**、`ruff` 0 告警、`scripts/audit_privacy.py` 0 泄露、GitHub Actions CI run `#48604622865`（`36d3b01`）**3/3 全绿**，并规划好 Session 7 开源展示画廊、演示动图与 `qmss ui --demo` 零账号试玩沙盒蓝图。

### Session 7（2026-12-11）— 零账号体验沙盒 `qmss ui --demo`、纯国语爆剧真实 OST 实证、`gemini-embedding-2` 批向量修复与高信任开源展示升级
- **内置零账号 / 零 API Key 离线沙盒（`qmss ui --demo`）**：
  - 新建 `services/demo_sandbox.py`、`services/demo_ost_real_data.json` 与 `web/app.py:create_demo_web_app()`，启动时创建临时隔离目录承载 SQLite 与快照、退出自动清理，严格隔离真实 `data/`、`snapshots/`、`.env` 与 OS 钥匙串（单测中捕获并修复了 Pydantic `Settings` 字段别名 `QMSS_DATA_DIR` / `QMSS_SNAPSHOT_DIR` 忽略问题）；
  - 全链路接入 `web/state.py`、`web/routes/{auth,playlists,sort,cache,settings}.py`、`launcher.py`（按 `demo_mode` 隔离单实例检测）、`cli.py`（`--demo` 选项）及前端横幅/自动加载/沙盒写回与还原体验；
  - 应用户反馈果断弃用初版跨 4 语种合成 OST 样本，升级为 **100% 真实纯国语近几年大爆剧 OST**（《长相思》《去有风的地方》《难哄》《庆余年》各 3 首共 12 首，实采 QQ 音乐公开曲库原生信号与 `gemini-4-neon` + 768 维 `gemini-embedding-2` 真实推理落盘，剥离版权歌词，绝不编造数据）；另含「深夜自驾 · 华语欧美混搭」（8 类版本展示）、「周末微醺 · 华语精选」（`+2 新歌` 增量插空与连处理队列）与「我喜欢」（`dirid=201`）。
- **定位并修复 `gemini-embedding-2` 批向量折叠生产 Bug（`ADR-024`）**：
  - 在为真实纯国语 OST 拉取 768 维语义向量时捕获严重上游兼容隐患：`gemini-embedding-2` 将裸 `list[str]` 整批折叠成 1 条综合向量导致静默丢弃；修复 `providers/gemini.py` 改用显式 `[types.Content(...)]` 列表并加入防折叠单条兜底与单元测试回归护栏。
- **闭环开篇防拆簇算法优化（`ADR-023`）**：
  - 优化 `_rotate_cycle_for_opening()` 为优先在真实跨簇局部极小边界开篇并取最顺滑跨簇桥作循环接缝；12 首纯国语真实 OST 在零分剧规则、零语种捷径、零专辑名捷径（《庆余年》3 独立单曲跨 5 年）、零歌手名捷径（郁可唯两曲分归《长相思》与《去有风的地方》）下自然汇聚为 **3+3+3+3 完整成环**（顺滑度 `0.564 → 0.662 / +17.5%`、动静骤变 `2 → 0` 次、官方 BPM 跨度 `15.7 → 10.2`、官方大数据认证顺耳切歌 `4 → 7` 对、年代差 `2.2 → 0.7` 年、排前最跳戏 Top 3 拆开 `3/3`）。
- **重拍全场景零隐私截图、首屏动图与“透明扫码安全原理”版 `README.md`**：
  - 通过无头 Edge CDP 直接从新版纯国语 `qmss ui --demo` 重拍全套 9 张高清无裁切截图（含完整未截断版 `studio-sort-proof.png` 长图与 12 首真实 OST 曲表 `studio-ost-table.png`）与 18.4 秒 / 3.06 MB 首屏高清演示动图 `docs/images/studio-demo.gif`，全部人工检视通过；
  - 重构 `README.md`：首屏 18 秒演示动图 + `qmss ui --demo` 试玩引导 + 新增直白的 **「🔐 为什么在本机扫码登录是安全的？（原理全公开）」** 架构流向图与 4 条可源码自查保证 + 12 首纯国语真实 OST 涌现聚类实证表 + 完整展开版实证对比长图 + 3×2 全流程场景画廊；
  - 最终本地自检：**`pytest` 53/53 全绿**、`ruff check` 0 告警、`scripts/audit_privacy.py` 0 泄露；经用户亲测确认后完成本地提交并推送至私有仓库 `GXXSqly/QQmusic-Smart-Sorter`（并补修 `test_session7.py` 在 CI 彩色终端下的 ANSI 转义剥离，CI run `#48768009179` 3/3 全绿）。

### Session 8（2026-12-11）— 缺失语义向量一键补刷 + Windows / macOS 免装 Python 一键打包
- **缺失语义向量一键极速补刷**：
  - 排查用户本机 SQLite 缓存发现早期受 `gemini-embedding-2` 批折叠缺陷影响，大部分旧缓存仅落盘画像文本而缺少 768 维向量；
  - 新增 `storage/cache.py` 缺失向量查询、`services/playlist_service.py:refresh_missing_embeddings()`（仅调用 `embed_texts` 补填 `embedding` 与 `embedding_model`，绝不重跑 LLM 打标）、CLI `qmss cache --backfill-embeddings` 以及网页「已缓存库」`POST /api/cache/refresh_embeddings` 与一键补全横幅/进度条。
- **Windows / macOS 免装 Python 独立一键打包架构（`ADR-025`）**：
  - 新增 `runtime_paths.py`（统一处理 PyInstaller `_MEIPASS` 只读资产与分平台可写运行目录：macOS 走 `~/Library/Application Support/QQmusic-Smart-Sorter`，Windows 便携目录可写就地保存、只读退回 `%LOCALAPPDATA%`）与零黑框入口 `desktop_entry.py`（`freeze_support()` + 首次无 `.env`/无 Key 自动默认 `native_only` 原生模式）；
  - 新增 `scripts/pyinstaller_entry.py`、`scripts/build_release_bundle.py`（`--onedir --windowed`、`--copy-metadata keyring`、内置实机 `--smoke-test`、Windows 输出便携文件夹 + `零账号体验演示.bat` + `.zip`/`.sha256`、macOS 输出 `.app` + `Applications` 替身 + `零账号体验演示.command` + `.dmg`/`.sha256`）及 `.github/workflows/release-package.yml`；
  - 本机实打产出 Windows 免装便携包 `dist/QQMusicSmartSorter-v0.1.0-alpha.0-Windows-x64.zip`（82.5 MB），冻结 `.exe` `--demo` 冒烟与全新空白目录正式态（1.30s 冷启动、无 Key 默认态、系统凭据管理器挂载、数据路径隔离）全部通过；
  - 新增 `tests/test_session8_packaging.py`，全量自检 `pytest` **58/58 全绿**、`ruff` 0 告警、`audit_privacy.py` 0 泄露；经用户 Windows 真机验收确认后提交推送至 `origin/main` 并触发云端 `release-package.yml` 构建 macOS `.dmg`（修复英文 Windows Runner `cp1252` 输出问题后 run `#48796583113` 双平台全绿），并通过内网转存私有草稿 Release 在纯 Python 3.9.6 的 MacBook 真机全项验收通过；
  - **GitHub 仓库门面收官 & Codex 独立盲审全项修复（2026-12-12）**：清理临时 `v0.1.0-rc.1` 草稿、版本号升级至 `0.1.0`、`README.md` 升级为免装一键包置顶引导并补齐完整英文版 `README_EN.md` + 双向语言切换、新增 `.github/ISSUE_TEMPLATE/` 与仓库中英双语简介及 12 个 Topics 标签；修复 `release-package.yml` YAML 块缩进后通过官方 Codex CLI 独立盲审（11/4 分、4A 绿灯），将审出的全部 9 项真实隐患（`R01` 零副作用 `/api/health` 隔离、`R02` 限定仅 `push` tag 正式发版、`R03` 上游异常与进度条密钥脱敏、`R04` 临时 staging 打包拒删用户便携数据、`R05` 向量补刷条件 SQL `UPDATE` 防并发覆盖、`R06` 复用 run 来源/状态与 SHA256 校验、`R07` CLI/前端部分失败处理、`R08` 孤立 `GOOGLE_CLOUD_PROJECT` 零 Key 兜底、`R09` Gemini 单条降级严格校验）一次性全部修复并补齐 6 组回归单测，全量自检 **`pytest` 64/64 全绿**、`ruff` 0 告警、隐私审计 0 泄露、6 份 `.github/` YAML 全合法，暂留本地等待确认推送与 `v0.1.0` 发版。

### Session 9（2026-12-25）— 改进前基线

- 在 `67e2b11` 上完成项目环境与隔离锁定环境的测试、静态检查、隐私审计、wheel 和 Windows 演示包验证。记录 Git 环境导致的单项失败及复跑结果。
- 使用临时库和模拟服务复核写回、撤销、账号与 AI 隐私风险，建立 42 组排序和缓存性能基线。详见 `CURRENT_STATE.md` 第 2 节。仅更新两份交接文档，未修复业务代码。后续需将反例转为正式回归测试，另验 macOS。

### Session 10（2026-12-25）— 分阶段改进计划（待确认）

- 对照审核版评估、原路线图与改进前基线，整理 15 项任务的文件、依赖、实施、风险、测试、验收和回退条件。建议先做 01、02，再做 03 → 04，合并 01、03、04 的保护后实施 05 → 06 → 07。07 的模拟测试从首批建立。
- 更新 `docs/CURRENT_STATE.md` 和本日志。下一步确认范围与产品选择。未改源码，未重跑测试或构建，未接触真实歌单或外部 AI。

### Session 11（2026-12-25）— 改进范围提交审核

- 核对评估、计划与模拟重放记录，整理本轮审批单，对比三档范围、四项使用选择、四批验收条件及授权边界。在 `docs/CURRENT_STATE.md` 和本日志保留待确认状态，等待用户审核后按反馈处理。未修改业务代码，未重跑测试或构建。
- 审核反馈已记入审批单 v3 和 `docs/CURRENT_STATE.md`。用户认可增量插空优先保留云端最新老歌相对顺序，不改变其他模式。首次加载耗时先测量，暂不设时限。未开始实施。

### Session 12（2026-12-25）— P0 01～05 本地修复

- 01、04、05 在 `services/writeback.py`、`storage/{operations,snapshots,cache}.py`、`qqmusic/client.py` 集中处理固定预览、完整分页、独立原子备份、同库互斥、写前登记、回读及只读恢复。网页与 CLI 共用执行函数。预览更新操作号，重复请求只查结果。云端已达目标时同样重新对齐曲目、原生特征、画像和矩阵。时间戳无法绑定曲序时作废。
- 02 更新配置、提供方、设置页、补全与异常出口。兼容接口换址解绑，默认歌词开启，关闭时不发旧缓存。03 在 CLI、网页会话与歌单路由接入持久代次和账号归档，未知归属隔离。同步双语命令说明、项目红线与 ADR-026/027。
- 首轮全测发现旧缓存测试可误读系统钥匙串，触发云端只读查询，未调用真实写接口。已在 `tests/conftest.py` 默认隔离。`test_privacy_boundaries.py`、`test_writeback.py` 新增模拟回归，旧写入测试改为先预览再确认。全量 102 项和 Ruff 通过。六目标重复提交、双进程竞争、断网与局部失败、旧库备份、切号迟到响应及无种子 CLI 均有测试。浏览器仅查看隔离演示。未使用真实 AI、未推送。
- 后续独立复核。上游无条件写保证，跨设备仍有竞态。未决且持续偏离目标时保持暂停。未验证真实回读时延、macOS 与新版发布包。增量老歌来源切换、完整兼容矩阵留 06、07。

### Session 13（2026-12-26）— P1 06、07 与独立复核遗留修复

- 修复 P0 独立复核移交的 4 项可靠性问题：`cli.py`/`workflow.py` 损坏与缺失快照直显原因（不再误报网络/API 错误）；`writeback.py` 先落库 `journal.record(op.key, "local")` 再置 `local=True` 杜绝状态分裂；只读核验精确区分 `still_source` / `third_order` / `cloud_drifted_after_verify` / `network_error` 并提供用户确认后显式解除暂停（`journal.dismiss()` + Web 冲突弹窗 + CLI `qmss recover --dismiss --operation`），绝不自动重试；旧版 v1 无归属快照在 Web/CLI 列表展示为「归属不明 · 仅只读查看」（写/还原仍 409 禁锁）。
- 实施 **06（增量插空与差异还原）**：`playlist_last_state` 安全增量新增 `song_pairs_json`（兼容旧库与多账号归档）；基线差异与巡检全面按 `(song_id, song_type)` 多重集与同类出现次序稳定配对（修复 `AB↔ABB` 漏计）；仅在 `incremental_insert` 模式默认保留云端当前老歌相对顺序（保留手机手调），存在冲突时在网页/CLI 预选 `current` 并支持一键切换 `history`；修复无基线跨位锁 `RuntimeError` 崩溃并支持无基线顶部新歌数与冲突锁位一键解除；撤销预览展示新增置顶/移除曲目清单与「已删除的歌曲无法找回」提示。
- 实施 **07（全面回归与兼容验证）**：新增 `tests/test_p1_reliability_and_regression.py` 覆盖 4 项复核修复、24 排列增量插空、12 组重复/同 ID 异类型还原、42 组规模×模式×循环+锁位矩阵、旧库双次升级幂等与旧版 SQL 回退可读性、旧客户端缺操作号、CLI 解析与演示沙盒一致路径；同步校准双语 README、`docs/CURRENT_STATE.md` 与 `ADR-028`。未访问真实账号、歌单或外部 AI，未推送；macOS 新包待 Mac 真机单独验证。


### 2026-12-26（渐进式架构重构 · 模块解耦与并行边界收口）
- 依据重构决策 B 与 P2 准备要求完成 6 步渐进式架构重构，外部功能与安全不变量保持 100% 稳定：
  1. 新建零外部依赖纯领域层 `domain.py`，切断 `sorting/`、`storage/` 对 `qqmusic/client.py` 的反向依赖（`qqmusic` 保留兼容重导出）；
  2. 将 983 行 `storage/cache.py` 拆分为 `storage/{schema,account_store,song_store,playlist_store}.py` 与 83 行 `SongCacheDB` 门面，隔离曲库查询优化区与账号归档核心区；
  3. 新建 `services/playlist_loader.py` 收口封面回填、歌单上下文装配、自定义拖拽评估、6 模式汇总、演示巡检与写回后上下文同步，精简 `web/routes/{playlists,sort,cache}.py`；
  4. 将 1,110 行 `workflow.py` 中的纯 Rich 渲染拆离至 `cli_views.py`，`workflow.py` 精简至 ~517 行；
  5. 将前端 `modals.js`（709 行）与 `app.js`（1,027 行）拆出 `proof_modal.js`、`queue_bar.js`、`track_table.js`，全部 11 个 ES 模块经 `node --check` 与隔离演示浏览器只读验收 0 报错；
  6. 新增 `tests/test_architecture_boundaries.py` 固化依赖方向与拆分模块单测，新增 `docs/MODULE_BOUNDARIES.md` 并同步更新 `CONTRIBUTING.md`、`docs/CURRENT_STATE.md` 与 `ADR-029`。本地验证全绿，仅本地提交，未推送。

### 2026-12-26（三路并行改进成果集成与共享模块收口）
- 汇总并集成「优化产品体验与交互」「优化性能与资源使用」「完善测试与工程规范」三路并行成果（三路文件零冲突），落实全部跨模块协调需求：
  1. **后端/CLI 与体验联动**：`web/routes/sort.py`、`workflow.py` 与 `cli_views.py` 透传 `provider_key` 到 `build_sort_proof_report` 并按五档 `verdict` / 覆盖率 / 原生估算说明渲染终端实证；CLI `qmss compare` 新增 `--loop/--no-loop` 统一口径与 `尾→首循环` 列；CLI 富化显式传入 `auth_scope` 与 `source_scope` 与 Web 保持一致隔离语义；修复集成测试暴露的 `sort_proof.py` 能量骤变 1→7 退步时仍将拆开旧相邻计为正面改善而误判为 `mixed` 的缺陷。
  2. **存储索引与曲库前端真分页**：`storage/schema.py` 增加 `idx_songs_native_updated_at` 与 `idx_songs_profile_provider` 只增索引，`storage/cache.py` 借助 `PRAGMA user_version = 3` 跳过已升级库重复建表/迁移检查（保留旧库升级前 WAL 备份）；`web/static/js/cache_view.js` 与 `index.html`/`app.js` 接入 `/api/cache/songs` `limit=100` + `offset` + `total_matched` 实现「加载更多」真分页，并清理旧版「歌单体检」残留文案。
  3. **集成测试与状态收口**：新增 `tests/test_ux_and_integration.py` 固化五档实证、统一口径 6 模式、跨模式新歌标记、CLI 视图、曲库分页与旧库升级索引契约；更新 `docs/CURRENT_STATE.md` 完整任务清单状态（已完成/部分完成/受阻/暂缓）与 `ADR-030`。`scripts/check_all.py`（267 项 pytest、Ruff、11 个 JS 模块语法、uv.lock 与隐私审计）全绿，隔离演示浏览器只读验收 0 报错；仅本地提交，未推送。

### 2026-12-26（独立审查 13 项返修）
- 依据独立审查报告与完成度核对清单修复 3 高 / 8 中 / 2 低：密钥与绑定地址同源读取（`config.py`）、每次发送前复核歌词并在设置变更时取消旧任务（`providers/send_policy.py`、两个提供方、`web/state.py`）、CLI/网页登录登出刷新共用短互斥区（`workflow._require_account`、`cli.py`、`web/state.py`）、回读失败如实提示与冲突确认标识（`services/writeback.py`、`web/routes/sort.py`、`modals.js`、`qmss recover --token`）、5 列兼容归档（`storage/{schema,account_store}.py`，`SCHEMA_VERSION=4`）、`ordered_identity` 巡检失效、手调保留增量来源、CLI 撤销脱敏、`scripts/release_guard.py` 发布复用校验、6 模式统一循环口径与「采用」透传、撤销预览歌单名/总数/全量展开、纯函数缓存键与提供方关闭。
- 新增 `tests/test_review_regressions.py`；仅调整 2 个旧测试以匹配新契约（解除暂停需携带所见冲突标识；曲库列表不再创建提供方），未删除或放宽断言。新增 ADR-031。未访问真实账号、歌单或外部 AI，仅本地提交，未推送。

### 2026-12-26（第 2 轮集成复核与资源生命周期收尾）
- 复核 `4b43b65` 全部 36 个返修文件及三处高关注区域（登录/登出/刷新 SQLite 短事务与钥匙串协同、`SCHEMA_VERSION=4` 5 列归档收窄迁移、`scripts/release_guard.py` 与 `release-package.yml` 发布复用校验），顺手收紧三处集成细节：
  1. `services/settings_service.py`（连通性探测）与 `workflow.py`（CLI `check-ai`/`sort`/`compare`/`proof`）补齐 `close_provider_quietly()`，防止 SDK 客户端未显式关闭；
  2. `services/playlist_service.py:enrich_playlist_tracks` 支持按需 `provider_factory` 懒构造，网页云端重载命中本地 AI 缓存时零创建 SDK 客户端；
  3. `web/static/js/modals.js:undoSnapshot` 在错误分支同步拦截已关闭弹窗的迟到响应。
- 在 `tests/test_ux_and_integration.py` 补齐连通性探测释放与懒构造提供方回归测试，`scripts/check_all.py`（295/295 pytest、Ruff、11 个 JS 模块语法、uv.lock 与隐私审计）全绿；仅本地提交，未推送。


### 2026-12-26 · 第二轮独立审查返修

- 接续未提交改动，对照 `17a2532` 复审的 3 高、5 中、2 低问题，修复配置并发保存、跨进程歌词授权、账号校验、歌单修订和类型、CLI 脱敏、核验弹窗、Gemini 释放与发布草稿提交绑定。详见 ADR-032 和 CURRENT_STATE。
- 新增 `services/account_service.py`、`services/privacy.py`、`tests/test_second_review.py` 和 `tests/recovery_modal.mjs`。旧测试补齐假钥匙串和按类型抓取，验证未绑定的环境密钥失效及显式绑定后的正常读取。双语说明补充密钥绑定、歌词开关及解除暂停参数。
- `scripts/check_all.py` 通过，pytest 从 295 增至 317 项。Kettu 离线演示验证设置及只读巡检。未访问真实账号、歌单写入或外部 AI。仅本地提交，后续重新集成、独立审查并验收本版双平台包和远端流程。

### 2026-12-26（第 3 轮集成复核与 CI/隐私审计一致性收口）
- 复核 `82c084a` 全部 42 个返修文件（`services/account_service.py`、`services/privacy.py`、`storage/playlist_store.py` v5、`services/settings_service.py` 文件锁、同 ID 异类型分轨、Gemini 双端关闭、迟到核验弹窗与 `scripts/release_guard.py` 草稿标签校验），确认 `.env.lock` 已被 `.gitignore` 与隐私规则覆盖且无残留调试输出。
- 顺手对齐两处工程门禁细节：`scripts/audit_privacy.py` 将 `.mjs` 纳入正文隐私扫描范围；`.github/workflows/{ci,macos-ci,release-package}.yml` 的 Node 校验步骤同步执行 `node tests/recovery_modal.mjs` 与 `scripts/check_all.py` 保持一致；同步 `docs/CURRENT_STATE.md` 任务清单测试数（317 项）。`scripts/check_all.py` 全绿，仅本地提交，未推送。

### 2026-12-26 · 第三轮回归与遗漏修复

- 基于 `b5f1686` 复现审查反例。首批新增 25 项有 24 项失败。最终 `tests/test_third_review.py` 36 项，另补 CLI 二次漂移和 Node 模拟确认后刷新，保留原有断言。全量 353 项 pytest，Ruff、Node、锁文件与隐私审计见一键全检。
- 配置键按 dotenv 解析整组覆盖，回读后替换，拦截无版本表单。临时文件清理失败和强制入索引用独立临时仓库验证。短事务读取歌单，逐发送核对授权、账号、修订。切号重试和读取期间关再开均停止。异类型并发占用、共享客户端释放和锁位可行性加入回归。目录失效、顶部数清除、演示隔离、CLI 差异、旧库升级备份与回退见 ADR-033 和双语 README。
- 浏览器离线演示切换两张 12 首歌单，从点击捕获到标题更新后下一帧。首轮 1366×854 首次 86.5 ms，后四次 23.2～29.7 ms。最后复测实际视口 1366×2356，首次 50.3 ms（/load 37.5 ms），后四次 28.6～31.2 ms。检查变动、打开设置和换单未见控制台报错。未点击写回或还原。
- TestClient 每轮临时库、假云端、新曲目、原生模式，强制刷新原生和画像后再走内存。预热 1 次，5 次取各阶段中位数。10 / 40 首冷载总计 206.0 / 629.8 ms，模拟详情均低于 0.01 ms，特征处理 145.9 / 549.8 ms（含原生规则画像 11.0 / 10.0 ms），上下文和矩阵 2.2 / 3.5 ms，排序 0.5 / 20.4 ms，生成确认预览 12.8 / 13.7 ms。内存加载 26.4 / 27.7 ms。各段未覆盖全部框架、会话和数据库开销。冷载主要耗在逐曲特征处理及本地校验。口径与此前仅测服务函数不同，无真实限速或外部 AI，不能推断线上等待时间。
- 保持本地提交，待重新集成、重建 Windows 与 macOS 包并独立复核。未访问真实歌单、外部 AI 或远端发布。

### 2026-12-26 · 第四轮回归与遗漏修复

- 首批 20 个离线反例在 `e719446` 上失败。第四轮正式回归 39 项，另有 Node 撤销取消、登记中断后首次核验。适配已有测试客户端，使常规请求携带目录与源序版本，继续以原始 TestClient 验证缺版本和旧版本拒绝。
- `config.py`、`web/state.py`、加载、排序与补全路由绑定设置快照、账号和歌单。SQLite v6 在保留旧操作的同时按歌单身份隔离未决，原生行触发器保护异步回填。CLI 基线、目录变化、解除冲突和撤销核验问题见 ADR-034。
- 首次全量回归发现触发器冲突、旧版原生缓存读取及部分向量更新等失败。修正后保留原断言。浏览器发现演示巡检漏发目录版本，补测后只读巡检和 +2 队列正常。最终 `scripts/check_all.py` 通过，392 项 pytest 用时 60.30 秒。隔离副本离线严格安装 79 包无差异。未测试真实账号歌单、外部 AI、macOS 或远端发布。
- 从暂存树单独导出构建副本，源码、脚本及依赖文件共 84 个在换行符归一后相同。Wheel 79 项与 Windows x64 ZIP 746 项通过 CRC 和私有文件抽查，冻结程序离线演示 12 首 0.564 → 0.662，实证及比较通过。ZIP 86,833,231 字节，SHA256 `1b348813a4490e354e8b4f6b97996d6d440a4665a8fc082f34fa2027978733ea` 与旁文件一致。仍有既有 PyInstaller 可选模块警告，包仅作本地测试。

### 2026-12-26 · 第五轮回归与遗漏修复

基于 `d28468c` 按审查编号修复 10 项。配置保存后按启动规则回读，曲库按所见范围补全，逐批及重试前检查输入。共享分析按输入版本去重，迟到结果在事务中复核授权后才写入。写前漂移使旧详情过期，预览绑定分析上下文和操作号，队列只在同一目录与会话中续开下一单预览。修订双语还原说明，见 ADR-035。

首批新增用例修前 25/26 失败。首次全量发现清密钥空值与校准后缺重新加载，统一空值并按网页流程复测。最终 431 项 pytest、Ruff、Node、隐私和锁检查通过。离线浏览器巡检、队列、换模式和曲库范围通过。合成 40 首最慢排序中位 68.07 ms，后续关注。新提交待集成、独审及平台复验。未测试真实服务，不推送。

### 2026-12-26 · 第六轮回归与遗漏修复

基于 `a3351aa` 修复 9 项。共享写回执行器核对登记、限速后和核验收尾的修订，巡检强制读取过期详情。目录切换清除旧引擎选择，曲库补全逐批检查类型及账号归属。共享任务检查有效等待者，预览检查原生代次，版本标签单独补写。见 ADR-036。

首批离线反例暴露并发、缓存及授权问题。修正限速测试的假服务绑定。新增设置用例起初误用了默认配置路径，已改用显式临时文件，并在通用夹具中隔离默认路径。首次全量 454 项通过、1 项旧库本地查看失败，补兼容后 471 项全过。Ruff、Node、隐私、离线锁和只读演示通过。同环境交替复测 42 组，40 首最慢模式中位耗时未复现此前幅度的增长，矩阵和增量耗时仍有差异。待同提交构建、集成和独审，未测试真实账号或外部 AI，未推送。

### 2026-12-26 · 第七轮审查返修

`5613ec6` 的引擎版本由各歌单共用，单靠该版本无法区分临时选择的目标。修正 `api.js`、`app.js` 和 `settings.js` 中的选择、重置和发送检查。双语 README 图示补充最多 4 个关联歌单标题和开启时最多 140 字歌词片段。排序与写回未改。

`tests/playlist_provider.mjs` 驱动实际页面模块，`tests/test_playlist_provider.py` 将请求交给临时库、正式路由与模拟 SDK。修前手选下一单触发 1 次模拟调用。修后手选、跳过、成功续开和同值保存共 0 次，主动重选 1 次。原跨窗口及队列测试保留。全检 472 项通过，本机配置指纹不变。Kettu 沙盒仅只读预览，未访问真实歌单或外部 AI。待重新集成与独审，未推送。

### 2026-12-26 · 第八轮改进交付报告

对照原评估、审批单、`67e2b11..f5fa95f` 和第八轮回归及独审证据，汇总 15 项状态与升级、恢复方法。全量 472 项及 Windows 冒烟沿用同提交记录。报告阶段重新核对留存 ZIP 与 wheel 的校验值、归档完整性和 `api.js`、`app.js`、`settings.js`，仅更新两份交接文档。macOS、真实云端和远端发布未验，兼容服务缓存与钥匙串换代风险仍保留。未推送。

### 2026-12-26 · 最终成果验收材料

复核 `f5fa95f` 的 ZIP、wheel、校验文件和三份引擎脚本。四个测试模块共 106 项通过，计入原有 472 项。只读演示验证同单保留临时引擎、进入新歌队列恢复默认，以及两首新歌预览和取消。1280 像素下曲目表内约 30 像素横滚，暂记为显示限制。演示已关闭。仅更新状态与本日志，待用户试用审核，未改业务代码、推送或发布。

### 2026-12-26 · v0.2.0 发布准备

用户亲测确认并授权推送。同步项目版本和锁文件，macOS 源码启动器改读项目版本并补充断言。双语 README 与发布流程接入 `docs/releases/v0.2.0.md`。本地 472 项测试、Ruff、JS、Node、离线锁检查、隐私审计及 wheel 构建校验通过。双平台成品及发布状态见对应标签的 GitHub Actions 记录。

主分支首次 CI 在四个环境中均有两项帮助文本断言失败。强制终端样式后复现，修正 `test_p1_reliability_and_regression.py` 和 `test_ux_and_integration.py` 的 ANSI 处理，保留所有参数检查。
