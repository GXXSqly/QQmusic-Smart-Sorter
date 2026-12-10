# 当前项目状态快照（Rolling State）

> 最后更新：2026-12-10（Session 5：完成阶段 B 全面收口 —— 路线 A 四件套 + Windows/macOS 无黑框独立应用窗口、关窗自动退出与休眠自愈）  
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

---

## 2. 当前代码健康度（2026-12-10 实测）

- **单元测试**：`pytest` **43/43 全部通过**（涵盖 `test_smoke` + `test_phase1` + `test_phase2` + `test_phase26` + `test_phase28` + `test_session5`）。
- **静态检查**：`ruff check src tests scripts` **0 告警**。
- **浏览器只读冒烟**：`http://127.0.0.1:8807` 实测 0 Console 错误、WebSocket `active_websockets: 1`、微信扫码二维码 HTTP 200 正常渲染、`#settingsModal` 脱敏与 `native_only` 连通性探测正常、「我喜欢」只读保护与列表循环闭环切换实时生效、全站 0 无效外链残留。
- **版本控制**：本地 Git 仓库（`main` 分支，原子提交历史清晰，敏感文件严格隔离）。
- **模块结构**：新增 `launcher.py`、`services/settings_service.py`、`web/lifecycle.py`、`web/routes/{settings,lifecycle}.py` 与前端 `js/{settings,lifecycle}.js`，继续坚持零 npm / 零构建与 <100MB 轻量内存。

---

## 3. 下一会话（Session 6）优先待办

### 1) 方向 B：将「歌单体检」改造为「排序实证对比」（不循环论证的客观验货）
- **砍掉旧「歌单体检」按钮与说教式评级**：移除对非原唱/翻唱（含非 VIP 用户合理收藏）的扣分与健康等级评判，移除官方已拦截的伪需求“完全重复（同 `song_id`）”；
- **升级为「排序前后实证对比」弹窗（同步评估 CLI 配套）**：用独立于 AI 主分数的**外部客观证据 + 肉眼秒判案例**证明排得好不好：
  1. **排前最跳戏 Top 3 硬切 vs 排后新去处**：直观列出原本最突兀的切歌对（如高燃摇滚直切慢情歌），以及排序后各自前后改接了哪两首歌；
  2. **外部客观指标前后对比**：能量骤变（`Δenergy >= 3.5`）次数、有官方真实 BPM 曲目对的平均倍频 BPM 跨度、语种硬切次数、QQ 音乐官方相似图谱/公共歌单共现命中对数、尾→首循环接缝变化；
  3. **极轻中性提醒（仅检出时展示）**：若歌单存在“不同专辑隐形同名重复”（同一首歌跨专辑/合集收录，官方 `song_id` 防重拦不住的真实痛点），以中性提示附带展示，平时 0 存在感。
- **可选顺手调研**：基于真实经典歌单/用户本地缓存歌单做一次纯只读离线权重敏感度评估，验证四路先验权重（`40/30/20/10`）的合理性。

### 2) 阶段 C（Phase 3 · 开源发布准备，聚焦 Windows + macOS）
1. **全面重写 `README.md` 与开源文档体系**：补齐水晶磁带 Logo、暖燕麦 Web UI 高清截图、最新默认端口 `8799`、Windows（0 闪窗直启默认浏览器）与 macOS（`.command` / `.app` 生成器）3 分钟上手指南（含“零 API Key 直接开跑”与“BYOK 接入 Gemini / DeepSeek / Ollama·Strata”双路径）、GPL-3.0 声明、`CONTRIBUTING.md` 及隐私透明安全架构说明。
2. **发版前全仓隐私审计 & GitHub Actions CI**：自动化全仓密钥/私人路径扫描，补齐 `.github/workflows/ci.yml`（Windows + macOS 双平台自动跑 `pytest` + `ruff`），按需提供公开透明构建流水线。
3. **（按需选修 · 阶段 D）**：无头 Google Colab 声学分析（纯音乐/冷门曲真实 BPM 与调性）、可选薄层 MCP Server、或排序四路权重微调滑块。
