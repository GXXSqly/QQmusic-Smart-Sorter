# 架构与产品决策记录（ADR Log）

> 记录项目历史上每一项重要决策的**结论、理由以及被否决的替代方案**。后续会话（第 3、第 4……第 N 个会话）在修改架构、算法、依赖或 UI 前，请先核对本清单，避免反复推翻已定方案或重提被否决的路线。

---

### ADR-001：锁定 QQ 音乐原生 `SeqSonglist` 原地重排为主写回路径
- **日期 / 会话**：2026-12-09 / Session 1–2
- **决策**：采用 `L-1124/QQMusicApi` (`qqmusic-api-python >= 0.9.0`) 的 `songlist.reorder_songs` (`PlaylistDetailWrite.SeqSonglist`) 实现**原地重排**。
- **依据**：Phase 0 在隔离临时测试歌单（8 首）端到端真机验真通过，回读 8/8 精确一致且官方 App 同步可见；保留原歌单 ID、封面与收藏关系。
- **被否决方案**：镜像歌单降级方案（`原歌单名 [Smart]`，暂不需要）与危险的“删光重加”（易丢歌、破坏收藏）。

### ADR-002：采用“AI 打标 + 数学确定性排序”分层架构
- **日期 / 会话**：2026-12-09 / Session 1
- **决策**：LLM 仅负责批量输出结构化音乐画像与语义向量（并永久缓存）；全局曲序完全由本地确定性数学算法计算。
- **依据**：彻底杜绝 LLM 直接排歌单导致的漏歌、重复、幻觉和长列表退化，同时让切换 7 种模式、锁位与拖拽重算都在毫秒级零成本完成。

### ADR-003：采用路线 2（BYOK 自带 API Key）+ 无 Key 原生兜底
- **日期 / 会话**：2026-12-09 / Session 1
- **决策**：默认优先支持 `google-genai`（AI Studio + Vertex AI 双模式），同时通过统一 Provider 抽象层兼容 OpenAI 兼容端点（DeepSeek / OpenAI / Qwen / Ollama / 本地 Strata）与 `native_only` 无 Key 基础模式。
- **被否决方案**：① 强绑本地 16GB 内存跑 Strata 全库打标（内存紧绷易换页且小量化档音乐知识覆盖弱，改为可选备用）；② 仅做 Antigravity 内部专用 MCP 而不支持独立运行（不利于日常双击使用与未来开源）。

### ADR-004：默认模型升级为 `gemini-4-neon`（`thinking_level=LOW`）+ `gemini-embedding-2`
- **日期 / 会话**：2026-12-09 / Session 2
- **决策**：弃用旧的 `gemini-2.5-flash` / `gemini-embedding-001`，默认使用 `gemini-4-neon`（结构化 JSON 打标，配置 `LOW` 思考档位兼顾精度与速度）与 `gemini-embedding-2`（768 维多模态向量模型）。

### ADR-005：项目命名与 GPL-3.0 开源合规边界
- **日期 / 会话**：2026-12-09 / Session 1
- **决策**：仓库/目录名 `QQmusic-Smart-Sorter`，Python 包名 `qqmusic_smart_sorter`，开源协议 **GPL-3.0**（与上游 `L-1124/QQMusicApi` 对齐）。
- **红线**：绝不包含音频下载、VIP 破解或音频直链暴露；纯本地运行，凭证仅存 OS 钥匙串。

### ADR-006：版本识别禁用 `song.ov`，且 Remix/不插电/伴奏严禁匹配专辑名
- **日期 / 会话**：2026-12-09 ~ 12-10 / Session 2
- **决策**：
  1. 实测 QQ 音乐 `song.ov` 对大量正版原唱也返回 `0`，彻底忽略该字段；
  2. 版本细分为 8 类（原唱、原唱 Live、翻唱 Live、原唱合唱 Live、翻唱、Remix、不插电、伴奏），由 Gemini 世界知识与元规则共同识别；
  3. `remix` / `acoustic` / `instrumental` 严格仅匹配 `title + subtitle`，避免原唱挂在 `Remixes` 单曲 EP 下被误判（真实案例：Kesha《TiK ToK》）。

### ADR-007：Web UI 默认端口 `8799`（带自动顺延）且严格仅监听 `127.0.0.1`
- **日期 / 会话**：2026-12-09 / Session 2
- **决策**：默认端口从 `8765` 改为 `8799`（因本机 `8765` 已被其他应用占用），并在启动时自动扫描 `port..port+19` 寻找空闲端口。

