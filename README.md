<p align="center">
  <img src="docs/assets/readme-banner.svg" alt="B2B Leads — evidence-first B2B research" width="100%">
</p>

<h1 align="center">B2B Leads</h1>

<p align="center">
  <b>给 AI Agent 的 B2B 企业研究与联系方式补全技能</b><br>
  每条事实可追溯，每条联系方式可复核，最后交付一份带来源的中文 Excel。
</p>

<p align="center">
  <a href="CHANGELOG.md"><img src="https://img.shields.io/badge/version-2.12.1--candidate-yellow" alt="Version 2.12.1 candidate"></a>
  <img src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white" alt="PostgreSQL 16">
  <a href="https://github.com/Benuuh/b2b-leads-skill/actions/workflows/ci.yml"><img src="https://github.com/Benuuh/b2b-leads-skill/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <img src="https://img.shields.io/badge/schema-skill__v2__005-6f42c1" alt="Schema skill_v2_005">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-2ea44f" alt="MIT License"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> ·
  <a href="#contact-enrichment">补全名单</a> ·
  <a href="#why-b2b-leads">Why</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#features">Features</a> ·
  <a href="#benchmarks">Benchmarks</a> ·
  <a href="#docs">Docs</a>
</p>

---

**B2B Leads** 在本机运行。Agent 搜索公开页面并提交原文，Python 核心校验企业归属、处理重复和排除项、管理预算，最终导出带证据的 Excel。

