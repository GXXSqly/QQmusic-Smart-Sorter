# 参与贡献（Contributing Guide）

感谢你对 **QQmusic-Smart-Sorter（QQ 音乐智能理歌台）** 的关注！欢迎提交 Bug 报告、算法优化、UI 细节打磨或文档改进。

---

## 1. 必须遵守的项目红线

在提交任何代码或 Issue 前，请先确认以下不可逾越的合规与安全底线：

1. **GPL-3.0 合规**：本项目基于 `L-1124/QQMusicApi`（GPL-3.0），全部贡献均以 **GPL-3.0** 协议发布。
2. **能力边界红线**：**绝不接受**任何涉及音频下载、VIP/绿钻破解、付费绕过或暴露音频直链的 PR。
3. **本地安全与隐私**：
   - Web 服务仅允许监听 `127.0.0.1` 回环地址；
   - 登录凭证仅允许存入 OS 钥匙串（`keyring`），绝不写明文文件、绝不回传前端、绝不发给任何 LLM；
   - 任何自动化测试与演示截图**绝不得触碰真实用户歌单写接口**，也绝不得包含真实账号 ID、API Key 或本机私人路径。
4. **第一架构原则**：AI 仅负责理解、打标与语义向量生成；全局歌单曲序必须由确定性数学算法生成并通过双射全排列不变量断言。

---

## 2. 本地开发环境搭建（Windows / macOS）

需要 Python 3.11+，推荐使用 [`uv`](https://docs.astral.sh/uv/) 按 `uv.lock` 锁定依赖搭建可复现环境：

```bash
# 推荐：严格按 uv.lock 同步锁定依赖（Windows / macOS 通用）
uv sync --locked --python 3.12 --all-extras

# 如需手动使用虚拟环境与范围安装
uv venv .venv --python 3.12
uv pip install --python .\.venv\Scripts\python.exe -e ".[all,dev]"   # Windows
uv pip install --python ./.venv/bin/python -e ".[all,dev]"           # macOS
```

---

## 3. 代码结构概览

```text
src/qqmusic_smart_sorter/
├── domain.py                # 零外部依赖纯领域规则（8类版本识别、标签/歌词清洗、安全异常）
├── cli.py / workflow.py     # Typer CLI 入口与异步流程编排（委托给 services/）
├── cli_views.py             # 纯 Rich 终端表格与面板渲染层
├── launcher.py              # Windows / macOS 0.8s 极速无黑框启动器
├── auth/                    # OS 钥匙串分片加密存储 & 三通道扫码登录
├── qqmusic/                 # SafeQQMusicClient（限速、完整分页、四道安全锁）
├── providers/               # 统一 BYOK 抽象层（Gemini / OpenAI 兼容 / NativeOnly）
├── storage/                 # SQLite 模块化缓存（schema/account/song/playlist_store + operations/snapshots）
├── sorting/                 # 四路融合相似度矩阵 S(i,j) + 7 种确定性算法
├── services/                # CLI 与 Web 共享的单一事实业务层
│   ├── models.py            # 共享 DTO、多重集差异比对、防歧义选择器与排序记忆化
│   ├── playlist_loader.py   # 上下文装配、封面回填、拖拽评估、6模式对比与演示巡检
│   ├── playlist_service.py  # 富化、指纹巡检、版本与语义向量增量补全
│   ├── writeback.py         # 同步/撤销唯一目标确认、备份、回读校验与只读恢复
│   ├── sort_proof.py        # 非循环「排序前后实证对比」客观指标与 Top 3 案例
│   ├── qr_session.py        # 网页端异步三通道扫码会话管理
│   └── settings_service.py  # 脱敏 `.env` 原子读写与 AI 连通性探测
└── web/                     # 轻量化 FastAPI 薄路由 + 零构建原生 ES Module 前端
    ├── app.py / state.py / lifecycle.py / schemas.py / serializers.py
    ├── routes/              # auth / settings / lifecycle / playlists / sort / cache
    └── static/              # index.html + styles.css + js/{app,track_table,queue_bar,proof_modal,modals,...}.js
```

> 详细模块边界与依赖约束见 [docs/MODULE_BOUNDARIES.md](docs/MODULE_BOUNDARIES.md)。

> **前端原则**：本项目刻意保持零 npm / 零构建工具链（原生 ES Module + 纯 CSS），确保 Python 环境装完即跑与 <100 MB 超轻内存，请勿引入重型前端构建框架。

---

## 4. 提交前必跑检查清单

所有改动提交前，推荐直接运行一键工程校验脚本（与 GitHub Actions 锁定依赖 CI 与发版门禁一致）：

```bash
# 一键执行：版本一致性 + uv.lock 校验 + Ruff + 前端 ES 模块语法 + pytest + 隐私审计
python scripts/check_all.py
```

也可以分步单独运行：

```bash
# 1. 锁文件与代码风格静态检查（0 告警）
uv lock --check --offline
ruff check src tests scripts

# 2. 前端 ES 模块语法检查（需本机安装 Node）
node --check src/qqmusic_smart_sorter/web/static/js/app.js

# 3. 单元测试与集成测试（全绿，绝不访问真实账号/歌单或外部 AI）
pytest -q

# 4. 全仓隐私与密钥泄露扫描（0 泄露）
python scripts/audit_privacy.py
```

> **CI 与发版门禁说明**：主 CI（`.github/workflows/ci.yml`）与 macOS CI 使用 `uv sync --locked --all-extras` 锁定依赖运行全量校验与 wheel 构建验证，同时保留独立的浮动依赖兼容任务（`floating-compat`）提前发现上游破坏性变更；发版工作流（`.github/workflows/release-package.yml`）强制先通过同提交质量、版本号与隐私门禁，再进行 Windows/macOS 打包冒烟与 SHA256 校验。

---

## 5. 欢迎贡献的方向

- **算法与排序体验**：更精细的曲风过渡策略、自定义四路权重调节、更多离线客观评估测试集；
- **平台兼容打磨**：Windows 10/11 与 macOS (Apple Silicon / Intel) 启动体验与图标细节优化；
- **声学特征扩展（可选）**：针对纯音乐/冷门电音的可选离线或无头 Colab 真实 BPM / 调性补充脚本。

提交 PR 时，请简要说明改动动机、涉及文件与本地自测结果。谢谢你的贡献！
