<div align="center">

<img src="assets/app_icon.png" alt="QQ 音乐智能理歌台 Logo" width="136" />

# QQ 音乐智能理歌台 · QQmusic-Smart-Sorter

**为 QQ 音乐自建歌单打造的本地智能风格排序与日常增量维护工作台**

AI 只做音乐理解与画像，确定性数学算法完成全局曲序编排 — 原地无损写回云端，手机与电脑官方 QQ 音乐 App 无缝生效（配合官方 Automix 听感倍增）

[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-0e5a44.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](pyproject.toml)
[![Platform: Windows & macOS](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS-b54522.svg)](#快速上手windows--macos)
[![Local-First](https://img.shields.io/badge/Local--First-127.0.0.1%20Only-157d5e.svg)](#安全隐私与合规红线)

</div>

---

## 为什么做这个工具？

QQ 音乐官方 App 的自建歌单仅支持按添加时间、歌名、歌手等静态字段排序或手动拖动；高频加歌后，歌单很容易变成上一首高燃摇滚、下一首深夜慢情歌的“风格大杂烩”。

**QQ 音乐智能理歌台** 坚持一条核心原则：**AI 只负责「理解与打标」，数学算法负责「全局确定性排序」**：

- **100% 不丢歌、不重复、零幻觉**：绝不直接让 LLM 输出曲目顺序，而是融合 QQ 音乐官方信号 + AI 结构化音乐画像与语义向量（SQLite 永久缓存）构建相似度矩阵 $S(i, j)$，再由毫秒级确定性算法给出全排列并强制通过数学不变量校验。
- **原地无损写回官方云端**：基于 [`L-1124/QQMusicApi`](https://github.com/L-1124/QQMusicApi) 原生 `SeqSonglist` 接口原地重排（完整保留歌单 ID、封面、收藏与「我喜欢」红心歌单），同步后打开手机/电脑官方 App 即可原汁原味听歌。
- **不循环论证的「排序实证对比」**：不只给你看内部打分，而是直接用 **排前最跳戏 Top 3 硬切 vs 排后新邻接** 与 **6 项独立外部客观指标**（能量骤变次数、官方真实 BPM 倍频跨度、语种硬切次数、QQ 音乐官方相似图谱/公共歌单共现命中率、年代跨度与尾→首循环接缝）让你肉眼直验效果。

---

## 界面一览（本地 Web Studio）

> 暖燕麦编辑室风格 · 零 npm / 零构建 · 常驻内存 < 100 MB · 0.8s 极速零黑框启动

<p align="center">
  <img src="docs/images/studio-overview.png" alt="QQ 音乐智能理歌台主界面" width="96%" />
</p>

<details>
<summary><b>展开查看：能量/情绪走势对比图、曲目拖拽微调与「排序前后实证对比」弹窗</b></summary>
<br/>
<p align="center">
  <img src="docs/images/studio-chart-table.png" alt="能量走势对比图与曲目细节表" width="96%" />
</p>
<p align="center">
  <img src="docs/images/studio-sort-proof.png" alt="排序前后实证对比弹窗" width="96%" />
</p>
</details>

---

## 核心亮点

### 1. 7 种确定性听歌模式 + 列表循环闭环衔接 + 全模式锁位 & 拖拽微调
- **`smooth_flow` 丝滑渐变**：多起点贪心 + 精确 $O(1)$ 边界增量 2-Opt / Or-Opt，相邻曲目无缝过渡（36 首约 ~32 ms）。
- **`style_blocks` 曲风分块**：均衡紧凑层次聚类 + 簇间最优串联 + 精确 DP 方向翻转，杜绝畸形分块。
- **`mood_arc` 情绪起伏曲线**：按“热身 → 渐燃 → 高潮 → 舒缓收尾”编排听感弧线。
- **`active_to_calm` 由动入静 / `calm_to_active` 由静入动**：线性递减或递增的能量过渡。
- **`smart_shuffle` 智能防腻洗牌**：打散高占比歌手扎堆连播，同时守住切歌流畅度底线。
- **`incremental_insert` 增量精准插空**：日常加新歌后**保持老歌相对顺序 100% 不动**，把每首新歌精准插入最契合的间隙（多歌单发现新歌时支持**连处理队列**逐单归位）。
- **🔁 列表循环尾→首闭环衔接（`#N → #1`）**：循环友好模式默认将“尾曲 → 首曲”纳入精确闭环优化，单歌单循环播完不断档，UI 一键开关。
- **任意锁位 + 鼠标直接拖拽**：一键锁定开场/压轴锚点，或按住曲目行直接上下拖拽，<20 ms 实时重算接缝分与曲线。

### 2. 非循环论证「排序前后实证对比」
- **独立外部客观指标**：对比排前与排后的能量骤变（`Δ能量 ≥ 3.5`）、QQ 音乐官方真实 BPM 倍频跨度（支持 70↔140 半拍衔接）、官方语种硬切次数、QQ 音乐官方相似图谱与热门歌单共现命中率、发行年代跨度与尾→首循环接缝。
- **排前最跳戏 Top 3 硬切 vs 排后新去处**：直观展示原本最突兀的 3 处切歌，以及排序后两首歌分别移到了哪里、前后新接了什么歌。
- **0 存在感跨专辑同名重复提醒**：仅当检出同一首歌跨专辑/精选集/多版本重复收录（QQ 音乐防重仅拦同 `song_id`）时中性附带展示，平时完全隐藏；绝不对翻唱/Live 贴“不健康”标签。

### 3. 四路融合相似度矩阵（含离线客观验证）
| 信号来源 | 默认权重 | 说明 |
| :--- | :---: | :--- |
| **AI 语义向量** | 40% | 默认 `gemini-embedding-2` (768 维) 或 OpenAI 向量；无 Key 自动降级中英文 2-3 gram TF-IDF |
| **连续音乐属性 + 倍频 BPM** | 30% | `(能量, 情绪, 速度感, 原声度)` 欧氏距离 + QQ 音乐官方倍频感知 BPM |
| **QQ 音乐官方图谱与歌单共现** | 20% | 官方直连相似边 + 相似邻域 Jaccard + 公共热门歌单共现（无交集时平滑重分配至其余三路） |
| **语种、年代与 8 类版本质感** | 10% | 官方语种平滑 + 发行年代衰减 + 精准区分原唱 / 原唱 Live / 翻唱 Live / 合唱 Live / 翻唱 / Remix / 不插电 / 伴奏 |

> 在 3 个真实多语种/跨曲风歌单（共 91 首）离线盲测中，相对乱序基线：`40/30/20/10` 将能量骤变硬切降低 **67%**、相邻平均能量落差降低 **43.5%**、语种硬切降低 **71.4%**，同时将 QQ 音乐官方相似图谱/公共歌单共现命中率从 **31.8% 提升至 80.7%**。

### 4. 彻底摆脱终端的桌面级本地体验（Windows + macOS）
- **网页端内置三通道扫码登录**：微信 / QQ / QQ 音乐手机 App 随时在网页右上角扫码登录、切换多账号（歌单目录按 `musicid` 无损隔离归档，底层曲库公共知识同设备共享 0 重复计费）。
- **网页端轻量化 AI 设置弹窗**：点右上角 AI 芯片即可切换引擎/模型/思考深度、填写脱敏 API Key 并一键单曲实测连通性，原子写回 `.env` 即时热生效。
- **SQLite 跨歌单永久缓存 + 时间戳指纹秒筛**：每首歌终身仅查一次原生信息与 AI 画像；重开页面 <30 ms；同步检查新歌时对比云端 `(songnum, update_time)` 0 请求跳过未改动歌单。
- **WebSocket 休眠保活 & 关页自动退出**：后台最小化永不误杀、系统休眠唤醒自动恢复长连接，关闭全部页面 14 秒后后台优雅退出不占内存。
- **完整支持「我喜欢」（`dirid=201`）**：全面开放 4 道安全锁保护的排序与原地写回（删除硬护栏永久锁定）。

---

## 快速上手（Windows + macOS）

> 本项目面向桌面端用户聚焦 **Windows** 与 **macOS**（需要 **Python 3.11+**）。

### 第 1 步：安装依赖

推荐使用极速包管理器 [`uv`](https://docs.astral.sh/uv/)（或使用标准 `python -m venv` + `pip`）：

```bash
# 克隆仓库
git clone https://github.com/GXXSqly/QQmusic-Smart-Sorter.git
cd QQmusic-Smart-Sorter
```

**Windows (PowerShell)：**
```powershell
uv venv .venv --python 3.12
uv pip install --python .\.venv\Scripts\python.exe -e ".[all]"
```

**macOS (Terminal)：**
```bash
uv venv .venv --python 3.12
uv pip install --python ./.venv/bin/python -e ".[all]"
```

<details>
<summary>使用标准 pip 安装（不装 uv）</summary>

```bash
# Windows
python -m venv .venv
.\.venv\Scripts\pip.exe install -e ".[all]"

# macOS
python3 -m venv .venv
./.venv/bin/pip install -e ".[all]"
```
</details>

### 第 2 步：选择 AI 模式（零配置 vs 自带 API Key）

启动后也可以直接在网页右上角 **⚙ AI 引擎** 弹窗里可视化配置与测试，或复制 `.env.example` 为 `.env`：

| 方案 | 费用 / 门槛 | 适用人群 | 配置方式 |
| :--- | :--- | :--- | :--- |
| **路径 A：零 API Key 原生模式** (`native_only`) | **0 费用 / 零配置** | 想立刻试用或不想申请 Key | 直接启动，在网页右上角选「无 API Key 原生模式」即可，基于 QQ 音乐官方流派/标签/BPM/图谱排序 |
| **路径 B：BYOK · Gemini 主力**（推荐） | 按量极省（SQLite 永久缓存，整理百首歌 < \$0.1） | 追求极致听感、曲风细腻度与 8 类版本识别 | 在 [Google AI Studio](https://aistudio.google.com/apikey) 申请 `GEMINI_API_KEY`（默认 `gemini-4-neon` + `gemini-embedding-2`；亦支持 Google Cloud Vertex AI） |
| **路径 C：BYOK · OpenAI 兼容 / 本地模型** | 自由选择 | 已有 DeepSeek / OpenAI / Qwen / Ollama / 本地模型 | 填入 `Base URL`、模型名与 Key（本地模型可留空 Key） |

### 第 3 步：一键启动本地 Web Studio

启动后会自动在系统默认浏览器打开 **`http://127.0.0.1:8799`**（端口占用时自动顺延），点击右上角 **扫码登录**（支持微信 / QQ / App）即可开始整理：

- **Windows（0 闪窗双击启动）**：
  - 直接双击根目录 **`启动歌单整理.bat`**（或无闪烁 **`启动歌单整理.vbs`**）；
  - 想在桌面创建带水晶磁带图标的 0ms 无黑框快捷方式，可运行：
    ```powershell
    .\.venv\Scripts\python.exe scripts\build_macos_app.py --win-shortcut
    ```
- **macOS（双击启动 / 原生 `.app` 应用）**：
  - 首次赋予执行权限后双击 **`启动歌单整理.command`**：`chmod +x 启动歌单整理.command`；
  - 或一键生成零终端原生 macOS `.app` 应用包（带水晶磁带图标，可拖进「应用程序」或程序坞）：
    ```bash
    ./.venv/bin/python scripts/build_macos_app.py
    ```
- **命令行直接启动**：
  ```bash
  qmss ui                    # 默认浏览器打开 http://127.0.0.1:8799
  qmss ui --app --auto-exit  # 可选独立无地址栏窗口 + 关窗 14 秒自动退出
  ```

---

## CLI 命令行速查

除了 Web Studio，所有核心能力同样通过共享服务层完整提供给 `qmss` 命令行（默认全部为安全 `--dry-run` 预演）：

```bash
qmss ui                                    # 启动本地 Web Studio (127.0.0.1:8799)
qmss login --method wx                     # 终端扫码登录（wx / qq / mobile），凭证加密入钥匙串
qmss whoami                                # 查看脱敏登录态并自动续期
qmss check-ai                              # 单曲实测当前 AI 引擎连通性与画像输出
qmss playlists                             # 只读列出全部自建歌单与本地基线状态
qmss compare dir:53                        # 单次读取 1 秒横向对比全部 6 种听歌模式
qmss proof dir:53 --mode smooth_flow       # 输出非循环「排序前后实证对比」报告
qmss sort dir:53 --mode smooth_flow        # 安全预演 (--dry-run)，支持 --lock 14:1 与 --loop/--no-loop
qmss sort dir:53 --mode smooth_flow --apply # 经过 4 道安全锁校验 + 自动快照后原地同步云端
qmss diff                                  # 时间戳指纹秒筛巡检所有已整理歌单的新增/删除变化
qmss cache --backfill-versions             # 查看本地 SQLite 曲库 / 按需增量补全旧缓存版本识别
qmss snapshots                             # 查看历史备份快照列表
qmss undo <snapshot_id> --apply            # 一键无损还原云端歌单顺序（支持 --allow-diff）
```

---

## 安全、隐私与合规红线

1. **开源协议（GPL-3.0）**：底层依赖 [`L-1124/QQMusicApi`](https://github.com/L-1124/QQMusicApi)（GPL-3.0），本项目同步遵循 **GPL-3.0** 协议开源。
2. **严格的能力边界**：本项目**仅用于个人自建歌单的元数据分析、智能排序与顺序同步**；**绝不包含**任何音频下载、VIP/绿钻破解、付费绕过或音频直链暴露功能。
3. **纯本地运行 & 凭证零暴露**：
   - Web UI 严格仅监听 **`127.0.0.1`** 本机回环地址，绝不对外网暴露；
   - QQ 音乐登录态通过系统钥匙串（Windows 凭据管理器 / macOS Keychain，含 Windows 2560B 上限自动分片）加密存储，绝不写明文文件、绝不回传给浏览器；
   - AI 打标仅发送公开脱敏后的歌曲文本元数据（歌名、歌手、流派、BPM、清洗后标签与简短歌词片段），绝不发送账号 Cookie 或登录凭证；
   - `.env`、`data/`、`snapshots/`、`docs/LOCAL_CONTEXT.md` 均被 `.gitignore` 严格隔离，并由 CI 自动运行 `scripts/audit_privacy.py` 守卫。
4. **写回云端四道安全锁（`SeqSonglist` 铁律）**：
   - ① **实时全量核验**：写回前强制重新拉取云端歌单，断言曲目总数与多重集 100% 严格一致（杜绝漏传/异曲错位）；
   - ② **写前自动快照**：每次写回前强制在 `snapshots/` 落盘完整原顺序 JSON 备份；
   - ③ **显式预览确认**：默认只读预演，绝不静默改写云端歌单；
   - ④ **写后回读校验 & 一键还原**：写回后延迟回读云端逐首比对，随时支持 `undo` 无损恢复。

---

## 演进路线与致谢

- [x] **Phase 0 ~ Phase 2.8**：协议验真、SQLite 跨歌单永久缓存、三合一 BYOK 引擎、7 种确定性模式 + 闭环衔接、暖燕麦本地 Web Studio、网页端内置扫码 & 设置弹窗、WebSocket 休眠保活 & 0.8s 零黑框启动、「我喜欢」全保护支持。
- [x] **Phase 2.9（非循环排序实证对比）**：砍除旧版说教式「歌单体检」，升级为外部客观指标 + Top 3 硬切对比 + 0 存在感跨专辑同名提醒。
- [x] **Phase 3（开源发布基线）**：双平台（Windows + macOS）文档与 CI、全仓隐私自动审计与零隐私演示文档。
- [ ] **Phase 4（按需选修）**：无头 Google Colab 声学特征补充（纯音乐/冷门电音真实 BPM 与调性）、可选薄层 MCP Server、四路权重微调滑块。

### 致谢
- 衷心感谢 [`L-1124/QQMusicApi`](https://github.com/L-1124/QQMusicApi) 开源社区对 QQ 音乐协议的持续维护与 `SeqSonglist` 接口支持。
- 欢迎查阅 [CONTRIBUTING.md](CONTRIBUTING.md) 参与改进、提交 Issue 或 PR！
