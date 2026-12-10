# 当前项目状态快照（Rolling State）

> 最后更新：2026-12-10（Session 2 收尾 & 全面体检评估完成）  
> **维护规则**：每次新会话完成重要改动或准备切换新会话时，必须更新本文件。

---

## 1. 已完成里程碑

- [x] **Phase 0（协议验真与安全基线）**：项目骨架、GPL-3.0 合规声明、微信/QQ/App 扫码登录 + Windows 钥匙串分片加密存储、隔离测试歌单端到端验证 `SeqSonglist` 原地重排通过并安全清理。
- [x] **Phase 1（MVP 核心排序闭环）**：SQLite 跨歌单永久缓存、三合一 Provider（`gemini-4-neon` + `gemini-embedding-2` / OpenAI 兼容 / `native_only`）、四路融合相似度矩阵、7 种确定性排序模式、自动快照与 `undo` 一键回滚、CLI 全套命令。
- [x] **Phase 2（多歌单维护与本地 Web Studio）**：全模式锁位、`qmss compare`、`qmss diff`、算法均衡与防扎堆优化、暖燕麦编辑室风本地 Web UI（`127.0.0.1:8799`）、8 类精细版本识别、真实专辑封面、已缓存曲库视图、设备持久化 + $O(1)$ 增量算法提速 + 时间戳指纹秒筛。
- [x] **Phase 2.5（日常顺手度三件套 + 品牌视觉）**：曲目直接鼠标拖拽微调 + 实时重算、只读「歌单体检」弹窗（重复/同名多版本/非原唱/风格离群）、Windows 双击一键启动器（`启动歌单整理.bat`）与定稿水晶磁带图标（`assets/app_icon.*`）。

---

## 2. 当前代码健康度（2026-12-10 实测）

- **单元测试**：`pytest` **21/21 全部通过**（耗时 3.64s）。
- **静态检查**：`ruff check src tests scripts` **0 告警**。
- **代码规模**：总计约 7,500 行（其中 `web/static/index.html` 1,660 行、`web/app.py` 1,463 行、`workflow.py` 820 行、`algorithms.py` 658 行、`client.py` 535 行）。
- **版本控制**：**尚未执行 `git init`**（极高优先级待办）。

---

## 3. 已审计确认的真实 Bug 与技术债清单（待优先处理）

### P0 — 真实功能 Bug（建议下一会话优先修）
1. **同步/还原后丢失 `cloud_update_time` 指纹**（`web/app.py` 的 `apply_sort` 与 `undo_snapshot`）：写回成功后调用 `db.save_playlist_tracks_cache(...)` 时未传入最新 `cloud_update_time`（重置为 `0`），导致下一次点「同步云端 & 检查新歌」无法命中指纹跳过，会多拉一次云端。
2. **历史缓存曲目缺少 AI `detected_version` 且无版本升级机制**（`providers/gemini.py` & `storage/cache.py`）：早期缓存的曲目（52/53 首）`detected_version` 为空；由于 `cache_key` 未包含提示词/Schema 版本，也没有「一键补全版本识别」入口，旧缓存无法自动享受 Gemini 细粒度 Live/翻唱识别。
3. **原生信号抓取异常被静默吞掉导致空缓存污染**（`qqmusic/client.py:fetch_song_native_features`）：5 路接口均用 `except Exception: pass`，若遇到临时网络波动或限流，会把全空/残缺信号永久写入 `songs_native`，不再重试。
4. **OpenAI 兼容分支 Schema 提示词漂移 & 缺少 API 重试退避**（`providers/openai_compat.py` & `providers/gemini.py`）：`openai_compat.py` 的 `schema_hint` 漏写了 `detected_version` 字段；两家 LLM 调用均缺少对 `429` / 瞬断的指数退避重试。

### P1 — 工程基线与开源前必做项
5. **未初始化 Git 仓库**：需核对 `.gitignore`（确保 `.env`、`data/`、`snapshots/`、`docs/LOCAL_CONTEXT.md` 不被纳入）后执行 `git init` 并打好基线提交。
6. **`pyproject.toml` 依赖分类错误**：`qrcode` 是未使用的死依赖；而 `numpy`、`scikit-learn` 被放进可选 `[algo]`，但导入 `cli.py` 时会无条件导入，导致标准 `pip install .` 崩溃。
7. **`README.md` 过时**：仍写旧端口 `8765`，缺少 Phase 2.5 功能、双击启动、版本识别、缓存库、拖拽微调、体检弹窗及定稿 Logo 展示。
8. **跨平台小缺口**：`auth/qr_login.py` 的 `_open_image_viewer` 仅支持 Windows (`os.startfile`)，未兼容 macOS (`open`) 与 Linux (`xdg-open`)。

### P2 — 架构可维护性与体验债
9. **Web 后端与前端单文件膨胀**：`web/app.py`（1,463 行全塞在单个 `create_web_app()` 闭包内）与 `index.html`（1,660 行 CSS/HTML/JS 混写）应按职责拆分（不引入重构建工具，静态拆成 `styles.css` + 模块化 `app.js` 即可；后端拆出 `services/` 共享业务层和路由子模块）。
10. **CLI 与 Web 逻辑分家**：`workflow.py` 与 `web/app.py` 重复实现了缓存、巡检与回滚逻辑且已出现分叉（如 CLI `qmss diff` 未复用指纹秒筛、CLI `sort --apply` 未刷新网页 `playlist_tracks_cache`、CLI 缺少 `qmss health`）。
11. **Web 端缺少界面内扫码登录**：当前登录态过期后网页只能提示去终端运行 `qmss login`，未实现浏览器内扫码闭环。
12. **核心写回与 Provider 分支测试空白**：需补齐 `GeminiProvider` / `OpenAICompatibleProvider` Mock 单测，以及 Web `/apply`、`/undo`、`/api/diff` 指纹跳过与重复曲目边界测试。

---

## 4. 下一步建议入口（Session 3 起手动作）

建议在 Session 3 按 [docs/ROADMAP.md](ROADMAP.md) 从 **阶段 A（Phase 2.6：止血修 Bug + Git 与工程基线加固）** 起步，半天即可让当前工具从“好用”跃升到“稳健可靠”。
