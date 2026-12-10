# 当前项目状态快照（Rolling State）

> 最后更新：2026-12-10（Session 4：完成阶段 A Phase 2.6 Bug 清零 + Git 基线，以及阶段 B 网页端内置扫码登录与全栈代码解耦）  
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

---

## 2. 当前代码健康度（2026-12-10 实测）

- **单元测试**：`pytest` **34/34 全部通过**（`test_smoke` + `test_phase1` + `test_phase2` + `test_phase26` + `test_phase28`）。
- **静态检查**：`ruff check src tests scripts` **0 告警**。
- **浏览器只读冒烟**：`http://127.0.0.1:8805` 实测 0 Console 错误、0 Failed 请求、全部静态模块 200、`#authModal` 与 `#cacheUpgradeBanner` 渲染正常。
- **版本控制**：已初始化本地 Git 仓库（`main` 分支，具备原子阶段提交历史）。
- **模块拆分后规模**：`web/app.py` 76 行、`web/static/index.html` 296 行、`web/routes/*.py` 各 60–240 行、`services/*.py` 各 160–420 行。

---

## 3. 下一会话（Session 5）已拍板优先待办

### 阶段 B 收口 + 桌面独立窗口体验升级（Windows + macOS 双平台）
1. **网页端轻量化设置弹窗**：查看/修改 AI 引擎、模型、思考深度与 API Key（脱敏展示、安全写回 `.env`），内置「测试 AI 连通性」按钮，实现普通用户 0 命令行、0 手改 `.env`。
2. **曲目官方核听外链**：在歌单表格与「歌单体检」弹窗每首歌旁加克制安全外链（跳转 `y.qq.com` 官方公开页，绝不抓音频直链）。
3. **「已缓存库」账号维度筛选与说明**：支持 `全部本机缓存` / `仅看当前账号歌单曲目` 切换，并明示底层公共曲库同设备共享规则。
4. **调研「我喜欢」（`dirid=201`）与多歌单批量插空**：核实 `SeqSonglist` 对 `dirid=201` 是否受官方支持（不支持则优雅禁写并保留只读体检）；按需提供多歌单新歌快速连处理入口。
5. **无黑框独立应用窗口 + 关窗自动退出 + 休眠自愈（Windows + macOS）**：
   - Windows 用 `pythonw.exe` 无黑框启动 + Edge/Chrome `--app` 独立窗口；macOS 补 `.app` / `.command` 双击启动器；
   - 实现标签页心跳 + 关窗宽限 12~15 秒自动关闭后台服务（内置休眠唤醒时间跳变检测防误杀，运行中任务不中断）；
   - 强化休眠唤醒后长连接自愈与凭证自动刷新。

### 阶段 C（Phase 3 · 开源发布准备，聚焦 Windows + macOS）
6. **全面重写 `README.md` 与文档体系**：补齐最新默认端口 `8799`、水晶磁带 Logo、暖燕麦 Web UI 截图、Windows + macOS 零 API Key 与 BYOK 快速上手指南、GPL-3.0 声明、`CONTRIBUTING.md` 及隐私透明架构说明。
7. **发版前隐私全仓审计 & GitHub Actions CI**：自动化跑 `pytest` + `ruff`，按需通过公开 CI 流水线提供透明构建包。
