# QQmusic-Smart-Sorter — 项目全景设计与技术记忆库

> 本文档完整沉淀了项目从最初调研（Session 1）到完整跑通 Phase 0 ~ Phase 2.5（Session 2）的全部核心设计思路、模块边界、算法公式与实测经验，供后续所有开发会话随时查阅。

---

## 1. 背景与需求本质

- **市场与官方能力空白**：截至 2026 年底，QQ 音乐（手机端/电脑端）在用户自建歌单内仅支持固定字段排序（添加时间/歌名/歌手/专辑/播放量）与手动拖拽；官方 Automix 只处理两首歌切点混音、不改曲序；心动模式会混入歌单外曲目。
- **高复用真痛点**：维护多个 **10~40 首**规模的自建歌单，且高频增删新歌——每次加歌默认堆在顶部/底部，迅速把歌单变成“风格大杂烩”。把重排结果**原地写回云端**后，手机与电脑官方 App 无缝生效（保留绿钻无损、歌词、评论与 Automix 协同）。
- **开源生态结论**：高星活跃底座 `L-1124/QQMusicApi`（`qqmusic-api-python >= 0.9.0`）通过 PR #307 逆向出 QQ 音乐原生原地重排接口 `music.musicasset.PlaylistDetailWrite.SeqSonglist`（`songlist.reorder_songs`），且提供扫码登录、歌单读写与官方元数据，使本项目能聚焦在差异化核心：AI 画像、融合相似度、确定性多模式排序、增量插空、安全快照与本地可视化工作台。

---

## 2. 系统分层架构与模块地图

```text
src/qqmusic_smart_sorter/
├── config.py              # Pydantic Settings：.env 配置、4种 AIProviderMode、7种 SortMode、device_cache_path
├── cli.py                 # Typer + Rich 命令行入口 (`qmss`)：login/whoami/logout/check-ai/playlists/sort/compare/proof/diff/cache/snapshots/undo/ui(--app/--auto-exit)/verify-phase0
├── launcher.py            # 跨平台（Win/macOS）独立应用窗口启动器：单实例探测、Edge/Chrome --app 窗口、pythonw 无黑框日志重定向与自动退出对接
├── workflow.py            # CLI 端 Rich 展示编排（核心业务委托给 `services/`）
├── phase0.py              # Phase 0 隔离测试歌单协议验真与受护栏清理流程
├── auth/
│   ├── keyring_store.py   # OS 钥匙串加密存储（支持 Windows 2560B 上限 900字符自动分片）
│   └── qr_login.py        # QQ / 微信 / 手机App 扫码登录（跨平台 Win/macOS/Linux 图片打开）与自动续期
├── qqmusic/
│   └── client.py          # SafeQQMusicClient：单线程随机限速、全量分页读取、dirid=201 兼容读取与删除保护、SeqSonglist 多重集护栏、防空缓存污染抓取、8类版本识别
├── providers/
│   ├── base.py            # FeatureProvider 抽象基类、SongNativeFeatures（含 fetch_degraded）、SongMusicProfile（含 schema 版本与版本补全判定）
│   ├── prompts.py         # 乐评人 System Instruction、BatchSongProfilesSchema 结构化输出约束、合法版本集合校验
│   ├── retry.py           # 共享异步指数退避重试（仅重试 429/5xx/网络瞬断，绝不重试 401/403）
│   ├── gemini.py          # 默认主力：google-genai（AI Studio / Vertex AI，gemini-4-neon + gemini-embedding-2 @768d，thinking_level=LOW）
│   ├── openai_compat.py   # OpenAI 兼容端点（DeepSeek / OpenAI / Qwen / Ollama / 本地 Strata，含 detected_version 提示与退避重试）
│   ├── native.py          # 零 API Key 兜底：基于流派先验、BPM、标签与关联歌单启发式画像
│   └── factory.py         # Provider 工厂
├── storage/
│   ├── cache.py           # SQLite (`data/songs_profile.db`, WAL模式)：跨歌单全局曲库 + 账号归属筛选 + 目录/曲目秒开缓存 + 多账号无损归档切换
│   └── snapshots.py       # 写回前自动 JSON 快照存档 (`snapshots/`) 与查询/读取
├── sorting/
│   ├── similarity.py      # 四路融合相似度矩阵 S(i,j) ∈ [0,1] + 同歌手布尔矩阵
│   └── algorithms.py      # 全部7种确定性全排列算法 + 全模式锁位支持 + 数学不变量断言
├── services/              # CLI 与 Web 共享核心业务层（单一事实来源）
│   ├── models.py          # TrackMeta、LoadedPlaylistContext、排序记忆化、歌单防歧义选择器与结果模型
│   ├── sort_proof.py      # 非循环「排序前后实证对比」（Top 3 硬切 vs 新邻接、6 项外部客观指标、0 存在感跨专辑同名提醒）
│   ├── playlist_service.py# 特征富化、时间戳指纹巡检、四道安全锁写回+时间戳回锁、快照还原、旧缓存版本补全
│   ├── qr_session.py      # WebQRAuthManager：异步后台三通道（微信/QQ/App）网页端扫码会话管理
│   └── settings_service.py# 脱敏设置视图、防注入原子 `.env` 写回、热更新草稿合并与单曲 AI 连通性探测
└── web/
    ├── app.py             # 轻量化 FastAPI 装配入口（127.0.0.1 专用、请求计数/no-cache、生命周期看门狗与路由注册）
    ├── lifecycle.py       # StudioLifecycleManager：WebSocket 持久在线检测、14s 关窗自动退出、休眠时间跳变防误杀（25s 护盾）与在途任务保护
    ├── state.py           # StudioState（常驻长连接、休眠唤醒自愈与凭证自动刷新、热配置更新、三级缓存与 QR 会话生命周期）
    ├── schemas.py         # FastAPI Pydantic 请求模型
    ├── serializers.py     # 目录与排序预览 JSON 序列化（含 dirid=201 红心标识与尾→首循环接缝）
    ├── routes/            # 按领域拆分的 6 个路由子模块：auth.py / settings.py / lifecycle.py / playlists.py / sort.py / cache.py
    └── static/            # 零构建模块化前端：index.html + styles.css + js/{api,charts,qr_auth,cache_view,modals,settings,lifecycle,app}.js
```

