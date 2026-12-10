# QQmusic-Smart-Sorter

> 为 QQ 音乐自建歌单打造的本地智能风格排序与日常增量维护工具 —— 让你在手机和电脑官方 QQ 音乐 App 里继续原汁原味听歌，同时告别高频增删带来的“风格大杂烩”。

## 合规与安全声明

- **开源协议**：本项目基于 [`L-1124/QQMusicApi`](https://github.com/L-1124/QQMusicApi)（GPL-3.0），遵循 **GPL-3.0** 协议开源。
- **能力边界**：本项目**仅用于个人自建歌单的元数据分析、智能排序与顺序同步**；**绝不包含**任何音频下载、VIP/绿钻破解、付费绕过或音频直链暴露功能。
- **隐私与凭证安全**：
  - 纯本地运行（Web UI 仅绑定 `127.0.0.1` 回环地址），扫码登录后凭证通过本机系统钥匙串（Windows 凭证管理器 / `keyring`）加密保存，不写入明文仓库。
  - AI 打标仅发送脱敏后的歌曲文本元数据（歌名、歌手、流派、BPM、清洗后标签与简短歌词片段），绝不向任何云端 LLM 发送账号 Cookie 或登录态。
  - 写回云端前强制落盘原顺序 JSON 快照、全量歌曲集合一致性校验与 `--dry-run` 预演，写回后自动回读校验，随时支持一键 `undo` 无损还原。

## 核心特性

- **7 种听歌风格模式**（面向 10~40 首日常歌单深度打磨，全部支持 **手动锁定位次 `--lock` / Web UI `🔒` 锚点**）：
  1. `smooth_flow` **丝滑渐变**：多起点贪心 + 2-Opt + Or-Opt 路径优化，相邻曲目无缝衔接
  2. `style_blocks` **曲风分块**：均衡紧凑聚类分区，块间最优串联 + DP 边界翻转
  3. `mood_arc` **情绪曲线**：按“热身 → 渐燃 → 高潮 → 舒缓收尾”编排起伏
  4. `active_to_calm` **由动入静**：高能开场，平滑沉静收尾
  5. `calm_to_active` **由静入动**：轻柔起调，渐进升温提神
  6. `smart_shuffle` **智能防腻洗牌**：打散同歌手扎堆（含高占比歌手均匀分散）且守住过渡流畅底线
  7. `incremental_insert` **增量精准插空**：日常加歌后**保持老歌相对顺序 100% 不动**，将新歌精准插入最契合的间隙
- **BYOK 统一 AI 抽象层 + 零门槛基础模式**：
  - 默认支持 `google-genai`（**`gemini-4-neon`** 批量结构化打标 + **`gemini-embedding-2`** 768 维语义向量，兼容 Google AI Studio 与 Vertex AI）
  - 兼容任意 OpenAI 兼容端点（DeepSeek / OpenAI / Qwen / Ollama / 本地 Strata）
  - 内置 `native_only` **无 API Key 原生标签模式**（基于 QQ 音乐官方流派、BPM、相似歌曲图谱与词频向量）
- **本地 SQLite 全局永久缓存 + 多歌单变更巡检 + 极简本地 Web UI**：
  - 每首歌跨歌单共享缓存，终身只查一次原生信号与 AI 画像
  - `qmss diff` 一键巡检所有已跟踪歌单的增删变化
  - `qmss compare` 单次读取 1 秒横向对比全部 6 种模式
  - `qmss ui` 启动极简本机 Studio（能量/情绪双曲线 SVG 图、实时锁位重排、一键同步与快照回滚）

## 快速开始

```powershell
# 1. 创建虚拟环境并安装完整依赖
uv venv .venv
uv pip install --python .\.venv\Scripts\python.exe -e ".[all,dev]"

# 2. 复制环境变量模板并填入你自己的 GEMINI_API_KEY（或留空使用 --provider native_only）
Copy-Item .env.example .env

# 3. 扫码登录 QQ 音乐（凭证加密保存至 Windows 凭证管理器）
.\.venv\Scripts\qmss.exe login --method wx

# 4. 启动极简本地 Web UI（推荐，自动打开 http://127.0.0.1:8765）
.\.venv\Scripts\qmss.exe ui

# 或者直接使用 CLI：
.\.venv\Scripts\qmss.exe playlists                          # 查看所有自建歌单
.\.venv\Scripts\qmss.exe compare dir:53                     # 1秒对比全部6种听歌模式
.\.venv\Scripts\qmss.exe sort dir:53 --mode smooth_flow     # 安全预演 (--dry-run)
.\.venv\Scripts\qmss.exe sort dir:53 --mode smooth_flow --apply  # 自动快照并同步云端
.\.venv\Scripts\qmss.exe diff                               # 巡检所有歌单增删变化
.\.venv\Scripts\qmss.exe snapshots                          # 查看历史备份快照
.\.venv\Scripts\qmss.exe undo <snapshot_id> --apply         # 一键无损回滚
```

## 开发路线图

- [x] **Phase 0**：项目骨架、扫码登录 + `keyring` 加密保存、隔离测试歌单端到端协议验真（`SeqSonglist` 原地重排实测通过）
- [x] **Phase 1**：SQLite 永久特征缓存、三合一 AI Provider（`gemini-4-neon` + `gemini-embedding-2` / OpenAI 兼容 / Native）、融合相似度与 7 种排序模式、自动快照与 `undo`
- [x] **Phase 2**：多歌单变更巡检（`qmss diff`）、1 秒全模式对比（`qmss compare`）、全模式曲目锁位（`--lock`）、算法精调与极简本地 Web UI（`qmss ui`）
- [ ] **Phase 3（可选进阶）**：针对纯音乐/冷门电音通过无头 Google Colab 补充真实声学特征（BPM/调性/音频向量）