### ADR-008：持久化设备指纹 + 常驻长连接 + SQLite/内存二级缓存 + 时间戳指纹巡检
- **日期 / 会话**：2026-12-10 / Session 2
- **决策**：
  1. 全链路传入 `data/qqmusic_device.json` 持久化 QIMEI / AndroidSession，消除 ~9 秒冷建连；
  2. Web 后端复用单一常驻 `SafeQQMusicClient`；
  3. SQLite 新增 `playlist_catalog` 和 `playlist_tracks_cache`，F5 刷新 <30 ms、重开歌单 <40 ms；
  4. 巡检利用 `list_created_playlists()` 自带的 `(songnum, update_time)` 做指纹秒筛，0 请求跳过未改动歌单；
  5. 写回前依然强制实时拉取云端校验，安全底线零妥协。

### ADR-009：排序算法改为精确 $O(1)$ 边界增量计算（数学结果 100% 等价）
- **日期 / 会话**：2026-12-10 / Session 2
- **决策**：将 `smooth_flow` 的 2-Opt / Or-Opt 与能量曲线目标函数改写为纯 Python 列表索引 + $O(1)$ 增量差，并在 `LoadedPlaylistContext` 缓存排序结果。36 首曲目耗时从 534 ms 降至 32 ms，顺滑度得分精确到 4 位小数完全不变。

### ADR-010：Web UI 定稿为“暖燕麦奶咖 + 暖米象牙编辑室风格”
- **日期 / 会话**：2026-12-09 ~ 12-10 / Session 2
- **决策**：
  - 确定暖燕麦画布 `#ebe6dc` + 暖米象牙白卡片/表格 `#faf7f0` + 暖象牙香槟头卡 `#fbf8f1 → #f5efe2` + 深森绿主焦指标卡；
  - 保留 2×2 真实专辑封面拼图与 42×42 单曲专辑封面；
  - `★ 原唱` 徽章用**暖香槟金**（严禁灰色）；`新歌` 徽章用**深赤陶暖陶土 `#b54522`**（严禁冷蓝色，且不与暖金撞色）；
  - 隐藏 `dir:XX` 内部编号，移除重复「已缓存」与右侧「云端刷新」按钮，统一收口到左侧「同步云端 & 检查新歌」。
- **被否决方案**：① 初版黑底暗色模式；② 白底套白卡过白表格风；③ 苹果冷瓷灰/纯冷白风格（曾试做并被用户明确要求回滚，仅保留其中的真实专辑封面特性）。

### ADR-011：项目正式 Logo 定稿为“高定全透明水晶亚克力智能理歌磁带”
- **日期 / 会话**：2026-12-10 / Session 2
- **决策**：定稿 `assets/app_icon.png` / `assets/app_icon.ico`（全透明水晶磁带壳 + 深森绿铭牌 + 7 柱自然起伏情绪波浪叠加香槟金丝滑曲线 + `✦ ↑↓` 排序标 + 暖铜/墨绿双卷轴）。
- **被否决方案**：① 绿底金音符（太俗套）；② 极简黑胶转盘机（与桌面 `FocusStage` 圆形图标撞脸）；③ 黑胶封套（偏素像文件夹）；④ 抽象滑块卡带（首眼不易看懂）；⑤ 单调递增阶梯柱（不符合真实情绪曲线的有机起伏）。

### ADR-012：抽离共享 `services/` 业务层并实行零构建模块化前后端拆分
- **日期 / 会话**：2026-12-10 / Session 4
- **决策**：
  1. 新建 `services/`（`models.py`、`health.py`、`playlist_service.py`、`qr_session.py`），统一承载 CLI 与 Web 的歌单富化、时间戳指纹巡检、只读健康体检、四道安全锁写回、快照还原与旧缓存增量补全，彻底消除两端逻辑分叉；
  2. 将 `web/app.py` 拆为 `state.py` / `schemas.py` / `serializers.py` 与 `routes/{auth,playlists,sort,cache}.py`；
  3. 将 `web/static/index.html` 拆为 `index.html` + `styles.css` + 6 个浏览器原生 ES 模块（`js/*.js`），继续保持零 npm / 零构建工具链、低内存秒启与 `/static/` `Cache-Control: no-cache`。
- **被否决方案**：引入 React/Vite/Node 前端构建流水线（对纯本地单机工具过重，破坏“Python 环境直接安装即跑”的简洁体验）。

### ADR-013：网页端内置扫码登录采用后台 `asyncio.Task` 会话管理器
- **日期 / 会话**：2026-12-10 / Session 4
- **决策**：新增 `WebQRAuthManager`（`services/qr_session.py`），每次扫码开启独立短生命周期 `qqmusic_api.Client` 与后台轮询任务，前端通过轻量 `GET /api/auth/qr/{session_id}` 毫秒级轮询内存状态；扫码完成后直接加密写入 OS 钥匙串并热刷新 `StudioState` 客户端，浏览器绝不接触原始 `musickey`/Cookie。
- **依据**：微信通道 `check_qrcode` 是长达 35 秒的阻塞式长轮询，手机 App 通道是异步流生成器；采用后台任务驱动可同时无阻塞支持三通道且随时支持切换标签/关闭弹窗即时取消。
- **被否决方案**：在 HTTP 轮询接口里直接同步调用 `check_qrcode()`（会导致微信通道阻塞请求 35 秒，且无法适配手机 App 流式通道）。