配套脚本与资产：
- `scripts/launch_studio.py` + `启动歌单整理.bat` + `启动歌单整理.vbs`：Windows 无黑框 / 零闪烁独立应用窗口启动器（`pythonw.exe` + Edge/Chrome `--app`，自动单实例检测与关窗自动退出）。
- `启动歌单整理.command` + `scripts/build_macos_app.py`：macOS 双击启动器与零终端原生 `.app` 包生成器（也可在 Windows 生成零闪烁 `.lnk` 快捷方式）。
- `scripts/verify_phase0.py`：独立 Phase 0 验真脚本。
- `scripts/audit_privacy.py` & `.github/workflows/{ci,macos-ci}.yml`：全仓隐私/密钥泄露自动审计脚本与双轨 CI（主 CI 自动覆盖 Windows + POSIX，macOS 独立工作流按发版 Tag 或手动触发）。
- `docs/images/studio-{overview,chart-table,sort-proof}.png`：基于离线沙盒演示库截取的零隐私高清 README 展示图。
- `assets/app_icon.ico` / `assets/app_icon.png`（及定稿副本 `app_icon_mixtape_curve.*`）：高定全透明水晶亚克力智能理歌磁带图标（同时用于桌面快捷方式与网页 Favicon）。

---

## 3. 核心数据模型与缓存设计

本地 SQLite 数据库 `data/songs_profile.db`（WAL 模式）包含 5 张核心表：

| 表名 | 主键 | 职责与生命周期 |
| :--- | :--- | :--- |
| `songs_native` | `song_id` | 跨歌单全局永久缓存：歌名、歌手、专辑、封面、BPM、流派、语种、年代、清洗后标签、相似歌曲 ID、关联歌单标题、歌词片段。每首歌终身查一次。 |
| `songs_profile` | `(song_id, provider_key)` | 按引擎/模型隔离缓存：结构化乐评画像（主/子流派、器乐质感、`detected_version`、能量/情绪/速度感/原声度 0–10、一句话听感）+ 768 维语义向量。 |
| `playlist_last_state` | `dirid` | 记录已同步歌单的上次云端基线顺序（`song_ids_json`），用于新歌检测、Diff 巡检和「增量精准插空」。 |
| `playlist_catalog` | `dirid` | 缓存全部自建歌单侧边栏目录，含 `songnum` 与云端秒级 `cloud_update_time`（用于 F5 <30ms 秒开与时间戳指纹秒筛）。 |
| `playlist_tracks_cache` | `dirid` | 缓存歌单当前曲目顺序快照与 `cloud_update_time`，用于跨重启零网络秒开（<40ms）。 |

此外：
- `data/qqmusic_device.json`：持久化 QQ 音乐虚拟设备指纹与 QIMEI / AndroidSession，24 小时内免去 ~9 秒冷建连。
- Web 内存二级缓存：`LoadedPlaylistContext` 持有已加载歌单的相似度矩阵 `sim` 与按 `(mode, locks, anchor, new_count, seed)` 索引的 `sort_cache`（最多 64 项），使歌单与模式切换压至 10–35 ms。

---

## 4. 融合相似度矩阵与 7 种排序算法

