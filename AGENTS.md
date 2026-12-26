---
description: QQmusic-Smart-Sorter 项目跨会话持久化记忆中枢、架构红线、审美规范与交接协议（每次开启新会话自动加载）
---

# QQmusic-Smart-Sorter — 项目宪法与跨会话记忆中枢

> 本文件由 Antigravity 在打开本工作区时**自动加载**。无论当前是第 3 个、第 4 个还是第 N 个开发会话，都必须先遵守本文件的硬约束，并按需查阅 `docs/` 下的分层知识库，绝不遗忘早期已拍板的设计思路、踩坑经验与用户偏好。

---

## 1. 新会话启动必做（30 秒快速对齐上下文）

1. **先读现状**：开始任何开发或排查前，先阅读 [docs/CURRENT_STATE.md](docs/CURRENT_STATE.md)（了解当前进度、已知 Bug 与待办事项）。
2. **本机私有上下文**：如果存在本地文件 [docs/LOCAL_CONTEXT.md](docs/LOCAL_CONTEXT.md)（已加入 `.gitignore`，不进 Git），一并阅读以获取本机硬件、API 额度规则、本地快捷方式及历史会话索引。
3. **按需深读**：
   - 改架构 / 算法 / 接口 / 缓存前：读 [docs/PROJECT_MEMORY.md](docs/PROJECT_MEMORY.md) 与 [docs/DECISIONS.md](docs/DECISIONS.md)（避免推翻已拍板决策或重踩旧坑）。
   - 规划下阶段任务前：读 [docs/ROADMAP.md](docs/ROADMAP.md) 与 [docs/SESSION_LOG.md](docs/SESSION_LOG.md)。

---

## 2. 项目定位与核心设计哲学（绝不动摇）

- **项目名称 / 包名**：仓库 `QQmusic-Smart-Sorter`，Python 包 `qqmusic_smart_sorter`，CLI 命令 `qmss`，Web 品牌名 **「QQ 音乐智能理歌台」**。
- **核心场景**：面向单歌单 **10~40 首**、高频增删、手机 + 电脑官方 QQ 音乐 App 双端收听的个人自建歌单智能排序与日常增量维护工具（原地写回云端，配合官方 Automix 听感倍增）。
- **第一原则 —— AI 只做“理解与打标”，数学算法做“全局确定性排序”**：
  - **绝不**直接让 LLM 输出歌单排序结果（会漏歌、重复、产生幻觉）。
  - 流程固定为：QQ 音乐原生信号 + AI 结构化画像/语义向量（SQLite 永久缓存）→ 融合相似度矩阵 $S(i, j)$ → 确定性全排列算法（毫秒级、数学不变量保证 100% 不丢歌不重复）。
- **第二原则 —— BYOK 多引擎 + 零门槛兜底**：
  - 主力：`google-genai` SDK，默认 **`gemini-4-neon`**（`thinking_level=LOW`）+ **`gemini-embedding-2`**（768 维），双支持 Google AI Studio 与 Vertex AI。
  - 兼容：任意 **OpenAI 兼容端点**（DeepSeek / OpenAI / Qwen / Ollama / 本地 Strata）。
  - 兜底：**无 API Key 原生模式**（`native_only`），保证未来开源小白零配置也能用。

---

## 3. 不可逾越的合规与安全红线

1. **开源合规（GPL-3.0）**：底层依赖 `L-1124/QQMusicApi`（`qqmusic-api-python>=0.9.0`，GPL-3.0），本项目同步采用 **GPL-3.0**。
2. **能力边界红线**：**绝不做**音频下载、VIP/绿钻破解、付费绕过或音频直链暴露；仅做个人合法歌单的元数据分析、智能排序与顺序同步。
3. **隐私与凭证安全**：
   - Web UI 严格仅监听 **`127.0.0.1`** 回环地址，默认端口 **`8799`**（自动顺延，避开本机已占用的 `8765`）。
   - 登录凭证仅加密存于 OS 钥匙串（`keyring`，含 Windows 2560B 上限自动分片），绝不写明文文件、绝不返回给浏览器、绝不发送给任何 LLM。
   - `.env`、`data/`、`snapshots/`、`docs/LOCAL_CONTEXT.md` 必须始终被 `.gitignore` 忽略。