### ADR-014：降级抓取隔离永久缓存 + 旧缓存按需增量补全 `detected_version`
- **日期 / 会话**：2026-12-10 / Session 4
- **决策**：
  1. `fetch_song_native_features` 区分“官方确无数据”与“核心接口/网络/限流异常”，异常时标记 `fetch_degraded=True`，`SongCacheDB.upsert_native` 及 AI 画像写入默认跳过降级条目，防止瞬时故障永久污染本地缓存；鉴权过期异常立即上抛不吞错；
  2. 保持 `provider.cache_key` 稳定不强行作废既有缓存，通过 `SongMusicProfile.needs_version_backfill` 精确识别缺少 `detected_version` 的历史条目，提供 Web 一键按钮与 CLI `qmss cache --backfill-versions` 按需增量补全。
- **被否决方案**：修改 `cache_key` 版本后缀强制全库作废重算（浪费用户额度且无法按需控制）。

### ADR-015：面向普通用户的目标发行平台锁定为 Windows + macOS
- **日期 / 会话**：2026-12-10 / Session 4
- **决策**：产品发布、一键启动脚本、安装指南与桌面打包仅面向 **Windows** 与 **macOS** 两大主流桌面平台，暂不对 Linux 做专门适配、文档维护或打包投入（底层 Python 代码本身仍保留跨平台兼容性）。
- **依据**：QQ 音乐桌面端与目标个人听歌用户基本为 Windows 或 macOS，聚焦双平台可显著降低开源维护与打包测试成本。

### ADR-016：采用「无黑框独立应用窗口 + 心跳关窗自动退出（含休眠防误杀）」而非重型 Electron 打包
- **日期 / 会话**：2026-12-10 / Session 4
- **决策**：
  1. 桌面体验采用“无控制台后台启动（Windows `pythonw.exe` / macOS `.app`）+ 独立应用窗口（优先 Edge/Chrome `--app` 无地址栏窗口，兜底默认浏览器）”，兼顾原生独立 App 体感与 <100MB 超轻内存；
  2. 引入带休眠唤醒保护的标签页心跳机制：所有窗口关闭宽限 12~15 秒后后端自动退出（刷新或休眠唤醒不误杀），同时为云端读写补齐休眠后长连接自愈；
  3. 开源信任红线：拒绝闭源黑盒 Electron 重包，坚持源码透明、仅监听 `127.0.0.1`、可选发版包仅通过公开 GitHub Actions 流水线构建。

### ADR-017：「我喜欢」（`dirid=201`）全面开放 4 道安全锁排序与原地写回（删除仍永久禁止）
- **日期 / 会话**：2026-12-10 / Session 5（经用户最新版 QQ 音乐手机 App 真机核实修订）
- **决策**：
  1. 全面开放「我喜欢」（`dirid=201`）的智能排序、新歌巡检、队列插空与受 4 道安全锁保护的 `SeqSonglist` 原地写回（在确认写回弹窗附带红心收藏安全提示；`tid=0` 时读路径兜底 `user.get_fav_song`）；
  2. 永久保持删除硬护栏（`validate_test_playlist_deletion` 严禁删除 `dirid=201`）；
  3. 针对「我喜欢」可能包含上百首歌曲的特点：超过 80 首的未缓存歌单首次加载弹出友好确认；`smooth_flow` 在 `n > 50` 时自动启用均匀采样多起点（24 起点）+ 迭代上限保护，防止大歌单卡顿。
- **依据**：经用户最新版 QQ 音乐手机 App 真机核实，「我喜欢」已支持手动拖动排序，且上游 `L-1124/QQMusicApi` PR #307 的 `reorder_songs` (`SeqSonglist`) 接口文档明确支持 `dirid=201`；先前误判源于网络陈旧攻略，已及时纠正。
- **被否决方案**：一刀切把 `dirid=201` 锁死为只读（剥夺用户整理「我喜欢」红心歌单的核心诉求）。

### ADR-018：网页端设置弹窗脱敏读写 `.env` + 内存热更新
- **日期 / 会话**：2026-12-10 / Session 5
- **决策**：网页设置接口 `GET /api/settings` 永不回传明文 `GEMINI_API_KEY` / `QMSS_OPENAI_API_KEY`（仅返回脱敏掩码）；`PUT /api/settings` 校验注入风险后以临时文件 + `os.replace` 原子写回 `.env`（保留注释与无关字段，空白密钥不覆盖旧密钥），并立即热更新 `StudioState.settings` 与所有动态读取路由。
- **被否决方案**：在前端直接明文回显 API Key 或另建一套与 `.env` 分裂的配置数据库（违背单点配置与密钥最小暴露原则）。