### 4.1 融合相似度矩阵 $S(i, j) \in [0, 1]$（`sorting/similarity.py`）
四路互补信号加权融合（若歌单内无官方相似图谱交集，自动平滑重分配为 `48% / 38% / 14%`）：
1. **AI 语义向量相似度（40%）**：768 维向量余弦相似度从 `[0.35, 1.0]` 重标定到 `[0, 1]`；无向量（如 `native_only`）时自动降级为中英文字符 2-3 gram TF-IDF 余弦相似度。
2. **连续音乐属性与倍频 BPM（30%）**：`(energy, valence, tempo_feel, acousticness)` 归一化欧氏距离指数衰减；若两首都有合法 BPM（40–240），按 `0.80 * 属性 + 0.20 * 倍频感知 BPM 相似度`（支持 70 BPM ↔ 140 BPM 半拍衔接）融合。
3. **QQ 音乐官方相似图谱与歌单共现（20%）**：直接相似边 `+0.75`、共同相似邻居 Jaccard 最高 `+0.55`、公共歌单共现最高 `+0.35`。
4. **语种、年代与版本质感（10%）**：`0.50 * 语种 + 0.32 * 年代指数衰减 + 0.18 * 版本质感`（同版本 1.0，同为 Live 0.88，原唱/翻唱/不插电互切 0.72，录音室与 Live/Remix/伴奏硬切 0.35）。

### 4.2 七种确定性排序模式（`sorting/algorithms.py`）
所有模式均强制通过双射排列不变量断言与全模式 `locked_positions`（手动锁位锚点）校验：
1. **`smooth_flow`（丝滑渐变）**：多起点贪心 + 精确 $O(1)$ 边界差 2-Opt 段翻转 + 精确 $O(1)$ 边界差 Or-Opt 单曲重插；36 首曲目约 ~32 ms。
2. **`style_blocks`（曲风分块）**：`complete` 联动层次聚类（若单簇占比 >65% 自动再拆一次，防 `14/1/1` 畸形分块）→ 簇内 2-Opt → 簇间全排列最优串联（$k \le 6$）→ 精确 DP 决定每块正反方向最大化接缝。
3. **`mood_arc`（情绪起伏曲线）**：目标曲线 `热身 0.38 → 渐燃 0.68 → 高潮 0.98 (62%处) → 舒缓收尾 0.18`，联合优化 `0.58 * 顺滑度 + 0.42 * 曲线贴合度`。
4. **`active_to_calm`（由动入静）** / **`calm_to_active`（由静入动）**：线性递减 / 递增目标能量曲线 + 顺滑度局部搜索。
5. **`smart_shuffle`（智能防腻洗牌）**：带流畅度底线惩罚、避免原邻接、避免流派连续重复，并加入**高占比主歌手比例分散调度**（剩余占比 $\ge 40\%$ 时提前穿插，避免尾部连播扎堆）。
6. **`incremental_insert`（增量精准插空）**：保持历史基线老歌相对顺序 100% 不变，为每首新歌遍历全部间隙 $(i, i+1)$ 求最大化增益 $S(i, x) + S(x, i+1) - S(i, i+1)$ 的位置插入。

---

## 5. 细粒度歌曲版本识别（8 类）

`detect_song_version` 结合元规则与 Gemini 4 Neon 音乐世界知识（`ai_detected_version` 优先）：
- `original`（★ 原唱，暖香槟金）
- `live_original`（原唱 Live，珊瑚红）
- `live_cover`（翻唱 Live，玫紫）
- `live_collab`（原唱合唱 Live，暖琥珀）
- `live`（通用 Live 现场，用于音综未跑 AI 细判时的兜底）
- `cover`（翻唱，丁香紫）
- `remix`（Remix 混音，晴空蓝 — **仅匹配标题+副标题**）
- `acoustic`（不插电/改编，青玉绿 — **仅匹配标题+副标题**）
- `instrumental`（伴奏/纯音 — **仅匹配标题+副标题**）

---

## 6. Web Studio 交互能力清单

- **左侧栏**：「我的歌单」与「已缓存库」双 Tab、实时搜索、唯一的 **「同步云端 & 检查新歌」** 按钮（1 次目录请求拿全部 `update_time` 与 `songnum`，指纹未变 0 请求跳过）、新增曲目暖陶土 `+N 新歌` 徽章。
- **歌单编辑器**：2×2 真实专辑封面拼图、Provider 切换下拉框、7 种模式即时切换 + 🔁 列表循环尾→首闭环开关、**「排序实证对比」**弹窗（6 项独立外部客观指标 + 排前最跳戏 Top 3 硬切 vs 排后新邻接 + 0 存在感跨专辑同名中性提醒）、**「对比全部 6 模式」**弹窗、**「历史快照 / 还原」**弹窗、二次确认安全同步弹窗。
- **可视化走势图**：交互式 SVG 折线图，支持「能量对比（排前 vs 排后）」「情绪对比（排前 vs 排后）」「双维度同看（排后）」三档切换与单曲接缝悬停浮窗。
- **精细控制**：支持每首歌一键「锁定」并下拉指定目标位次，以及**直接鼠标拖拽上下微调顺序**（调用 `/evaluate_custom` <20ms 实时重算顶部总分、每首下首衔接分与折线图）。
- **已缓存库管理**：按关键词与版本筛选查看本地 SQLite 全部已建档歌曲，支持单曲「重置」缓存以便重跑分析。