4. **写回云端四道安全锁（`SeqSonglist` 铁律）**：
   - ① 写回前实时重拉云端，断言 `len(live_songs) == declared_total` 且曲目多重集严格一致（`SeqSonglist` 漏传歌曲会打乱未提交项，混入异曲会报 `80095`）；
   - ② 写回前强制落盘 `snapshots/<dirid>_<timestamp>_<mode>.json`；
   - ③ 默认 `--dry-run` / 预览确认，绝不静默改写；
   - ④ 同步与撤销共用操作号、账号会话及独立快照，回读逐首核对 ID 和类型。未决只核验，禁止重发；解除暂停须绑定所见冲突。
   - 密钥与地址同源，换址清空所有等价键，保存须加锁验版本。关闭歌词禁抓取和外发旧片段。逐请求复核共享授权、账号代次及歌单身份（含补全、重试与降级）。
5. **测试安全铁律**：自动化测试与浏览器冒烟验收**绝不触碰用户任何真实歌单的写接口**（不得点击 Apply / Undo 或调用真实写回）；协议真机测试只能操作带 `[QMSS-Phase0-Test]` 前缀且受护栏保护的临时歌单。
6. **远程推送与提交隐私铁律**：今后任何功能更新或修复一律先在本地开发、自测与本地提交，**绝不得在未经用户亲自测试并明确确认没问题前执行 `git push` 推送到 GitHub**；本仓库 Git 提交邮箱必须固定为 GitHub `noreply` 隐私邮箱，严禁暴露个人邮箱，且未经用户允许不得修改仓库可见性（默认保持 Private 直到用户主动开放）。

---

## 4. 已实测踩坑清单（严禁回退或重犯）

1. **`song.ov` 不可靠**：QQ 音乐接口对大量正版原唱也返回 `ov == 0`，**禁止**用 `ov == 0` 判定翻唱。
2. **单曲 EP 误伤原唱**：`Remix 混音`、`不插电/改编`、`伴奏/纯音` 必须**严格仅匹配歌名与副标题**，不得匹配专辑名（否则如《TiK ToK》挂载专辑《TiK-Tok - Remixes》会被误判为 Remix）；演唱会 Live / 音综 / `(原唱: xxx)` 可匹配专辑名。
3. **`song.get_labels` 含大量噪声**：混杂“xxx人在听”、榜单与奖项文案，必须经过 `clean_official_labels()` 清洗。
4. **必须持久化 `device_path`**：创建 `qqmusic_api.Client` 必须传入 `device_path=settings.device_cache_path`（`data/qqmusic_device.json`），否则每次请求都会花 ~9 秒重协商 QIMEI + AndroidSession。
5. **时间戳指纹秒筛**：`list_created_playlists()` 单次请求自带精确到秒的 `update_time` 与 `songnum`，巡检时优先对比 `(songnum, update_time)` 跳过未改动歌单。
6. **数字歌单名防歧义**：用户存在纯数字命名的歌单（如 `37`、`38`），CLI 选择器必须保留 `dir:<dirid>` 精确语法与冲突拦截。
7. **排序算法性能**：`smooth_flow` 与曲线优化必须使用纯 Python 列表索引与 $O(1)$ 增量边界差计算，禁止在局部搜索内层全表重算或逐元素索引 NumPy 数组。
8. **`gemini-embedding-2` 批向量折叠**：多模态 `gemini-embedding-2` 传裸 `list[str]` 会整批折叠为 1 条向量导致被丢弃，批处理必须显式封装为 `[types.Content(parts=[types.Part.from_text(text=t)]) ...]` 并保留单条降级兜底。

