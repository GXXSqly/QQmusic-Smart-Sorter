# 模块边界、依赖方向与后续并行改造文件归属说明

> 更新于 2026-12-26（渐进式架构重构收口 / ADR-029）。用于明确各层职责边界，防止跨层回流耦合，并为后续并行推进的体验、性能与工程规范优化划定互不冲突的文件修改范围。

---

## 1. 分层架构与依赖铁律

```mermaid
flowchart TD
    CLI["cli.py / workflow.py / cli_views.py"] --> SVC["services/"]
    WEB["web/routes/* / web/serializers.py / web/state.py"] --> SVC
    SVC --> SORT["sorting/"]
    SVC --> STORE["storage/"]
    SVC --> PROV["providers/"]
    SVC --> QQM["qqmusic/"]
    SORT --> DOM["domain.py（零外部依赖纯规则层）"]
    STORE --> DOM
    QQM --> DOM
    SVC --> DOM
    WEB --> DOM
```

**受自动化测试保护的硬边界**（见 `tests/test_architecture_boundaries.py`）：
1. `domain.py` 禁止依赖 `qqmusic_api`、`fastapi`、`sqlite3`、`httpx` 等任何 I/O 或第三方 SDK；
2. `sorting/` 与 `storage/` 禁止反向依赖 `qqmusic/` 或 `qqmusic_api`（统一从 `domain.py` 导入版本识别规则与 `PlaylistSafetyError`）；
3. `web/routes/*` 只做 HTTP 校验、状态路由与响应装配，复杂上下文拼装、自定义拖拽重算、六模式汇总与演示巡检均下沉到 `services/playlist_loader.py`；
4. `workflow.py` 只做 CLI 异步编排与安全门禁，所有 Rich 表格/面板渲染由 `cli_views.py` 独立承载；
5. `storage/cache.py` 作为 `SongCacheDB` 门面组合 4 个单一职责内部模块（`schema.py` / `account_store.py` / `song_store.py` / `playlist_store.py`），对外保持 100% 向后兼容。

---

## 2. 核心模块清单

| 层级 | 文件 / 模块 | 职责说明 |
| :--- | :--- | :--- |
| 纯领域层 | `domain.py` | `PlaylistSafetyError`、`FAVORITES_DIRID`、`VERSION_LABELS`、`detect_song_version`、`clean_official_labels`、`extract_lyric_snippet` |
| 存储层 | `storage/schema.py` | SQLite DDL、升级前 WAL 一致性备份、字段增量迁移、记录 DTO |
| 存储层 | `storage/account_store.py` | 活动账号会话代次、歌单身份守卫、多账号歌单无损归档/恢复 |
| 存储层 | `storage/song_store.py` | 全局 `songs_native` / `songs_profile` 存取、补全查询、`list_cached_songs` 检索与统计 |
| 存储层 | `storage/playlist_store.py` | `playlist_catalog` / `playlist_tracks_cache` / `playlist_last_state` 持久化 |
| 存储层 | `storage/cache.py` | `SongCacheDB` 连接生命周期、短事务 `atomic()` 与聚合门面 |
| 存储层 | `storage/operations.py` / `snapshots.py` | 写回确认日志/跨进程互斥锁、原子版本化 JSON 快照管理 |
| 业务服务层 | `services/models.py` | 共享 DTO、多重集/类型感知差异比对、`get_or_compute_sort` 记忆化、防歧义选择器 |
| 业务服务层 | `services/playlist_loader.py` | 封面回填、`LoadedPlaylistContext` 装配、自定义拖拽评估、6 模式对比汇总、演示差异巡检、写回后上下文同步 |
| 业务服务层 | `services/playlist_service.py` | 原生/AI 富化管道、指纹秒筛巡检、版本与语义向量增量补全 |
| 业务服务层 | `services/writeback.py` | 同步/撤销唯一目标确认、备份、云端写入、回读校验与只读恢复状态机 |
| 业务服务层 | `services/sort_proof.py` | 非循环「排序前后实证对比」外部客观指标与 Top 3 硬切案例 |
| 外部适配层 | `qqmusic/client.py` / `providers/*` / `auth/*` | QQ 音乐限速客户端、BYOK AI 引擎与重试脱敏、OS 钥匙串分片与扫码登录 |
| CLI 层 | `cli.py` / `workflow.py` / `cli_views.py` | Typer 参数入口 / 异步流程编排 / 纯 Rich 终端表格与面板渲染 |
| Web 后端 | `web/{app,state,schemas,serializers,lifecycle}.py` + `web/routes/*` | 127.0.0.1 回环 FastAPI 装配、会话态、薄路由适配 |
| Web 前端 | `web/static/js/{api,app,track_table,queue_bar,proof_modal,modals,charts,cache_view,qr_auth,settings,lifecycle}.js` | 零构建原生 ES 模块，按工作台编排、曲目表/拖拽、新歌队列、实证对比弹窗、写回/快照弹窗清晰拆分 |

---

## 3. 后续三路并行优化的建议文件修改范围（避免合并冲突）

为便于下一步并行推进 **「优化产品体验与交互」**、**「优化性能与资源使用」** 与 **「完善测试与工程规范」**，建议按以下独占边界分工：

| 并行任务 | 主要独占修改文件 | 需协调的共享接口（只增不破坏） |
| :--- | :--- | :--- |
| **优化产品体验与交互**（首屏定位、变动跳转、折叠分析、键盘焦点、窄屏适配、实证/结果文案细化） | `web/static/index.html`、`web/static/styles.css`、`web/static/js/{app,track_table,queue_bar,proof_modal,modals,charts}.js`、`services/sort_proof.py`、`web/serializers.py` | 如需新增只读展示字段，采用向后兼容的可选字段，不修改既有写回 `operation_id` 协议 |
| **优化性能与资源使用**（合并并发冷抓取 singleflight、SQLite 曲库筛选分页下推、降低峰值内存） | `storage/song_store.py`、`services/playlist_service.py`、`services/playlist_loader.py`、`web/routes/playlists.py`、`web/routes/cache.py` | 保持 `SongCacheDB.list_cached_songs(...)` 默认签名与返回字段结构兼容，可选新增 `offset` / `total_matched` |
| **完善测试与工程规范**（锁定依赖 CI、发版流程校验前置、回归矩阵与文档规范） | `.github/workflows/*.yml`、`scripts/*`、`pyproject.toml`、`uv.lock`、`tests/*`、`README*.md`、`CONTRIBUTING.md` | 不改动业务逻辑实现；新增架构或性能基准测试优先独立新测试文件 |
