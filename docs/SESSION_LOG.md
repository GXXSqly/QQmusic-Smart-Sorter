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
- **交付验证**：新增 `tests/test_session6.py`，全量 `pytest` **49/49 全绿**、`ruff check src tests scripts` **0 告警**、`scripts/audit_privacy.py` **0 泄露**；随后应用户真机反馈将「排序实证对比」6 项卡片与邻接标签全面口语化并补齐 `?` 悬停解释、重拍新版无隐私截图，清洗历史提交中的个人邮箱为 GitHub `noreply` 隐私邮箱，创建私有仓库 `GXXSqly/QQmusic-Smart-Sorter`（Private）并永久刻入“用户亲测确认后再 `git push`”铁律（`ADR-022`）。