---

## 5. UI / UX 与视觉审美铁律（用户已多轮明确拍板）

- **主视觉色系（已定稿，严禁改回暗色模式或纯冷白）**：
  - 暖燕麦奶咖画布（`#ebe6dc`）+ 暖羊皮纸侧边栏 + 暖米象牙白卡片/表格（`#faf7f0` / 暖砂表头 `#f1ebe0`）+ 柔顺暖象牙香槟头部微渐变（`#fbf8f1 → #f5efe2`，严禁混入诡异冷绿渐变）+ 一张深森绿主焦顺滑度卡。
  - **严禁**回退到深色/黑底界面，也不要改成冷瓷白苹果风。
- **徽章配色规范**：
  - **`★ 原唱`**：必须是典雅**暖香槟金底 + 深铜金字**（代表经典与版权，**绝不能用灰色**）。
  - **`新歌`（待归位标识）**：必须是浓郁**暖陶土 / 深赤陶实底（`#b54522`）配暖白字**，与主暖调和谐且不与暖金撞色（**绝不能用冷蓝色**）。
  - **精细版本区分（8 类）**：原唱、原唱 Live、翻唱 Live、原唱合唱 Live、翻唱、Remix 混音、不插电/改编、伴奏/纯音。
- **信息克制原则**：
  - 界面中**彻底隐藏**底层内部 ID（如 `dir:53`），仅后台静默使用；
  - 合并冗余入口（不设重复的「已缓存」按钮，不设重复的右侧「云端刷新」按钮，统一走左侧「同步云端 & 检查新歌」）；
  - 保留歌单头部 **2×2 真实专辑封面拼图** 与单曲 **42×42 真实专辑封面**；
  - 折线图保留 **能量对比 / 情绪对比 / 双维度同看** 三档切换与直白中文解释。
- **项目正式图标（已定稿）**：[assets/app_icon.png](assets/app_icon.png) / [assets/app_icon.ico](assets/app_icon.ico) —— 高定全透明水晶亚克力智能理歌磁带（深森绿铭牌 + 7 柱自然起伏情绪波浪叠加香槟金丝滑曲线 + `✦ ↑↓` 排序标 + 暖铜/墨绿双卷轴）。

---

## 6. 跨会话持续传承协议（每个新会话结束前必须执行）

为了确保第 3、第 4、第 N 个会话永远不会遗忘任何会话里的关键演化：

1. **每次完成一个阶段/重要功能、修掉隐蔽坑、或用户说“整理记忆 / 准备开新会话”时，必须同步更新**：
   - 更新 [docs/CURRENT_STATE.md](docs/CURRENT_STATE.md)：最新已完成清单、测试数、已修复/新发现的 Bug 与下步优先项；
   - 若有新的架构、算法、技术选型或视觉拍板：向 [docs/DECISIONS.md](docs/DECISIONS.md) 追加一条带编号的新 `ADR-XXX`（写清决定、理由与被否决方案）；
   - 向 [docs/SESSION_LOG.md](docs/SESSION_LOG.md) 追加简明的一段本次会话摘要（做了什么、改了哪些关键文件、遗留什么）；
   - 若涉及全局硬红线或长期坑，提炼 1–2 行同步到本 `AGENTS.md`（**始终将本文件控制在 10 KB 以内，严禁堆砌长篇流水账**）。
2. **隐私隔离原则**：任何涉及用户私人账号信息、个人账单额度、本机私有路径或私人歌单名的内容，**只能**写入被 `.gitignore` 忽略的 `docs/LOCAL_CONTEXT.md`，绝不写入 `AGENTS.md` 或公开 `docs/`。
3. **验证习惯**：任何源码改动后，必须运行 `.\.venv\Scripts\pytest.exe` 与 `.\.venv\Scripts\ruff.exe check src tests scripts` 全绿后再交付。