### ADR-019：采用「默认浏览器 + WebSocket 持久保活 + 零黑框秒启」，移除低价值 `y.qq.com` 外链，并为循环模式默认开启尾→首闭环衔接
- **日期 / 会话**：2026-12-10 / Session 5（真机实测迭代）
- **决策**：
  1. **WebSocket 持久保活替代 `setInterval` 轮询**：实测 Edge/Chromium 会在窗口退到后台满 5 分钟后触发定时器节流/冻结，导致纯轮询心跳误杀后台服务并引发后续扫码 `Failed to fetch`；改用持久 WebSocket（`/api/lifecycle/ws`）后，后台最小化永不误杀、真关页毫秒感知，14 秒宽限优雅退出；
  2. **默认走系统默认浏览器新标签页 + 0.8s 冷启 + 0ms 零黑框**：相比强行拉起 Edge `--app` 窗口，默认浏览器启动更快、零额外浏览器进程内存且符合日常使用习惯（仍保留 `--app` 可选参数）；通过 `bind()` 瞬时端口检测、`studio_runtime.json` 与 `scikit-learn` 全懒加载将冷启动从 ~4.6s 降至 0.84s，Windows 快捷方式直指 `pythonw.exe` 实现 0ms 黑框；
  3. **移除 `y.qq.com` 曲目外链**：多数绿钻/VIP 用户在 QQ 音乐桌面端或手机 App 听歌、网页版未登录导致 VIP 曲目无法完整播放，跳转反而打断体验，果断精简移除保持界面极致干净；
  4. **列表循环尾→首闭环衔接（`#N → #1`）**：面向最常见的单歌单循环听歌场景，为 `smooth_flow` / `style_blocks` / `smart_shuffle` / `incremental_insert` 默认开启闭环优化（将 `#N → #1` 纳入精确 $O(1)$ 局部搜索与 DP），线性曲线模式默认保持开路，并在 UI 提供一键切换与尾→首循环接缝分展示。
- **被否决方案**：① 继续用 4s `setInterval` HTTP 轮询保活（无法抵御 Chromium 5 分钟后台节流）；② 强制拉起 Edge `--app` 作为默认入口；③ 保留未登录无法试听 VIP 歌曲的 `y.qq.com` 外链图标。

### ADR-020：废除说教式「歌单体检」，升级为非循环论证的「排序实证对比」（Session 6 已落地）
- **日期 / 会话**：2026-12-10 / Session 5 拍板，Session 6 全面落地
- **决策**：彻底移除旧版「歌单体检」（`services/health.py`、`/health` 接口、`qmss health` 与健康评级/非原唱扣分/同 `song_id` 伪重复检查），升级为 `services/sort_proof.py` + `POST /api/playlists/{dirid}/proof` + `qmss proof` + 前端「排序前后实证对比」弹窗：实时针对当前预览顺序（含手动锁位、闭环开关与拖拽微调）输出 **6 项独立外部客观指标**、**排前最跳戏 Top 3 非重叠硬切 vs 排后新邻接**，以及仅在检出时展示的 **0 存在感跨专辑同名重复中性提醒**。
- **依据**：单纯展示自创融合分数 `S(i, j)` 上涨属于循环论证，缺乏独立说服力；而旧版体检把翻唱/Live 当作“不健康扣分项”带有不合理价值偏见且与中栏「曲目版本构成」重复。
- **被否决方案**：保留旧版 4 项打分式「歌单体检」或同时维护新旧两套冗余接口。

### ADR-021：离线基准验证保持 `40/30/20/10` 四路权重，开源发布强制纳入零隐私演示截图与 CI 隐私审计门禁
- **日期 / 会话**：2026-12-10 / Session 6
- **决策**：
  1. 维持融合相似度默认权重 `40% 语义向量 / 30% 属性+倍频BPM / 20% 官方图谱 / 10% 语种年代版本`（经 3 个真实多语种/跨曲风缓存歌单 91 首离线盲测验证，该权重在能量平滑、语种凝聚与官方图谱共现三者间处于均衡帕累托前沿，显著优于纯向量 `100/0/0/0`）；
  2. 公开文档截图全部通过独立临时沙盒演示库 + 离线 SVG 专辑封面生成（绝不截取真实用户私人歌单或登录 `musicid`）；
  3. 将 `scripts/audit_privacy.py` 纳入 Windows + macOS GitHub Actions CI 与单元测试，每次提交自动拦截 API Key、真实本机路径与敏感运行时文件。
- **被否决方案**：① 为单一指标（如纯图谱命中率）牺牲相邻能量平滑度而盲目改权重；② 直接截取开发者真实私密歌单打码后放进公开 README。

