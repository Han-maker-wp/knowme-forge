# KnowMe Forge

> **隐私优先、零网络依赖的本地流水线**：只读提取个人微信 / 聊天数据，经本地确定性脱敏与统计后，由你的 AI Agent 蒸馏并增量维护一份结构化 **`know-me` Skill**（`SKILL.md` + `references/*.md`），让所有 AI 助手更懂你，同时为个人数字分身打好记忆底座。

[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Zero Dependencies](https://img.shields.io/badge/runtime%20deps-0-brightgreen.svg)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Zero Network Core](https://img.shields.io/badge/core%20network%20calls-0-success.svg)](SECURITY.md)

**简体中文** · [English](README.en.md) · [安全与防泄露白皮书](SECURITY.md)

---

## 为什么做 KnowMe Forge？

微信聊天记录、文件传输助手、收藏和朋友圈沉淀了一个人最真实的思维方式、关注方向与表达习惯。但直接把聊天记录喂给 AI 面临四个痛点：

1. **隐私泄露风险**：原始导出里混着银行卡、支付单号、签名链接、他人隐私，稍有不慎就误提交到 Git 或泄露给第三方工具。
2. **上下文爆炸与腐烂**：几万条零散聊天无法塞进系统提示词，而且半年前的短期关注点会污染当下画像。
3. **提示词注入攻击**：群聊/转发文本属于不可信输入，直接交给带工具权限的 Agent 存在越权执行风险。
4. **多 Agent 无法共享**：在 A 工具里调教好的偏好，换到 B 工具又要重新自我介绍。

**KnowMe Forge** 借鉴了 [wxkit](https://github.com/liusheng22/wxkit)（跨平台只读读取）、[WeClone](https://github.com/xming521/WeClone)（人生画像 + 隐私分级 + 人工审核）、[welink](https://github.com/runzhliu/welink)（本地统计）与 [Second-Me](https://github.com/mindverse/Second-Me)（L0→L1→L2 分层记忆）的设计思想，把整条链路做成**纯本地、零第三方依赖、可审计、渐进式披露**的开源基础设施。

---

## 核心安全与「绝不泄露微信信息」承诺

| 防护层 | 机制 | 可验证方式 |
|---|---|---|
| **1. 零网络外联核心** | 核心代码纯 Python 标准库，**0 个第三方运行时依赖**，不导入 `socket`/`requests`/`httpx`/`urllib.request` | `pytest` 内置 AST 静态审计测试 + `knowme doctor` |
| **2. 严格只读数据源** | 调用 `wxkit` 时采用只读子命令白名单，绝不修改微信数据库、绝不注入微信进程、绝不自动发消息 | 源码 `src/knowme/ingest.py` 白名单可审 |
| **3. 仓库与数据物理隔离** | 所有个人数据强制存于 Git 仓库之外（默认 `~/.local/share/knowme-forge`，权限 `0700`/`0600`）；若指向 Git 仓库内部，CLI **直接拒绝运行** | `assert_vault_safe()` + `knowme doctor` |
| **4. 三档本地确定性脱敏** | `strict`（默认）/ `balanced` / `payment-only`；内置 Luhn 算法校验银行卡、支付密码/CVV/交易单号、URL 签名参数（`AccessKeyId`/`Signature`/`token`）、身份证校验位与加盐 HMAC 联系人化名 | `knowme scrub` + `scrub_report.json` |
| **5. 三级事实隐私门禁** | `public`（可自动入库）｜`personal`（进入 `review.md` 待本人勾选）｜`sensitive`（**代码级硬拦截**，仅存本地 vault，永不写入 `know-me`） | `src/knowme/render.py` 硬断言 + 渲染后自动审计与回滚 |
| **6. 提示词注入隔离** | 聊天文本用 `<wechat_data_record>` 围栏封装并转义闭合标签，自动检测并拦截注入与 Shell 命令走私 | `src/knowme/sanitize.py` |
| **7. Git 提交前防泄露守卫** | 内置 `knowme audit-repo` 与 `pre-commit` Hook，自动扫描 `wxid_*`、64 位 hex DB 密钥、银行卡/支付单号、私有路径、敏感文件名 | `scripts/install-git-hooks.sh` + GitHub Actions CI |

> 完整威胁模型与合规边界请阅读 [SECURITY.md](SECURITY.md)。

---

## 整体架构

```mermaid
flowchart LR
    A["本地微信 / 导出文件<br/>wxkit(只读) · JSONL · WeClone CSV · Archive"] -->|"knowme ingest<br/>增量游标"| B["L0 原始库<br/>vault/raw (0700, 仓外隔离)"]
    B -->|"knowme scrub<br/>银行卡/支付/URL令牌脱敏"| C["脱敏语料<br/>vault/scrubbed (0600)"]
    C -->|"knowme stats<br/>纯本地确定性计算"| D["stats.json<br/>作息·域名·表达风格"]
    C -->|"knowme batch<br/>XML 防注入围栏"| E["分批数据包<br/>vault/batches/*.md"]
    E -->|"你的 AI Agent 按<br/>knowme-maintainer 技能蒸馏"| F["候选事实<br/>facts_candidates.jsonl"]
    F -->|"knowme merge<br/>去重·冲突·时间衰减·三级门禁"| G["L1 事实库 + review.md<br/>public/personal/sensitive"]
    D --> H["knowme render<br/>备份 + 渲染 + 强制隐私审计"]
    G -->|"仅 approved 的<br/>public & personal"| H
    H --> I["L2 know-me Skill<br/>SKILL.md 托管区块 + references/*.md"]
```

---

## 快速开始

### 1. 安装（零第三方依赖）

```bash
git clone https://github.com/<your-username>/knowme-forge.git
cd knowme-forge
pip install -e .
# 可选：为本仓库安装提交前防泄露 Git Hook
./scripts/install-git-hooks.sh
```

### 2. 初始化隐私保险库（强制位于 Git 仓库之外）

```bash
# 默认在 ~/.local/share/knowme-forge 创建 0700 权限目录
# 可选隐私档位：strict（默认） | balanced | payment-only
knowme init --profile strict --skill-dir ~/.agents/skills/know-me
knowme doctor --json
```

### 3. 导入数据（四选一，支持增量）

```bash
# 方式 A：通过 wxkit 只读读取本地桌面微信 4.x（Linux / macOS / Windows）
# 首次使用需按 wxkit 文档完成本地密钥同步：wxkit keys sync
knowme ingest --source wxkit --json

# 方式 B：通用 JSONL（兼容 wxkit / Moect / 自定义导出）
knowme ingest --source jsonl --input ./examples/sample_chats.jsonl --json

# 方式 C：WeClone 通用 CSV 格式
knowme ingest --source weclone-csv --input /path/to/weclone_csv_dir --json

# 方式 D：个人 Markdown / JSON 归档（如文件传输助手笔记、收藏、链接）
knowme ingest --source archive --input /path/to/wechat_archive_dir --json
```

### 4. 本地脱敏、统计与打包

```bash
knowme scrub --json
knowme stats --json
knowme batch --max-chars 24000 --json
```

### 5. 由 AI Agent 蒸馏并维护 `know-me` Skill（无需额外 API Key）

将仓库内置的通用技能 `skills/knowme-maintainer/SKILL.md` 安装到你的 Agent 技能目录（如 `~/.agents/skills/knowme-maintainer/`），然后直接对你的 AI 助手（Antigravity、Claude Code、Codex、Cursor 等）说：

> “请按 `knowme-maintainer` 技能读取我本地 vault 里的 batches，蒸馏生成 `facts_candidates.jsonl` 并合并渲染到 `know-me`。”

或者直接用示例文件体验完整流程：

```bash
knowme merge ./examples/sample_candidates.jsonl --json
# 打开 ~/.local/share/knowme-forge/review.md 勾选 [x] 批准 personal 事实
knowme review --sync-markdown --json
# 安全渲染（自动保留原有手写段落，自动备份，自动跑渲染后隐私审计）
knowme render --json
knowme audit-skill --json
```

### 6. 与 WeClone 联动（可选）

如果你还想把脱敏后的数据喂给 [WeClone](https://github.com/xming521/WeClone) 做 Harness 或 LoRA 分身，一条命令即可导出标准 CSV：

```bash
knowme export-weclone-csv --out ~/.local/share/knowme-forge/weclone_export.csv
```

### 7. 每周定时增量刷新（Linux systemd / cron）

```bash
knowme schedule-template
```

---

## 命令一览

| 命令 | 说明 |
|---|---|
| `knowme init` | 初始化仓外 `0700` 隐私保险库与 `config.toml` |
| `knowme doctor` | 体检：仓外隔离、目录权限、零网络核心 AST 验证、`wxkit` 状态 |
| `knowme ingest` | 只读增量采集（`wxkit` / `jsonl` / `weclone-csv` / `archive`） |
| `knowme scrub` | 本地确定性脱敏（`strict` / `balanced` / `payment-only`） |
| `knowme stats` | 本地确定性行为与表达风格统计 |
| `knowme batch` | 生成带 XML 防注入围栏的分批蒸馏数据包 |
| `knowme merge <file>` | 校验、去重、合并证据、处理冲突与时间衰减、生成 `review.md` |
| `knowme review` | 同步 `review.md` 勾选状态或按 ID 批准/拒绝 |
| `knowme render` | 备份并安全更新 `SKILL.md` 托管区块与 `references/*.md`（强制审计） |
| `knowme audit-skill` | 扫描 `know-me` 技能目录，确保零支付凭据/密钥/注入泄露 |
| `knowme audit-repo` | 扫描 Git 仓库，确保零 `wxid_*`/数据库/密钥/个人路径泄露 |
| `knowme export-weclone-csv` | 导出脱敏后的 WeClone 通用 CSV |
| `knowme schedule-template` | 生成每周定时增量更新的 systemd timer / cron 配置 |

---

## 非侵入式更新 `SKILL.md`

如果你已经手写了一份 `know-me/SKILL.md`，`knowme render` **绝不会覆盖你的手写内容**。它只更新如下标记之间的托管区块，并将详细维度按渐进式披露拆分到 `references/` 子目录：

```markdown
<!-- KNOWME_FORGE:BEGIN -->
## KnowMe Forge 微信蒸馏画像（自动维护区）
...
<!-- KNOWME_FORGE:END -->
```

---

## 免责声明与合规边界

- 本项目**仅限用于处理用户本人合法持有设备上的本人数据**，严禁用于未经授权提取或分析他人聊天记录。
- 本项目仅包含本地文本处理、隐私脱敏、统计分析与 Markdown 技能渲染，**不包含**任何微信逆向、内存抓取、加密破解或自动收发消息代码；微信只读导出能力由用户自行选择并配置外部开源工具（如 `wxkit`）或人工导出文件提供。
- 请勿将任何自动回复分身直接接入非官方微信协议外挂，以免触发账号风控。

---

## 致谢与灵感来源

- [liusheng22/wxkit](https://github.com/liusheng22/wxkit) — 跨平台微信 4.x 只读工具箱与 MCP Server
- [xming521/WeClone](https://github.com/xming521/WeClone) — 人生画像、隐私分级与数字分身工作流
- [runzhliu/welink](https://github.com/runzhliu/welink) — 本地微信聊天数据分析
- [mindverse/Second-Me](https://github.com/mindverse/Second-Me) — 分层个人记忆建模理念
