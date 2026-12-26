<div align="center">

<img src="assets/app_icon.png" alt="QQ 音乐智能理歌台 Logo" width="128" />

# QQ 音乐智能理歌台 · QQmusic-Smart-Sorter

**让 QQ 音乐自建歌单从“风格大杂烩”变成丝滑连贯的私人电台**

AI 只做音乐理解与画像，确定性数学算法完成全局曲序编排 — **100% 不丢歌、不重复、零幻觉**，原地无损写回云端，手机与电脑官方 QQ 音乐 App 同步生效（配合官方 Automix 听感倍增）

[![Download: Windows & macOS](https://img.shields.io/badge/Download-Windows%20%7C%20macOS%20%E5%85%8D%E8%A3%85%E4%B8%80%E9%94%AE%E5%8C%85-0e5a44.svg)](https://github.com/GXXSqly/QQmusic-Smart-Sorter/releases/latest)
[![License: GPL v3](https://img.shields.io/badge/License-GPLv3-157d5e.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776ab.svg)](pyproject.toml)
[![Platform: Windows & macOS](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS-b54522.svg)](#quick-start)
[![Local-First](https://img.shields.io/badge/Local--First-127.0.0.1%20Only-52635c.svg)](#why-qr-is-safe)

**简体中文** | [English](README_EN.md) · [v0.2.0 更新说明](docs/releases/v0.2.0.md)

[⬇️ 免装一键包下载](#quick-start) · [🎬 18 秒演示](#demo-preview) · [🔐 扫码为什么安全](#why-qr-is-safe) · [🧪 纯国语爆剧实证](#algorithm-proof) · [📸 全流程画廊](#ui-gallery) · [🎮 零账号试玩](#offline-demo)

</div>

---

<a id="demo-preview"></a>

## 🎬 18 秒看懂它能干什么

QQ 音乐官方 App 仅支持按添加时间、歌名、歌手静态排序；高频加歌后，歌单很容易变成上一首高能摇滚、下一首深夜悲情古风的“跳戏现场”。

**QQ 音乐智能理歌台** 用 **暖燕麦本地 Web 工作台（零 npm 构建 · 内存 < 100 MB · 0.8s 零黑框秒启）** 帮你毫秒级预览 7 种听歌模式、鼠标拖拽微调、用独立外部指标验货，满意后再经过 4 道安全锁原地同步回官方云端：

<p align="center">
  <img src="docs/images/studio-demo.gif" alt="QQ 音乐智能理歌台 18 秒交互演示：纯国语爆剧 OST 自然聚类、7 模式切换与实证对比" width="96%" />
</p>

<a id="offline-demo"></a>

> 🎮 **不想先登账号？免装包自带一键离线沙盒，源码用户一条命令也可 10 秒零风险亲手试玩：**
> ```bash
> # 免装一键包：Windows 直接双击「零账号体验演示.bat」 / macOS 运行 .app 内的 --demo
> # 源码安装用户：
> qmss ui --demo
> ```
> **0 QQ 音乐账号 · 0 API Key · 0 联网** —— 内置 4 个零隐私公开示例歌单（主打 **「国语爆剧金曲 · 经典 OST 混搭」**，100% 由真实 QQ 音乐公开曲库与 Gemini 768 维向量实跑生成；另含「深夜自驾 · 华语欧美混搭」「周末微醺 · 华语精选（含 +2 首新歌待插空）」「我喜欢」），所有操作运行在独立临时沙盒目录，退出自动清理，绝不触碰你的真实账号或任何本地配置。

---

<a id="why-qr-is-safe"></a>

## 🔐 为什么在本机扫码登录是安全的？（原理全公开）

很多人看到开源工具要求“微信 / QQ 扫码登录”，第一反应都会犹豫：**“扫了会不会盗号？凭证会不会传给作者或 AI？会不会把我的珍藏歌单弄乱甚至删光？”**

先跑 `qmss ui --demo` 只能帮你确认“这工具好不好用”；真正让你敢扫真账号的，是把底层通信、存储与写回原理彻底摊开给你看：

```mermaid
flowchart LR
    Phone["📱 手机微信 / QQ 扫码"] -->|直连官方授权| QQ["🎵 QQ 音乐官方服务器"]
    Local["💻 你的本机 127.0.0.1:8799\n（无作者服务器 · 无第三方中转）"] <-->|点对点直连读写| QQ
    Local -->|仅加密存本机系统钥匙串\n不落明文 · 不回传浏览器| Keychain["🔐 Windows 凭据管理器 /\nmacOS Keychain"]
    Local -->|可能发送歌曲资料及最多 4 个关联歌单标题\n开启歌词时还可能发送最多 140 字歌词片段\n绝不发送登录凭证| AI["✨ 可选 AI 引擎 / 或完全离线无 Key"]
```

| 你最担心的风险 | 本项目的真实底层机制（全部源码可自查） |
| :--- | :--- |
| **1. 会不会有作者服务器盗取我的账号或 Cookie？** | **绝对没有中间服务器。** 程序完全运行在你自己电脑上，Web 服务严格只绑定回环地址 **`127.0.0.1`**（局域网和外网根本连不上）。扫码二维码由你本机直接向 QQ 音乐官方接口申请，数据全程只在 **「你的电脑 ↔ QQ 音乐官方」** 之间直连，不经过作者或任何第三方节点（源码见 [`auth/qr_login.py`](src/qqmusic_smart_sorter/auth/qr_login.py) 与 [`qqmusic/client.py`](src/qqmusic_smart_sorter/qqmusic/client.py)）。 |
| **2. 扫码会拿到我的密码吗？登录态存哪了？** | **全程不碰你的微信 / QQ 密码。** 扫码只换取 QQ 音乐临时登录凭证，并直接加密锁进操作系统原生钥匙串（Windows 凭据管理器 / macOS Keychain），做到 **“三不外传”**：① **不落明文文件**（项目文件夹绝不存明文 Cookie）；② **不回传浏览器网页**（前端 JS 看不到真实凭证）；③ **绝不发给 AI 模型**（外部分析可能包含歌曲资料、最多 140 字歌词和 4 个关联歌单标题）。随时可点右上角「退出登录」一键清除本机凭证，也可在手机微信/QQ 端直接下线（源码见 [`auth/keyring_store.py`](src/qqmusic_smart_sorter/auth/keyring_store.py)）。 |
| **3. 扫完码会不会直接乱改或误删我的歌单？** | **扫码后默认 100% 只读，且全代码库永不调用删歌接口。** 登录后软件只会只读拉取你的歌单列表，绝不会静默改动任何内容。只有当你亲手预览、验完指标、手动点击确认同步后，才会调用官方原地重排接口 `SeqSonglist`（该接口只调整顺序、不删歌），并强制经过 **4 道安全锁**：写前重拉云端核验曲目 100% 不增不减 → 本地 `snapshots/` 自动落盘完整 JSON 原顺序备份 → 写后延迟回读逐首校验 → 还原前预览并确认顺序差异，已删除歌曲无法找回（源码见 [`services/playlist_service.py`](src/qqmusic_smart_sorter/services/playlist_service.py)）。 |
| **4. 我怎么验证你说的都是真的？** | 本项目采用 **GPL-3.0 协议 100% 开源**，核心代码不到几千行且模块化清晰，内置自动化隐私审计脚本 [`scripts/audit_privacy.py`](scripts/audit_privacy.py)。你可以自己审源码、用系统网络监视器看本机外连目标，也完全可以先在 QQ 音乐里新建一个 5 首歌的临时小歌单试排一次，亲眼确认无误后再整理主力歌单。 |

---

<a id="algorithm-proof"></a>

## 🧪 为什么相信这套排序算法？（绝非 AI 玄学套壳）

许多同类工具直接把整张歌单丢给大模型“帮我排个序”——结果常常**漏歌、重复、凭空幻觉，而且根本说不清为什么这样排**。本项目采用完全不同的工程路线：**AI 只负责「理解每首歌与打标」，确定性数学算法负责「全局全排列」**，并内置**非循环论证的外部指标验货**。

### 1. 3 秒肉眼直验：近几年纯国语爆剧 OST 的「真实自然汇聚」

为了杜绝“拿中/日/韩多语种取巧”或“编造理想假数据”，我们在 `qmss ui --demo` 的主打歌单中选了 **4 部近几年国民级纯国语爆剧** 的高传唱度金曲（《长相思》《去有风的地方》《难哄》《庆余年》各 3 首，共 **12 首、11 位歌手/乐队、100% 纯国语**），先彻底交错打乱（相邻 0 对同剧），再交由生产引擎计算：

- **100% 真实线上数据，绝不编造**：所有曲目的官方流派、标签、BPM、相似曲图谱与热门歌单共现均实时采自 QQ 音乐公开曲库；音乐画像与 768 维语义向量由 `gemini-4-neon` + `gemini-embedding-2` 真实推理落盘（原始数据公开于 [`demo_ost_real_data.json`](src/qqmusic_smart_sorter/services/demo_ost_real_data.json)，已剥离版权歌词）。
- **三大反作弊实证细节**：
  1. **零语种作弊**：12 首全部为**纯国语**（官方语种硬切 `0 → 0`），没有任何语种分界捷径；
  2. **零专辑名作弊**：《庆余年》的 3 首歌分属跨越 5 年的 3 张独立单曲专辑（`《借过一下》`2024、`《一念一生》`2019、`《余年》`2019），且由周深、李健、肖战 3 位不同歌手演唱，依然稳稳聚在一起；
  3. **零歌手名作弊**：**郁可唯**同时献唱了《长相思》（`#1`）与《去有风的地方》（`#4`），算法并未机械把同歌手绑在一起，而是按编曲气质与情绪温度分别归入「仙侠悲情古风」与「田园清新治愈」两段。

> **诚实说明**：算法代码中**没有任何一条“按剧名或专辑名硬分组”的规则**。在大家日常更庞杂的真实歌单里，两部剧之间若有听感相近的歌曲自然穿插过渡是完全正常、甚至更顺耳的现象；本组 12 首纯国语真实数据在零分剧规则下自然收敛为 **3+3+3+3 完整汇聚**，直观说明四路融合相似度矩阵确实读懂了每首歌的音乐质感与大众听感共现。

| 位次 | 排前完全交错乱序（相邻 0 对同剧 · 动静骤变 2 次） | 排后 `丝滑渐变流`（纯国语 · 零分剧规则 · 真实数据自然 3+3+3+3 成环） |
| :---: | :--- | :--- |
| **#1** | 《一念一生》· 李健（庆余年 · 国风民谣 · 能 4.8 · 105 BPM） | 🏮 **《长相思》** · **郁可唯**（**长相思** · 仙侠古风抒情 · 能 4.2 · 情 2.8 · 59 BPM） |
| **#2** | 《任性》· 五月天（难哄 · 流行摇滚 · 能 6.5） | 🏮 **《等不到的等待》** · **檀健次**（**长相思** · 古风悲情抒情 · 能 4.8 · 情 2.2） |
| **#3** | ⚡ 《摇篮谣》· 斯斯与帆（去有风的地方 · 民谣 · 能 2.5 · 84 BPM） | 🏮 **《万物不如你》** · **张杰**（**长相思** · 古风影视抒情 · 能 6.2 · 情 3.5 · 80 BPM） |
| **#4** | ⚡ 《万物不如你》· 张杰（长相思 · 古风抒情 · 能 6.2 · 80 BPM） | 🍃 **《去有风的地方》** · **郁可唯**（**去有风的地方** · 治愈抒情 · 能 3.8 · 情 6.5 · 65 BPM） |
| **#5** | 《余年》· 肖战（庆余年 · 古风抒情 · 能 5.2 · 98 BPM） | 🍃 **《摇篮谣》** · **斯斯与帆**（**去有风的地方** · 方言独立民谣 · 能 2.5 · 情 6.2 · 84 BPM） |
| **#6** | 《像晴天像雨天》· 汪苏泷（难哄 · 浪漫甜宠 · 能 5.5） | 🍃 **《好好的》** · **萨吉**（**去有风的地方** · 治愈轻民谣 · 能 4.2 · 情 6.8 · 84 BPM） |
| **#7** | 《去有风的地方》· 郁可唯（去有风的地方 · 治愈抒情 · 能 3.8 · 65 BPM） | 🌙 **《只在今夜》** · **毛不易**（**难哄** · 都市治愈民谣 · 能 3.6 · 情 5.8） |
| **#8** | 《等不到的等待》· 檀健次（长相思 · 古风悲情 · 能 4.8） | 🌙 **《像晴天像雨天》** · **汪苏泷**（**难哄** · 浪漫甜宠流行 · 能 5.5 · 情 7.2） |
| **#9** | ⚡ 《借过一下》· 周深（庆余年 · 宿命国风 · 能 6.2） | 🌙 **《任性》** · **五月天**（**难哄** · 华语流行摇滚 · 能 6.5 · 情 6.2） |
| **#10** | ⚡ 《只在今夜》· 毛不易（难哄 · 都市民谣 · 能 3.6） | ⚔️ **《借过一下》** · **周深**（**庆余年** · 宿命感国风 · 能 6.2 · 情 4.8 · 独立单曲） |
| **#11** | ⚡ 《好好的》· 萨吉（去有风的地方 · 治愈轻民谣 · 能 4.2 · 84 BPM） | ⚔️ **《一念一生》** · **李健**（**庆余年** · 国风民谣抒情 · 能 4.8 · 情 5.0 · 105 BPM · 独立单曲） |
| **#12** | ⚡ 《长相思》· 郁可唯（长相思 · 仙侠古风 · 能 4.2 · 59 BPM） | ⚔️ **《余年》** · **肖战**（**庆余年** · 古风影视抒情 · 能 5.2 · 情 4.5 · 98 BPM · 独立单曲）🔁 → **#1** |

*实拍重排后的完整 12 曲表（注意左侧每一行的 `原 #12 / 原 #8 / 原 #4` 原始位次、两首郁可唯各自归位不同剧段，以及末行 `🔁 0.616` 闭环尾接首）：*

<p align="center">
  <img src="docs/images/studio-ost-table.png" alt="国语爆剧金曲 OST 真实数据自然汇聚 3+3+3+3 完整曲目表" width="96%" />
</p>

### 2. 不循环论证：完整版「排序前后实证对比」

仅仅告诉你“内部顺滑分从 `0.564` 涨到 `0.662`（`+17.5%`）”属于自说自话。点击界面上的 **「排序实证对比」**，系统会独立计算 **6 项外部客观指标**，并把 **排前最跳戏 Top 3 硬切红框** 与 **排后各自的新前后邻接绿框** 逐一摊开给你肉眼验货：

- **能量骤变硬切（`Δ能量 ≥ 3.5`）**：`2 → 0 次`（相邻平均能量落差 `1.64 → 1.18`，最大落差 `4.0 → 2.4`）
- **QQ 音乐官方真实 BPM 跨度**：`15.7 → 10.2 BPM`（平均步幅缩小 `5.5 BPM`，覆盖 7/12 首官方有值曲目）
- **QQ 音乐官方大数据认证顺耳切歌**：`4 → 7 对`（命中率 `36.4% → 63.6%`，直连相似曲 `0 → 1` 对、共现热门歌单 `4 → 6` 对）
- **相邻发行年代差**：`2.2 → 0.7 年`（收窄 `1.5 年`） · **官方语种**：`纯国语 0 → 0` · **排前最跳戏 Top 3**：**3/3 全部拆开**

<p align="center">
  <img src="docs/images/studio-sort-proof.png" alt="完整版排序前后实证对比：6 项独立客观指标与排前最跳戏 Top 3 前后邻接对照" width="90%" />
</p>

### 3. 一图看懂底层架构与四路融合矩阵

```mermaid
flowchart LR
    A["QQ 音乐官方原生信号\n流派 · 清洗标签 · BPM · 相似曲图谱 · 热门歌单"] --> C["四路融合相似度矩阵 S(i,j)\n40% 语义向量 · 30% 属性与倍频BPM\n20% 官方图谱 · 10% 语种年代版本"]
    B["AI 仅做理解与打标\nGemini 4 Neon / OpenAI / 无 Key 兜底\nSQLite 跨歌单永久缓存"] --> C
    C --> D["确定性数学全排列引擎\n7 种听歌模式 · 闭环 2-Opt/Or-Opt\n数学双射不变量保证 0 丢歌 0 重复"]
    D --> E["四道安全锁原地写回\n实时全量核验 → 写前 JSON 快照\n→ SeqSonglist → 写后回读校验"]
```

| 信号来源 | 默认权重 | 说明 |
| :--- | :---: | :--- |
| **AI 语义向量** | **40%** | 默认 `gemini-embedding-2` (768 维) 或 OpenAI 向量；无 Key 自动降级中英文 2-3 gram TF-IDF |
| **连续音乐属性 + 倍频 BPM** | **30%** | `(能量, 情绪, 速度感, 原声度)` 欧氏距离 + QQ 音乐官方倍频感知 BPM（自动兼容 70↔140 半拍衔接） |
| **QQ 音乐官方图谱与歌单共现** | **20%** | 官方直连相似边 + 相似邻域 Jaccard + 公共热门歌单共现（无交集时平滑重分配至其余三路） |
| **语种、年代与 8 类版本质感** | **10%** | 官方语种平滑 + 发行年代衰减 + 精准区分原唱 / 原唱 Live / 翻唱 Live / 合唱 Live / 翻唱 / Remix / 不插电 / 伴奏 |

> 📊 **真实多语种歌单离线盲测验证**：在 3 个真实跨语种/跨曲风缓存歌单（共 91 首）对比 8 组权重，`40/30/20/10` 处于均衡帕累托前沿——相对乱序基线将**能量骤变硬切降低 67%**、**相邻能量落差降低 43.5%**、**语种硬切降低 71.4%**，同时将 **QQ 音乐官方相似图谱/公共歌单共现命中率从 31.8% 提升至 80.7%**（显著优于纯向量 `100/0/0/0`）。

---

<a id="ui-gallery"></a>

## 📸 30 秒看懂怎么用与全场景界面一览

> **极简 4 步日常工作流**：① 双击图标 0.8s 打开本地网页 → ② 右上角微信 / QQ / App 扫码登录 → ③ 点歌单秒切模式、拖拽微调、点实证对比验货 → ④ 确认同步至云端（以后手机端随手加新歌，点左侧「同步云端 & 检查新歌」即可一键增量插空）。

### 主工作台全貌（暖燕麦编辑室风格 + 能量 / 情绪走势对比图）

<p align="center">
  <img src="docs/images/studio-overview.png" alt="QQ 音乐智能理歌台主界面与能量走势对比图" width="96%" />
</p>

### 全流程核心场景画廊（全部由 `qmss ui --demo` 零隐私实拍）

<table>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-compare-modes.png" alt="对比全部 6 种听歌模式弹窗" width="100%" /></p>
      <p align="center"><strong>① 1 秒横向对比全部 6 种听歌模式</strong><br/><sub>同屏查看顺滑度、最弱接缝、尾→首循环分与首/中/尾骨架，一键采用</sub></p>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-incremental-new.png" alt="增量精准插空与新歌连处理队列" width="100%" /></p>
      <p align="center"><strong>② 日常加新歌：老歌不动 · 新歌精准插空</strong><br/><sub>时间戳指纹秒筛新歌，左侧暖陶土队列连处理，新歌自动归位最契合间隙</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-qr-auth.png" alt="网页内置三通道扫码登录弹窗" width="100%" /></p>
      <p align="center"><strong>③ 网页端内置三通道扫码登录（告别终端）</strong><br/><sub>本机 <code>127.0.0.1</code> 直连官方，支持微信 / QQ / App 扫码与多账号隔离切换</sub></p>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-settings.png" alt="AI 引擎可视化设置与连通性探测弹窗" width="100%" /></p>
      <p align="center"><strong>④ 可视化 AI 引擎设置 + 单曲连通性实时探测</strong><br/><sub>支持零 Key 原生 / Gemini / Vertex AI / OpenAI 兼容或本地模型，脱敏原子写回 <code>.env</code></sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-apply-lock.png" alt="四道安全锁写回确认弹窗" width="100%" /></p>
      <p align="center"><strong>⑤ 四道安全锁写回确认（绝不静默改歌单）</strong><br/><sub>写前实时核验总数与多重集、强制备份快照，同样安全支持「我喜欢」红心歌单</sub></p>
    </td>
    <td width="50%" valign="top">
      <p align="center"><img src="docs/images/studio-snapshots-undo.png" alt="历史快照与顺序还原弹窗" width="100%" /></p>
      <p align="center"><strong>⑥ 历史快照管理与顺序还原（Undo）</strong><br/><sub>仅还原仍在歌单中的曲目顺序。成员变化时须预览并确认差异，无法找回已删除歌曲</sub></p>
    </td>
  </tr>
</table>

---

## 核心能力速览

- **7 种确定性听歌模式**：`丝滑渐变流 (Smooth Flow)` · `曲风分块聚类 (Style Blocks)` · `情绪起伏曲线 (Mood Arc)` · `由动入静 (Active to Calm)` · `由静入动 (Calm to Active)` · `智能防腻洗牌 (Smart Shuffle)` · `增量精准插空 (Incremental Insert)`。
- **🔁 列表循环尾→首闭环衔接（`#N → #1`）**：循环友好模式默认将尾曲回首曲纳入精确闭环优化，并在曲风簇自然交界处开篇（绝不拦腰拆断同一风格段落），单歌单循环播放全程不断档。
- **任意锁位 + 鼠标直接拖拽**：一键锁定开场/压轴锚点，或按住任意行上下拖拽，<20 ms 实时重算接缝分与走势曲线。
- **8 类精细版本识别**：精准区分 `★ 原唱`、`原唱 Live`、`翻唱 Live`、`原唱合唱 Live`、`翻唱`、`Remix 混音`、`不插电/改编`、`伴奏/纯音`，并在「已缓存库」支持按版本/账号维度筛选。
- **SQLite 跨歌单永久缓存 + 时间戳指纹秒筛**：每首歌终身只查一次原生信息与 AI 画像，重开页面 <30 ms；巡检新歌时通过 `(songnum, update_time)` 0 请求跳过未改动歌单。
- **WebSocket 休眠保活 + 0.8s 极速零黑框启动**：后台最小化永不误杀、系统休眠唤醒自动恢复长连接，关闭全部页面 14 秒后后台自动退出释放内存；全面开放「我喜欢」（`dirid=201`）受 4 道安全锁保护的排序与原地同步。

---

<a id="quick-start"></a>

## 🚀 快速上手（免装 Python 一键包 / 源码两种方式）

> 面向个人桌面听歌用户聚焦 **Windows** 与 **macOS**，两种安装方式均已真机实测通过。

### 方式一（推荐 · 小白 30 秒即用）：Windows / macOS 免装 Python 一键包

无需安装 Python、无需敲复杂命令，前往 [**GitHub Releases 最新版下载页**](https://github.com/GXXSqly/QQmusic-Smart-Sorter/releases/latest) 下载对应安装包即可（首次未配置 API Key 时自动默认进入 **「无 Key 原生模式」**，扫码即用）：

#### 🪟 Windows x64 绿色便携版（`.zip`）
1. 下载 `QQMusicSmartSorter-v*-Windows-x64.zip` 并解压到任意文件夹（绿色便携、不写注册表）；
2. **先体验零账号沙盒**：双击 **`零账号体验演示.bat`**；
3. **整理自己的真实歌单**：双击水晶磁带图标的 **`QQ音乐智能理歌台.exe`**（无黑框，1 秒自动打开浏览器，关闭全部标签页约 14 秒自动退出）；
   - *提示：开源软件未购买商业代码签名，若 Windows SmartScreen 首次弹窗提示“未知发布者”，点 **「更多信息 → 仍要运行」** 即可；*
   - *数据位置：默认便携保存在解压目录的 `data/` 与 `snapshots/`（放只读系统目录时自动改存 `%LOCALAPPDATA%\QQmusic-Smart-Sorter`）。*

#### 🍎 macOS Apple Silicon 免装版（`.dmg`）
1. 下载 `QQMusicSmartSorter-v*-macOS-arm64.dmg` 并双击挂载，将 **`QQ 音乐智能理歌台.app`** 拖入右侧 **`Applications`（应用程序）**；
2. 免费开源版未购买苹果商业开发者签名，首次打开前请在「终端」执行一次解除隔离标记（只需执行这一次）：
   ```bash
   xattr -cr "/Applications/QQ 音乐智能理歌台.app"
   ```
3. 随后直接双击「应用程序」里的 **`QQ 音乐智能理歌台.app`** 即可无黑框秒开（首次存取登录态时在系统钥匙串弹窗点 **「始终允许」** 即可）；
   - *想先体验零账号离线沙盒？在终端运行：`"/Applications/QQ 音乐智能理歌台.app/Contents/MacOS/QQMusicSmartSorter" --demo`*
   - *数据位置：配置、SQLite 缓存与快照安全保存在 `~/Library/Application Support/QQmusic-Smart-Sorter`，升级前请备份该目录。*

---

### 本地升级和恢复

已有曲库首次升至 v6 时，程序先备份 SQLite（含已提交的 WAL 数据），再检查副本。即使 v4 或 v5 已有操作表也会执行。v6 按账号、目录号和歌单身份隔离未决操作。目录号复用时保留旧记录和快照，新歌单可独立预览。备份失败会停止升级。请将数据目录中的 `*.before-operations-v4-*.bak` 等文件作为私有数据保管。

需要恢复时，先退出所有网页服务和 CLI，另存整个现有数据目录，连同 WAL、SHM 和快照一并保留。将通过校验的备份复制到空数据目录，恢复原数据库文件名，用对应版本查看。不要将旧数据库与新日志混用。恢复只影响本地，备份之后的未决操作可能不在副本中。先保留新库并只读核验云端，切勿直接重发操作。

升级后请刷新所有旧页面。目录和预览请求须携带页面所见版本。切号或其他窗口改动设置后，请重新选择歌单。归属不明的旧歌单仅供本地只读查看。已有精确基线时 CLI 忽略 `--new-count`。若云端目录暂时缺少某歌单，预览会暂停。重新检查云端变化后再加载，历史记录与快照仍保留。

### 可选升级：在网页右上角 `⚙` 选择适合你的 AI 引擎

免装包首次打开即默认可用「无 Key 原生模式」；如果你希望解锁更细腻的乐风理解与 8 类版本识别，点网页右上角 **⚙** 即可可视化切换：

| 方案 | 费用 / 门槛 | 适用人群 | 配置方式 |
| :--- | :--- | :--- | :--- |
| **路径 A：零 API Key 原生模式** (`native_only`) | **0 费用 / 零配置** | 零门槛即开即用（一键包首次默认） | 无需任何 Key，基于 QQ 音乐官方流派 / 标签 / BPM / 相似曲图谱直接排序 |
| **路径 B：BYOK · Gemini 主力**（推荐） | 极省（SQLite 永久缓存，百首歌不到 0.1 美元） | 追求极致听感细腻度与 8 类版本识别 | 在 [Google AI Studio](https://aistudio.google.com/apikey) 申请 `GEMINI_API_KEY`（默认 `gemini-4-neon` + `gemini-embedding-2`；亦支持 Vertex AI） |
| **路径 C：BYOK · OpenAI 兼容 / 本地模型** | 自由选择 | 已有 DeepSeek / OpenAI / Qwen / Ollama / 本地模型 | 在网页设置填入 `Base URL`、模型名与 Key（本地模型可留空 Key） |

---

### 方式二（开发者 / 命令行进阶）：从源码安装运行（Python 3.11+）

<details>
<summary>展开查看源码安装（uv / pip）、本地快捷方式与自构建一键包命令</summary>

#### 1. 克隆并安装依赖（推荐 [`uv`](https://docs.astral.sh/uv/) 按 `uv.lock` 锁定安装，也可用标准 `pip`）
```bash
git clone https://github.com/GXXSqly/QQmusic-Smart-Sorter.git
cd QQmusic-Smart-Sorter

# 推荐：按 uv.lock 锁定依赖一键同步（Windows / macOS 通用）
uv sync --locked --python 3.12 --all-extras

# 开发者本地一键校验（版本一致性 / uv.lock / Ruff / 前端 JS 语法 / pytest / 隐私审计）
uv run python scripts/check_all.py
```

*(不用 `uv` 时可用标准 `python -m venv .venv` + `pip install -e ".[all]"`；国内网络可加 `-i https://pypi.tuna.tsinghua.edu.cn/simple`。)*

#### 2. 启动工作台或离线沙盒
```bash
qmss ui --demo             # 启动零账号、零 API Key 离线体验沙盒
qmss ui                    # 启动本地 Web Studio (http://127.0.0.1:8799)
qmss ui --app --auto-exit  # 可选独立无地址栏窗口 + 关窗 14 秒自动退出
```

- **Windows 零闪窗快捷方式**：双击根目录 `启动歌单整理.bat` / `启动歌单整理.vbs`，或运行 `.\.venv\Scripts\python.exe scripts\build_macos_app.py --windows-shortcut "$env:USERPROFILE\Desktop\QQ 音乐智能理歌台.lnk"`；
- **macOS 本地脚本启动**：`chmod +x 启动歌单整理.command` 后双击，或运行 `./.venv/bin/python scripts/build_macos_app.py`；
- **本地自打包 Windows `.zip` / macOS `.dmg`**：安装 `pip install -e ".[all,packaging]"` 后运行 `python scripts/build_release_bundle.py --smoke-test`。

</details>

---

## CLI 命令行速查

同一歌单的新预览会让旧操作号失效。排序与还原**默认仅预演**（不提供显式 `--dry-run` 开关，未加 `--apply --operation <操作号>` 绝不写云端）；纯数字歌单名请使用 `dir:<dirid>` 精确消歧。若显示待核验，先点击「只读核验上次操作」或执行 `qmss recover <dirid>`；核验发现云端仍为原序、第三种顺序或再次变动时，可按提示显式解除暂停（绝不自动重试）。归属不明的旧版快照在列表中标为只读，仅供本地查看。

仅在 `incremental_insert`（增量精准插空）模式下，默认优先保留 QQ 音乐云端最新的老歌相对顺序（保留手机手调），冲突时可在网页切换或通过 `--base-order history` 切回上次整理顺序；其他六种模式及默认模式不变。

网页保存过的字段由本地配置中的 `QMSS_SAVED_FIELDS` 记录，重启和 CLI 读取时优先于同名进程变量。设置页显示仍由环境提供的字段。清除密钥不会删除系统中的环境变量。切换配置后请刷新旧窗口。

曲库补全按当前账号关联范围或全部本机缓存统计。搜索、版本筛选和分页只影响展示。请在确认框核对服务、范围和数量。账号、配置或待处理曲目变化后须重新确认。

歌词默认开启。使用外部 AI 时，分析与版本补全可能发送歌曲资料、最多 140 字歌词及 4 个关联歌单标题。设置中关闭歌词或配置 `QMSS_INCLUDE_LYRIC=false` 可跳过抓取并排除旧片段，保留本地缓存。单次排序可加 `--no-lyric`。原生模式不调用外部 AI。使用相同数据目录的网页与 CLI 共享歌词开关。关闭后，旧任务会在下一次请求前停止，已发出的请求无法撤回。重新开启请在网页设置中勾选并保存。

更换兼容接口地址或路径后请重新填写密钥。旧版未绑定的密钥会被忽略。在网页设置里重新保存一次即可绑定。手动配置时，请在同一来源填写 `QMSS_OPENAI_API_KEY` 和 `QMSS_OPENAI_KEY_ENDPOINT`，后者填与 `QMSS_OPENAI_BASE_URL` 相同的完整服务地址。

所有核心能力同样通过共享服务层完整提供给 `qmss` 命令行（排序和还原默认只预演，确认时使用预览给出的操作号）：

```bash
qmss ui                                     # 启动本地 Web Studio (127.0.0.1:8799)
qmss ui --demo                              # 启动零账号离线体验沙盒（含纯国语爆剧 OST 等 4 歌单）
qmss login --method wx                      # 终端扫码登录（wx / qq / mobile），凭证加密入钥匙串
qmss whoami                                 # 查看脱敏登录态并自动续期
qmss check-ai                               # 单曲实测当前 AI 引擎连通性与画像输出
qmss playlists                              # 只读列出全部自建歌单与本地基线状态
qmss compare dir:53                         # 单次读取 1 秒横向对比全部 6 种听歌模式
qmss proof dir:53 --mode smooth_flow        # 输出非循环「排序前后实证对比」报告
qmss sort dir:53 --mode smooth_flow         # 默认安全预演（纯数字歌单名请用 dir:<dirid>），支持 --lock 14:1 与 --loop/--no-loop
qmss sort dir:53 --mode incremental_insert --base-order current   # 增量插空默认保留云端当前老歌顺序（可选 history）
qmss sort dir:53 --mode smooth_flow --apply --operation <operation_id>  # 同步刚才预览的顺序
qmss diff                                   # 时间戳指纹秒筛巡检所有已整理歌单的新增/删除变化
qmss cache --backfill-versions              # 查看本地 SQLite 曲库 / 按需增量补全旧缓存版本识别
qmss cache --backfill-embeddings            # 仅补全旧缓存缺失的 768 维语义向量（不重跑大模型打标）
qmss snapshots                              # 查看历史备份快照列表（旧版归属不明快照标为仅只读查看）
qmss undo <snapshot_id>                     # 先核对还原差异与顺序（已删歌曲无法找回），允许差异时两步都加 --allow-diff
qmss undo <snapshot_id> --apply --operation <operation_id>
qmss recover 53                             # 只读核验待处理操作，区分冲突类型，绝不重发排序
qmss recover 53 --dismiss --operation <operation_id> --token <token>  # 确认冲突差异后显式解除暂停（不自动重试）
```

---

<a id="security-redlines"></a>

## 开源合规与安全红线

1. **开源协议（GPL-3.0）**：底层依赖 [`L-1124/QQMusicApi`](https://github.com/L-1124/QQMusicApi)（GPL-3.0），本项目同步遵循 **GPL-3.0** 协议开源。
2. **严格的能力边界**：本项目**仅用于个人自建歌单的元数据分析、智能排序与顺序同步**；**绝不包含**任何音频下载、VIP/绿钻破解、付费绕过或音频直链暴露功能。
3. **本机隐私与仓库审计守卫**：`.env`、`data/`、`snapshots/`、`docs/LOCAL_CONTEXT.md` 均被 `.gitignore` 严格隔离，并由 GitHub Actions CI 自动运行 [`scripts/audit_privacy.py`](scripts/audit_privacy.py) 守卫零密钥与零私人信息泄露。
4. **写回云端四道安全锁（`SeqSonglist` 铁律）**：① 实时重拉断言曲目总数与多重集 100% 严格一致 → ② 写前强制在 `snapshots/` 落盘 JSON 原顺序快照 → ③ 默认只读预览、显式确认才写回 → ④ 写后延迟回读校验，`undo` 仅还原现有歌曲的顺序。成员变化时须预览并确认差异，无法找回已删除歌曲。

---

## 演进路线与致谢

- [x] **Phase 0 ~ Phase 2.8**：协议验真、SQLite 跨歌单永久缓存、三合一 BYOK 引擎、7 种确定性模式 + 闭环衔接、暖燕麦本地 Web Studio、网页端内置扫码 & 设置弹窗、WebSocket 休眠保活 & 0.8s 零黑框启动、「我喜欢」全保护支持。
- [x] **Phase 2.9（非循环排序实证对比）**：废除说教式「歌单体检」，升级为 6 项独立外部客观指标 + 排前最跳戏 Top 3 案例前后对比 + 0 存在感跨专辑同名提醒。
- [x] **Phase 3（开源发布与双平台免装包）**：双平台（Windows + macOS）文档与 CI、全仓隐私自动审计、内置零账号离线试玩沙盒 `qmss ui --demo`、纯国语爆剧真实 OST 实证与全场景零隐私画廊、扫码安全原理透明化说明、Windows 便携 `.zip` 与 macOS Apple Silicon `.dmg` 免装 Python 一键包及自动化发版流。
- [ ] **Phase 4（按需选修）**：无头 Google Colab 声学特征补充（纯音乐/冷门电音真实 BPM 与调性）、可选薄层 MCP Server、四路权重微调滑块。

### 致谢
- 衷心感谢 [`L-1124/QQMusicApi`](https://github.com/L-1124/QQMusicApi) 开源社区对 QQ 音乐协议的持续维护与 `SeqSonglist` 接口支持。
- 欢迎查阅 [CONTRIBUTING.md](CONTRIBUTING.md) 参与改进、提交 Issue 或 PR！