### ADR-022：GitHub 私有先行、隐私 `noreply` 提交身份与“用户亲测确认后再 push”远程推送红线
- **日期 / 会话**：2026-12-11 / Session 6
- **决策**：
  1. 首次创建 GitHub 仓库 `GXXSqly/QQmusic-Smart-Sorter` 时严格设为 **Private（私有）**，待用户全面核查后再由用户决定开放 Public；
  2. 本仓库 Git 局部配置固定使用 GitHub 官方隐私邮箱 `156073991+GXXSqly@users.noreply.github.com`，并清洗本地未推送提交历史中的个人 QQ 邮箱，确保未来公开时 Git 历史零个人邮箱泄露；
  3. **长期执行铁律**：此后所有新功能、优化或 Bug 修复一律只在本地开发、测试与提交，**严禁在未经用户亲自实测并明确确认“没问题可以推”之前执行 `git push`**。
- **依据**：防止未经过真机听感与功能验证的半成品或潜在隐私信息被过早推送到远程主分支。

### ADR-023：内置零账号离线沙盒 `qmss ui --demo` 与闭环排序「自然簇界开篇」旋转规则
- **日期 / 会话**：2026-12-11 / Session 7
- **决策**：
  1. **一等公民零账号体验沙盒（`qmss ui --demo`）**：新增 `services/demo_sandbox.py` 与 `create_demo_web_app()`，每次启动在临时隔离目录生成独立 SQLite、JSON 快照与离线 SVG 专辑封面（退出自动清理），严禁读写本机真实 `data/`、`snapshots/`、`.env` 或系统钥匙串；`launcher.py` 按 `demo_mode` 区分运行实例，避免演示模式与正式理歌台互相劫持端口；
  2. **主打 100% 真实纯国语爆剧 OST 涌现聚类自证（反作弊与反编造红线）**：放弃初版跨中/日/韩 4 语种合成数据（跨语种天然易分且不贴合普通听众歌单），改为选取近几年 4 部高传唱度纯国语大爆剧（《长相思》《去有风的地方》《难哄》《庆余年》各 3 首共 12 首），全部实时采自 QQ 音乐公开曲库原生信号与 `gemini-4-neon` + 768 维 `gemini-embedding-2` 真实推理结果（固化于 `services/demo_ost_real_data.json` 并剥离版权歌词），绝不手工编造数据或写死分剧规则；同时在 `README.md` 专辟「为什么在本机扫码登录是安全的？（原理全公开）」章节，用架构流向图 + 源码可审计路径讲清 `127.0.0.1` 直连、钥匙串三不外传与只读四锁原理；
  3. **闭环开篇不拆簇（`_rotate_cycle_for_opening` 优化）**：将闭环 `smooth_flow` 的线性展示起点从“最强单边（必把最紧密曲风簇拦腰切到首尾两端）”升级为“优先落在真实跨簇边界中衔接最顺滑的桥接处”，在严格保持闭环总顺滑度与最弱接缝数学等价的前提下，确保每个内聚风格段落自上而下 100% 完整连贯且 `#N → #1` 循环接缝顺滑。
- **被否决方案**：① 仅用静态伪数据前端页面演示（无法用真实算法响应切模式、拖拽与实证对比）；② 在演示模式中向真实 `data/` 或 `.env` 写入示例数据（存在污染用户真实数据风险）；③ 用跨 4 种语种的合成曲目做主展示（存在语言捷径与脱离真实听歌场景的问题）。

### ADR-024：`gemini-embedding-2` 多模态批量请求必须显式包装 `types.Content`
- **日期 / 会话**：2026-12-11 / Session 7
- **决策**：在 `src/qqmusic_smart_sorter/providers/gemini.py` 的 `embed_texts()` 中，对多文本批处理统一使用 `[types.Content(parts=[types.Part.from_text(text=t)]) for t in batch_texts]` 替代裸 `list[str]` 传参；若响应向量条数仍不等于批大小（发生意外折叠），自动降级逐条补全并记日志，纳入 `tests/test_session7.py` 回归护栏。
- **依据**：实测多模态向量模型 `gemini-embedding-2` 接收裸 `list[str]` 时会将其视为单条多段输入并折叠为 1 条综合向量，进而导致上层因长度不匹配静默丢弃整批 768 维语义向量（回退为纯文本 TF-IDF）；显式包装 `types.Content` 后稳定返回逐首独立的 768 维真实向量。