| 你手里有什么 | 使用入口 | 交付方式 |
|---|---|---|
| 行业、地区和目标客群 | `brief` → `create` → `advance` | 按资格和渠道政策筛选，交付符合条件的企业 |
| 已选定的企业名单 | [`contact-enrich`](#contact-enrichment) | 保留每个输入 ID 和业务分级，逐项补电话、邮箱与地址 |

**[2.12.1 候选版](CHANGELOG.md)** 新增多渠道发现：Outdoor Retailer 买家表、加拿大政府进口商库、广交会365 参展商/展品、CSV/XLSX 表格导入与来源-公司关联；结构化来源共 7 个，导出可追加采购证据和渠道贡献。工程回归已通过，真实业务覆盖目标尚未达成。公开电话和邮箱仍需实际核验。工具不自动外呼、发信或写入 CRM。

## Quick Start

> 需要 Python 3.12、PostgreSQL 16，以及可创建数据库的本地连接。没有常驻 worker、HTTP API 或登录服务。

```powershell
git clone https://github.com/Benuuh/b2b-leads-skill.git
cd b2b-leads-skill

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.lock
.\.venv\Scripts\python.exe -m pip install --no-deps -e backend

Copy-Item .env.example .env
# 编辑 .env 中的 SCA_DATABASE_URL，替换本地密码
.\.venv\Scripts\python.exe scripts/b2b_leads.py prepare
```

macOS / Linux 把 `.venv\Scripts\python.exe` 换成 `.venv/bin/python`。

## Contact enrichment

已有名单时，可以直接让 Agent 执行以下任务。

> 用 $b2b-leads 给这份表补齐公开电话、邮箱和办公地址。保留原始 ID 和业务分级，同一家企业的多个合格电话全部列出，未找到的列明原因和下一步。

在完成 Quick Start 后，可用下面的 PowerShell 示例试跑。示例只向本地测试批次写入合成数据，不请求示例网址。建议在独立的测试库运行。

```powershell
$python = '.\.venv\Scripts\python.exe'
$cli = 'scripts/b2b_leads.py'
$run = 'demo-' + [guid]::NewGuid().ToString('N')
$work = New-Item -ItemType Directory -Force -Path ".runtime\$run"
$task = @{
    mode = 'contact_enrich'
    country_code = 'CN'
    fields = @('phone', 'email', 'address')
    rows = @(@{input_id = '007'; company_name = '示例甲有限公司'; business_grade = 'B'})
}
$inputPages = @{pages = @(@{
    input_id = '007'
    source_url = 'https://example.org/members/007'
    source_type = 'directory'
    collected_at = [DateTimeOffset]::UtcNow.ToString('o')
    html = '<article>示例甲有限公司 业务邮箱 Ops@example.org</article>'
})}
$task | ConvertTo-Json -Depth 6 | Set-Content "$work\task.json" -Encoding utf8
$inputPages | ConvertTo-Json -Depth 6 | Set-Content "$work\pages.json" -Encoding utf8
& $python $cli contact-enrich create --run $run --spec-json "$work\task.json"
& $python $cli contact-enrich process --run $run --input-json "$work\pages.json"
& $python $cli contact-enrich plan --run $run
& $python $cli contact-enrich export --run $run
```

预期结果为 ID `007` 保留，邮箱为 `Ops@example.org`，状态为 `observed`。电话和地址进入待补视图。`directory` 返回导出目录，`progress` 返回本地进度页。

实际使用时可将 `rows` 换成 `input_file`，并用 `columns` 映射原表列名。`plan` 返回按字段安排的查询建议。补全流程默认处理已有证据，只有显式使用 `--fetch` 并声明页面允许公开访问时才尝试网络请求。目录、地图和协会条目需要可复核的原页。详见[输入、证据和恢复示例](skills/b2b-leads/references/contact-enrich.md)。

## Research

安装 `skills/b2b-leads` 后，直接说：

```text
用 $b2b-leads 找 200 家美国货代，要公开商务联系方式，导出中文 Excel。
```

Agent 会按 Skill 的流程搜索、打开页面、提交证据并调用下面的核心命令。也可以手动走 CLI：

```powershell
New-Item -ItemType Directory -Force .runtime\b2b-leads | Out-Null
@'
{
  "name": "美国货代公开商务联系方式",
  "industry": "freight forwarding",
  "countries": ["US"],
  "quantity": 200
}
'@ | Set-Content .runtime\b2b-leads\spec.json -Encoding utf8

# 未写 spec_version 的新任务会冻结为 v2。先看确认摘要，用户明确确认后再创建。
.\.venv\Scripts\python.exe scripts/b2b_leads.py brief `
  --spec-json .runtime\b2b-leads\spec.json
.\.venv\Scripts\python.exe scripts/b2b_leads.py create `
  --run us-freight-20261108 --spec-json .runtime\b2b-leads\spec.json `
  --confirm-hash <brief 返回的 confirm_hash>

# Agent 提交带来源摘录的企业证据；首轮建议 5 家，之后每轮 10–20 家
.\.venv\Scripts\python.exe scripts/b2b_leads.py advance `
  --run us-freight-20261108 --chunk round-01 `
  --input-json .runtime\b2b-leads\round-01.json --max-jobs 20 --max-seconds 60

.\.venv\Scripts\python.exe scripts/b2b_leads.py status --run us-freight-20261108
.\.venv\Scripts\python.exe scripts/b2b_leads.py export --run us-freight-20261108
.\.venv\Scripts\python.exe scripts/b2b_leads.py live   --run us-freight-20261108
```

`round-01.json` 不是关键词列表，而是**逐字段证据**：每一项事实/联系方式都要有来源 URL、页面摘录和采集时间。完整格式见 [证据合同](skills/b2b-leads/references/evidence-contract.md) 和 [控制器参考](skills/b2b-leads/references/controller.md)。

例如，[GainVector 官网](https://www.gainvectorscm.com/) 列出了其在中国和东南亚提供的采购、生产、验货和物流等供应链管理服务，可作为核实企业服务范围的来源。

## Why B2B Leads

研究模式依次核对企业身份、客群条件与公开渠道。

- **证据先行**：搜索摘要、模型推断、置信度分数都不算事实。`company_name`、总部国家、业务模式、产品/服务、联系方式必须各自绑定一条可复查的来源。
- **先判断，再找联系方式**：不符合冻结客群条件的企业不会进入官网深挖；符合但缺渠道的企业才由核心有界补齐。
- **不会为了凑数放宽门槛**：资格、渠道政策、去重、抑制、freshness 和评分全部通过，才进入正式 Excel。
- **中断可恢复**：chunk / operation replay、租约、checkpoint 和暂停/恢复都在 PostgreSQL 中持久化；不依赖常驻进程。
- **本地优先**：PostgreSQL、页面工件和导出文件都在你自己的机器上；没有云端账号，也没有常驻服务。

## How it works

研究模式按下图运行。名单补全从固定输入快照开始，跳过客群筛选，直接执行字段取证和全量对账。

```mermaid
flowchart LR
    A[Agent / 用户] -->|搜索 + 打开公开页面| B[逐字段证据]
    B --> C[CLI: create / advance]
    C --> D[(PostgreSQL)]
    C --> E[资格预判]
    E -->|符合或待确认| F[有界官网补齐]
    F --> G[联系方式校验 / 去重 / 抑制 / 评分]
    G --> H[交付选择]
    H --> I[中文 Excel + manifest]
    H --> J[本地只读 live 页面]
    D -. checkpoint / 恢复 .-> C
```

一次研究被拆成四层：

1. **Agent 层**：发现企业、打开公开页面、提交带摘录的证据。
2. **协调层**：离线 `brief` 展示生效口径，用户确认后 `create` 才冻结客群与执行政策；`advance` 原子预检+追加+有界处理；`status` / `pause` / `resume` / `finish` 管理生命周期。
3. **单企业层**：先复用已保存证据；需要时最多两页确认资格，通过后继续补齐，单企业合计最多十页；满足渠道目标提前停止。
4. **交付层**：统一做资格、渠道、去重、抑制和 freshness 过滤；导出四张表并写入可校验的 manifest。

## Features

| | |
|---|---|
| **固定名单补全** | 导入 XLSX、UTF-8 CSV 或 JSON。保留空结果和重复行，按字段记录状态、候选、来源及下一步。 |
| **证据合同** | 每个事实和渠道独立来源；摘自页面原文；拒绝搜索摘要；主体不一致不算。 |
| **可配置客群** | 新任务默认 `spec_version: 2`，把资格条件、渠道政策、freshness、页面预算和 worker 数冻结到 run。创建前用离线 `brief` 展示生效口径并等待明确确认。 |
| **渠道政策** | `any` / `all`、邮箱/电话/联系表单、具名联系人、角色要求分别判断。 |
| **去重与 ownership** | 共享 domain / email / phone / form 在交付过滤前冻结归属，不能把渠道“转移”给另一家。 |
| **抑制名单** | 全局 suppression + 客群 exclusions；被排除的联系方式不会从来源表泄漏。 |
| **可恢复** | 操作账本、租约、重试、checkpoint、chunk replay、暂停/恢复。 |
| **有界访问** | robots、DNS 固定、host limiter、429 cooldown、页面/企业/批次预算；不绕过访问控制。 |
| **可审计交付** | 四表 Excel、来源行、行数、覆盖率和 SHA-256 manifest；已撤销/过期导出会校验失败。 |
| **本机 live 页面** | 用户主动启动、只绑定 `127.0.0.1`、带随机 token 的短时只读页面。 |

## Output

**名单补全**导出五张表。企业主表保留所有输入 ID，证据明细可回查各字段原文，待补视图按未完成动作重建，来源统计和运行说明记录预算、贡献与缺口。另存 JSONL、`manifest.json` 和 `progress.html`。默认路径为 `data/skill-v2/contact_enrich/<run>/export/`。

**企业研究**默认导出 `xlsx`，中文表头，平衡模式。

| Sheet | 内容 |
|---|---|
| `Companies` | 企业、国家/地区、行业、官网、评分、资格状态、缺失项、冲突项 |
| `Contacts` | 联系人、职位、邮箱/电话、验证状态、优先级、来源 |
| `Sources` | 每条字段级证据：实体、字段、值、来源 URL、摘录、方法、时间 |
| `Manifest` | 版本、配置 hash、规则、行数、覆盖率、质量指标、交付政策、文件 hash |

同时返回 `discovered / matched / contactable / excluded / uncertain / evidence-missing / shortfall` 等计数。数量不足时交付已有结果并明确报告缺口，不把缺口藏进“完成”。

## Benchmarks

2.7.0 对协调器、交付选择和导出路径做了去重优化。固定合成 replay，隔离 PostgreSQL；下表为同 fixture 的旧/新 p95（不启用 `tracemalloc`）：

| 场景 | 2.6.0 | 2.7.0 | 变化 |
|---|---:|---:|---:|
| 600 家时 append 20 家 | 41.642 s | 1.230 s | **-97.0%** |
| 600 家 status | 11.409 s | 1.102 s | **-90.3%** |
| 200 家冷导出 xlsx | 24.717 s | 2.335 s | **-90.6%** |
| 200 家单公司 complete | 7.265 s | 0.907 s | **-87.5%** |
| 20 jobs 全量 selection | 约 21 次 | 2 次 | **-90.5%** |

append cohort 扩展：0 家 `0.051 s`、200 家 `0.432 s`、600 家 `1.230 s`、1000 家 `2.025 s`，selection 始终 1 次。导出 1000 家约 `7.0 s`。

> 这些是固定 replay 的工程基准，不是真实 200 家在线交付 SLA；公开渠道有来源证据也不代表邮件/电话实际可达。原始 JSON 与口径见 [bench/README](bench/README.md) 和 [运行效率实施记录](docs/IMPLEMENTATION-runtime-efficiency-v2.6.md)。

## Safety & privacy

- 不自动发送邮件、不打电话、不写 CRM；只产出名单和证据。
- 不绕过 robots、登录、CAPTCHA、付费墙或访问控制；不启用共享目录自动采集。
- 不把搜索摘要、模型推断或“看起来像”的邮箱当成事实。
- 默认不启用付费数据源；没有 API key 也可以完成核心流程。
- 数据库、页面工件、导出文件和 `.env` 不进仓库；公开仓库只包含脱敏源码和合成 benchmark。
- 处理个人商务联系方式时，使用方需自行确认合法依据、用途和当地合规要求。

## Project layout

```text
skills/b2b-leads/       Agent 工作指引、controller 薄包装和 references
scripts/                命令入口、安装、数据库生命周期、备份、benchmark
backend/app/
  cli.py                解析命令并输出 JSON
  capabilities.py       版本化能力注册表（离线）
  schemas.py            客群配置 v1/v2 与输入合同
  contact/              固定名单、联系页解析、字段选择、对账与五表导出
  runs/                 批次生命周期、候选、租约、幂等、快照
  pipeline.py           单企业处理顺序、证据优先与预算
  rules/                资格、身份、联系方式、评分
  web/                  安全 HTTP、官网抓取、DNS/MX、请求观测
  delivery/             渠道政策、公共筛选、质量指标、Excel/CSV
  live/                 已提交状态投影与本机短时只读页面
  persistence/          PostgreSQL、文件、备份恢复
backend/tests/          规则及隔离 PostgreSQL 集成测试
docs/                   architecture、operations、specs、实施记录
bench/                  合成 cohort 的 A/B 基准原始结果
```

## Docs

| 文档 | 内容 |
|---|---|
| [SKILL.md](skills/b2b-leads/SKILL.md) | Agent 入口、边界、研究/交付流程 |
| [版本记录](CHANGELOG.md) | 本版变化、兼容性与已知限制 |
| [联系方式补全](skills/b2b-leads/references/contact-enrich.md) | 名单列映射、公开来源、状态和恢复 |
| [安装与版本](INSTALLATION.md) | 冻结安装、版本核对与恢复 |
| [controller.md](skills/b2b-leads/references/controller.md) | 全部 CLI 命令与运行语义 |
| [evidence-contract.md](skills/b2b-leads/references/evidence-contract.md) | 候选、事实、渠道和 form 的证据格式 |
| [segment-spec.md](skills/b2b-leads/references/segment-spec.md) | v2 客群配置、字段和运算符 |
| [architecture.md](docs/architecture.md) | 模块边界与数据流 |
| [operations.md](docs/operations.md) | 安装、数据库、备份、维护 |
| [SPEC-runtime-efficiency-v2.6.md](docs/specs/SPEC-runtime-efficiency-v2.6.md) | 2.7.0 运行效率规格与验收口径 |
| [IMPLEMENTATION-runtime-efficiency-v2.6.md](docs/IMPLEMENTATION-runtime-efficiency-v2.6.md) | 2.7.0 实施记录、测试、基准和回滚 |
| [IMPLEMENTATION-b2b-leads-multisource-v1.0.md](docs/IMPLEMENTATION-b2b-leads-multisource-v1.0.md) | 2.12.1 多渠道发现、采购证据、广交会365、迁移与回滚 |

## Development

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
```

2.12.1 候选版在独立的 UTC PostgreSQL 测试环境通过 607 项测试。数据库测试使用临时 `sca_test_*` 数据库。没有 PostgreSQL 配置时会跳过部分用例，跳过项不计为通过。

数据库不可用时明确报错；不会回退到 SQLite。已有旧表的数据库会被拒绝，不重置旧迁移。默认业务库为 `sca_skill_v2`，工件目录为 `data/skill-v2/`（或 `SCA_ARTIFACT_ROOT`）。

## Limitations

- 公开渠道“有来源”不等于“可送达”；邮箱/电话仍需实际验证。
- 不做自动 JS 渲染/Selenium 绕过；无法访问的站点会记录原因并走替代来源。
- 默认无付费数据源；`eu_ted` / `eurostat_comext` / `google_places` / `outdoor_retailer_buyers` / `canada_importers` / `cantonfair365_suppliers` / `cantonfair365_products` 是可选发现支路。未指定 HS 时统计源跳过；来源记录只是待核线索，仍需官网逐字段取证。CSV/XLSX 导入不是目录自动抓取，也不支持 JS 渲染或东南亚结构化源。
- 研究模式的数量范围为 50–1000，默认目标 200，候选上限三倍，累计非暂停八小时。一次最多追加 20 家。
- 补全模式支持单家和批量名单，每家默认最多 10 个详情页。格式有效、独立印证和人工确认分别记录。多个合格电话全部列出（`phone` 中使用换行分隔）；邮箱和地址的同用途冲突未解决时仍主值留空。
- 固定 replay 的 benchmark 不代表真实 200 家任务的在线时延或成功率。
- v1 批次保持历史语义，不用 v2 条件重新判定。

## License

MIT License，Copyright (c) 2026 Benuuh。可以商用、修改、再分发，只需保留版权声明和许可证文本。完整条款见 [LICENSE](LICENSE)。

第三方依赖和历史许可证见 [NOTICE](NOTICE) 与 `third_party/licenses/`；它们不因本项目的 MIT 许可证而改变。
