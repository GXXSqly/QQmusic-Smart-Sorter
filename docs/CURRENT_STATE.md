# 当前项目状态快照（Rolling State）

> 最后更新：2026-12-10（Session 6：完成方向 B 非循环「排序实证对比」+ 离线四路权重敏感度验证 + 阶段 C 开源发布全套准备）  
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
  - 新增全仓自动化隐私与密钥审计脚本 `scripts/audit_privacy.py`（实测 0 泄露）并纳入单元测试守卫。

---

## 2. 当前代码健康度（2026-12-10 实测）

- **单元测试**：`pytest` **49/49 全部通过**（涵盖 `test_smoke` + `test_phase1` + `test_phase2` + `test_phase26` + `test_phase28` + `test_session5` + `test_session6`）。
- **静态检查**：`ruff check src tests scripts` **0 告警**。
- **全仓隐私审计**：`python scripts/audit_privacy.py` **0 密钥、0 禁入文件、0 私人路径泄露**。
- **浏览器只读冒烟**：`http://127.0.0.1:8809`（离线演示沙盒）1440×900 实测 **0 Console 错误、0 网络失败请求**，验证主编辑区、「排序前后实证对比」6 项外部指标、Top 3 案例前后对比、0 存在感 vs 条件显隐跨专辑同名中性提醒全部一次通过。
- **版本控制**：本地 `main` 分支已关联 GitHub 私有仓库 `GXXSqly/QQmusic-Smart-Sorter`（当前 **Private**，使用 GitHub `noreply` 隐私邮箱提交；**铁律：后续任何更新须等用户亲自测试确认后再 `git push`**）。
- **模块结构**：`services/sort_proof.py` 取代 `services/health.py`，新增 `scripts/audit_privacy.py`、`.github/workflows/ci.yml`、`CONTRIBUTING.md` 与 `docs/images/*.png`，继续坚持零 npm / 零构建与 <100MB 轻量内存。

---

## 3. 下一阶段可选演进（随时按需开启）

1. **用户审核后开放 Public 与发布 `v0.1.0`**：
   - 用户在 GitHub 私有仓库核对页面展示、CI 绿灯与隐私无误后，按需切换为 Public 并发布首个 Release；
   - **重要**：之后任何新增改动一律先留在本地让用户实测确认，确认无误后再推送远程。
2. **阶段 D（按需选修进阶 · 绝不过度工程化）**：
   - 无头 Google Colab 声学分析（针对纯音乐 / 电音 / 冷门曲提取真实 BPM、调性与声学向量融入相似度矩阵）；
   - 基于已解耦的 `services/` 封装极轻可选 MCP Server；
   - UI 排序四路权重微调滑块或自定义情绪曲线锚点。