### ADR-025：Windows / macOS 免装 Python 一键包采用 PyInstaller `--onedir --windowed` + 分平台可写路径 + 首次零 Key 兜底
- **日期 / 会话**：2026-12-11 / Session 8
- **决策**：
  1. 放弃 `--onefile`（每次冷启动解压 ~100MB 至 `%TEMP%` 耗时 5~12 秒且易触发杀软误报），统一采用 PyInstaller `--onedir --windowed`，内部构建名使用纯 ASCII `QQMusicSmartSorter`（规避 GitHub Actions 英文 Windows CP1252 编码问题），外层成品与图标重命名为中文 `QQ音乐智能理歌台.exe` / `QQ 音乐智能理歌台.app`，Release 压缩包保持 ASCII 命名（`QQMusicSmartSorter-v<ver>-Windows-x64.zip` / `macOS-arm64.dmg` + `.sha256`）避免 GitHub 下载链接丢失中文名；
  2. 显式传入 `--copy-metadata keyring` 及分平台 `keyring.backends.{Windows,macOS}`，确保冻结态 `importlib.metadata.entry_points()` 完整发现系统钥匙串后端；
  3. 通过 `runtime_paths.py` 分平台治理可写运行目录：macOS `.app` 强制落盘 `~/Library/Application Support/QQmusic-Smart-Sorter`（防 `/Applications` 只读崩溃且升级保留数据）；Windows 便携目录可写时就地保存、只读目录退回 `%LOCALAPPDATA%\QQmusic-Smart-Sorter`；源码模式维持 `Path.cwd()` 零破坏兼容；
  4. 冻结态首次启动若无 `.env` 且未设任何 API Key 环境变量，自动默认进入 `native_only`（无 Key 原生模式），保证小白下载双击扫码即可直接排歌，随时可在网页右上角无缝切入 Gemini / OpenAI 兼容模型；同时提供仅补向量不重跑大模型打标的 `refresh_missing_embeddings`（CLI `--backfill-embeddings` + 网页一键按钮）。
- **被否决方案**：① PyInstaller `--onefile` 单文件解压模式；② 在冻结 macOS `.app` 内直接写当前工作目录或 `.app/Contents/MacOS`（会触发只读权限崩溃）。

---

*（后续新会话请按 `ADR-026`、`ADR-027`… 顺序在此追加新决策。）*

### ADR-026 同步与撤销只执行已确认的曲序

- **决定** 在 SQLite 持久化操作号、账号与会话代次、歌单身份、源序和目标（含类型、重复序号）、参数、状态及快照引用。同库按账号和歌单使用进程锁与未决唯一索引。网络操作不占数据库事务。先独立备份、登记待核验，再发出重排。回读一致后短事务合存目录、曲目、基线和结果。
- **理由** 相同索引在曲序改变后含义不同。发送后超时无法据此判断云端是否落地。切回同账号也不能重新接受旧响应。
- **否决** 根据当前数组重解索引、超时自动重发、先更新基线再写详情。互斥仅覆盖同库新版客户端，其他设备在最后一次检查之后仍可能改序。

### ADR-027 按服务地址绑定密钥，按用户设置过滤歌词

- **决定** 兼容端点的密钥绑定协议、主机、有效端口和区分大小写的服务路径。草稿、持久配置与运行时共用判定。歌词默认打开，关闭后不抓取、不向 AI 传递已有片段，公共缓存保留。上游异常使用安全摘要。
- **理由** 空白输入仅能表达同址保留。关闭抓取后仍有本地旧片段，需在交给提供方之前过滤。
- **否决** 跨地址继承密钥、只在下载时检查歌词开关、清空共享曲库、直接回显上游响应体。

### ADR-028：增量插空默认保留云端当前老歌顺序、按二元组配对与冲突显式解除暂停

- **日期 / 会话**：2026-12-26 / Session 13
- **决定**：
  1. 仅在 `incremental_insert`（增量精准插空）模式下，应用层（Web / CLI / Demo）默认 `incremental_order_source="current"`，优先保留 QQ 音乐云端最新的老歌相对顺序（保留手机手调），只为新歌找位置；当与上次整理历史顺序存在冲突时，前端预选当前顺序并提供一键切换「沿用上次整理顺序」（CLI 提供 `--base-order current|history`）。其余 6 种排序模式与打开歌单时的默认模式保持不变；低层 `sort_playlist()` 默认参数继续向后兼容。
  2. 本地基线表 `playlist_last_state` 增量新增 `song_pairs_json` 列持久化 `(song_id, song_type)`，新增/移除计数与增量配对改用多重集计次与同类出现次序稳定配对（修复 `AB↔ABB` 漏计）；旧版仅含 ID 的基线在遇到同 ID 异类型曲目时标为 `baseline_ambiguous` 并保留原记录，提示重建基线。无基线跨位锁位不再抛出 `RuntimeError`，而是遵守锁位并提示冲突锁位可一键解除。
  3. 写回与恢复严格在 `journal.record(op.key, "local")` 落库成功后再置位 `local=True`；只读核验明确区分 `still_source`（仍是源序）、`third_order`（第三种顺序）、`cloud_drifted_after_verify`（核验后外部再变动）与 `network_error`（网络失败不可解除），仅在核验成功确认冲突且用户显式确认后通过 `journal.dismiss()` 解除写入暂停（绝不自动重试云端写入）。旧版无归属 v1 快照在列表中标明「归属不明 · 仅只读查看」，后台仍保持 409 禁写。
- **被否决方案**：① 在写回恢复发现冲突时自动重试 `SeqSonglist`；② 沿用 `set` 集合差值忽略重复曲目与 `song_type`；③ 删除或覆盖归属不清的旧版快照与有歧义旧基线。


---

### ADR-029：渐进式架构解耦——纯领域层、SQLite 分仓储、共享装载服务、CLI 视图层与前端 ES 模块细化（2026-12-26）

- **背景**：完成 P0/P1 安全与可靠性整改后，代码库仍存在五处结构性债：① `sorting/similarity.py` 与 `storage/cache.py` 反向导入 `qqmusic/client.py` 仅为了复用纯版本识别与安全异常；② `storage/cache.py`（983 行）混杂建表迁移、账号归档、曲库检索与歌单缓存四类职责；③ `web/routes/{playlists,sort,cache}.py` 内联了上下文拼装、拖拽评分、6 模式对比、演示巡检与重复的后台补全模板；④ `workflow.py`（1,110 行）混杂异步流程与 500+ 行 Rich 渲染；⑤ `web/static/js/{app,modals}.js`（1,027 / 709 行）耦合多块独立 UI 状态与弹窗。
- **决定**：保持既有技术栈（Python + FastAPI + SQLite + 零构建原生 ES 模块）与全部外部接口/行为不变，分 5 步渐进拆分：
  1. 新建零依赖 `domain.py` 承载 `PlaylistSafetyError`、`FAVORITES_DIRID`、`VERSION_LABELS`、`detect_song_version`、`clean_official_labels`、`extract_lyric_snippet`（`qqmusic` 保留兼容重导出），用 AST 单测守卫 `sorting/` 与 `storage/` 永不回流依赖 `qqmusic/`；
  2. 将 `storage/cache.py` 拆分为 `storage/{schema,account_store,song_store,playlist_store}.py`，`SongCacheDB` 保留门面组合与 100% 原签名；
  3. 新建 `services/playlist_loader.py` 统一收口封面回填、上下文装配、自定义拖拽评分、6 模式对比、演示差异巡检与写回后上下文同步，薄化 `web/routes/{playlists,sort,cache}.py`；
  4. 将 `workflow.py` 中的纯 Rich 渲染抽离为 `cli_views.py`，并收拢 CLI 歌单读取共用辅助函数；
  5. 将前端拆出 `proof_modal.js`、`queue_bar.js`、`track_table.js`，并新增 `docs/MODULE_BOUNDARIES.md` 明确后续并行推进体验、性能与工程规范优化的文件修改边界。
- **被否决方案**：① 引入前端构建框架或 ORM 重写存储层；② 破坏既有 `SongCacheDB`、`qqmusic` 或 `workflow` 公开/测试兼容导入路径。

---

### ADR-030：体验、性能与工程规范三路并行成果集成策略（2026-12-26）

- **背景**：完成渐进式架构重构后，并行推进了三项改进——产品体验与交互（首屏定位、变动高亮、诚实五档实证与统一口径对比）、性能与资源使用（异步 Singleflight 并发合并、SQLite JSON1 分页筛选下推与零重算置换）及测试与工程规范（锁定依赖 CI、发版前置门禁、`scripts/check_all.py` 与离线边界夹具），需要在收口阶段完成跨模块接口对接、索引与分页闭环及回归校验。
- **决定**：
  1. **Web/CLI 实证与对比口径完全统一**：`/api/playlists/{dirid}/proof`、`workflow.py` 与 `cli_views.py` 均透传实际 `provider_key` 并按五档 `verdict`（`improved`/`unchanged`/`regressed`/`mixed`/`insufficient_data`）诚实展示结论；修复总能量骤变恶化时仍把“拆开排前旧相邻”计为正面改善的误判漏洞；CLI `qmss compare` 补齐 `--loop/--no-loop` 与 `尾→首循环` 展示列，CLI 富化管道同步传入 `auth_scope` 与 `source_scope`。
  2. **SQLite 轻量索引 + `PRAGMA user_version` 快路径 + 前端真分页**：在 `storage/schema.py` 追加 `idx_songs_native_updated_at`、`idx_songs_profile_provider` 两个只增索引并以 `PRAGMA user_version = 3` 跳过已升级数据库的重复建表与迁移检查（旧版 v0.1.0 数据库仍为 `0`，升级前 WAL 一致性备份守卫 100% 保留）；`web/static/js/cache_view.js` 接入 `/api/cache/songs` 的 `limit=100` + `offset` + `total_matched` 实现增量「加载更多」，并保留请求序号防竞态覆盖。
  3. **工程门禁统一化**：以 `scripts/check_all.py` 作为本地与 CI 统一校验入口，自动清洗宿主壳残缺 `GIT_CONFIG_*` 变量，并将三路集成测试固化在 `tests/test_ux_and_integration.py`、`tests/test_performance_optimizations.py` 与 `tests/test_engineering_and_edge_cases.py`。
- **被否决方案**：① 改动既有写回 `operation_id` 协议或引入破坏兼容的 SQLite 列重构；② 在尚未由用户亲测确认前推送远端或触发正式 Release。

---

### ADR-031：独立审查返修的统一防线（2026-12-26）

- **背景**：集成提交 `5ffd51e` 的独立审查发现 3 高、8 中、2 低问题，根因集中在三类：同一份敏感数据由不同来源拼接（密钥与地址、账号与凭证）、只在任务开始时检查一次的策略（歌词开关、解除暂停）、以及各处各自实现的曲目标识。
- **决定**：
  1. **整组同源**：OpenAI 兼容密钥与其绑定地址作为一组，只从同一配置来源读取；显式绑定优先，来源不明的旧密钥要求重新绑定。
  2. **逐次复核**：外发策略在每次真实网络发送前现查（`providers/send_policy.py`）；SDK 自带重试关闭，所有重发走自有重试循环；设置变更即在下次发送前取消旧任务。
  3. **短互斥区**：登录、登出、凭证刷新及 CLI 校验结果提交共用 SQLite `BEGIN IMMEDIATE` 短事务；网络校验前记录会话代次与凭证，返回后复核，过期结果不保存不激活。
  4. **所见即所确认**：解除写入暂停必须携带只读核验签发的短期标识，绑定账号、歌单、操作号与所见曲序；提交后回读失败如实说明「已发出，结果待核验」。
  5. **统一标识**：巡检与内存失效使用 `ordered_identity`（tid + 有序 ID/类型/出现次序）。
  6. **回退兼容**：账号归档保持 v0.1.0 可读的 5 列格式，类型信息侧存并在行未变时回填。
  7. **发布复用**：复用旧构建前由 `scripts/release_guard.py` 校验同提交、门禁及双平台任务真实成功与版本一致。
- **被否决方案**：① 关闭歌词时直接拒绝整个分析（体验差且不解决已开始任务）；② 为多账号重写双键表（证据不足，ADR 维持单活动账号）；③ 删除或放宽既有测试来适配新行为。


### ADR-032：跨进程设置、账号和歌单的一致性（2026-12-26）

- **背景**：复审在同一数据目录下复现了旧窗口覆盖密钥绑定、关闭歌词后 CLI 重试外发，以及旧账号与歌单详情迟到覆盖的问题。
- **决定**：
  1. 配置保存持有系统文件锁，并核对读取时的文件版本。兼容服务的地址、密钥和绑定地址整组更新。文件和环境变量内未显式绑定的旧密钥需重新保存。歌词授权和版本存在共享 SQLite，关闭先更新授权，开启先落盘。限速等待、重试或降级后仍要在发送前核对。
  2. 账号校验和扫码前记录会话代次与凭证。在短事务中复核后再保存。网络等待放在事务外。Web 的登录态读取和激活在同一互斥区完成。
  3. SQLite v5 增加歌单修订号。目录和曲目结果在写回前比对读取时的修订号，过期巡检丢弃并提示重查。类型序列须匹配基线时间及 ID 顺序，旧版五列更新触发清空。出现同 ID 异类型时分开分析，跳过有歧义的单 ID 公共缓存。
  4. 网页核验绑定当前预览和账号，关闭后清空确认信息。发布草稿校验远端标签最终指向，并指定已验证的提交。
- **被否决方案**：沿用未绑定的旧密钥、只检查当前进程开关、网络请求期间持有写事务，以及为少量同号异类曲目迁移整套公共曲库。前两者会产生隐私风险，后两者会增加阻塞和迁移成本。

### ADR-033 第三轮审查后的读取与写入边界（2026-12-26）

- 配置保存沿用 dotenv 解析规则，合并待写键的大小写和引号变体，在替换前回读校验。拒绝无版本保存。逐行精确字符串匹配会留下仍能生效的旧密钥。
- 缓存加载在同一短事务取会话、目录身份、详情、特征和修订号。发送前检查请求开始时的歌词版本、账号代次及歌单身份。仅在写库时检查会漏掉已经发出的错误请求。网络等待在事务外。
- 全局缓存每个 ID 只允许一种类型占用，异类绕开共享缓存，按类型分批。共享任务负责整个批次的客户端生命周期，等待者取消不能中断他人。保留现有库结构，异类可能需要重新分析。
- 增量模式按锁定老歌划分可行区间，先预留老歌位置，再比较插空收益。事后判断可能误报冲突。精确基线优先于首次指定的顶部数。其余六模式保持原逻辑。
- 目录缺项按账号暂停预览，保留历史，重新出现时核对身份。临时空目录不足以证明永久删除。旧库升级前按来源版本备份并校验，操作表存在不足以证明无需迁移。
